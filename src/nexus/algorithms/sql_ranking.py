"""Local, opt-in arbitration for competing SQLite answers.

This advisory reviewer has no provider, label reader or data-release capability.
The model is a numeric tree ensemble trained on separate public training
databases. It needs a particular external weight file. Its margins are not
calibrated probabilities of semantic correctness.
"""

from __future__ import annotations

import copy
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import time

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from .sql_checks import checked_select
from .sql_grounding import _stamp
from .sql_grounding.committee import _row_key
from .sql_grounding.observations import active_journal, connection, verify_snapshot
from .sql_grounding.adaptive import read_question
from . import sql_rank_features as language

# Only the reviewed R70 numeric model is accepted. Never unpickle supplied files.
WEIGHTS_SHA256 = "a2dc9f4bc88c1fb3716f433291f1917eb783e499d17b8de77dc6c06695b31feb"
MARGIN = 0.25
MAX_SLOTS = 24


@dataclass(frozen=True)
class Review:
    sql: str
    decision: str
    readings: int = 0
    answers: int = 0
    support: int = 0
    margins: tuple[float, ...] = ()


def _load(location):
    path = Path(location)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256_000:
        raise ValueError("Missing or oversized outcome model")
    data = path.read_bytes()
    if sha256(data).hexdigest() != WEIGHTS_SHA256:
        raise ValueError("Unrecognized outcome model")
    return json.loads(data)


def _score(tree, features):
    if len(features) != len(tree["columns"]):
        raise ValueError("Incompatible outcomes feature schema")
    bias = float(tree["prior"][0])
    for (nodes,) in tree["stages"]:
        i = 0
        while nodes[i][2] != nodes[i][3]:
            col, cut, left, right, _ = nodes[i]
            i = left if float(features[col]) <= cut else right
        bias += nodes[i][4]
    norm = max(0.0, bias)
    z = math.exp(bias - norm)
    return z / (math.exp(-norm) + z)


def _guard(sql, meta):
    checked_select(sql, "sqlite", meta["tables"], schema="main")
    ast = parse_one(sql, read="sqlite")
    if ast.find(exp.Rand) is not None:
        raise ValueError("Randomness is not evidence")
    return {cte.alias.casefold() for cte in ast.find_all(exp.CTE)}


def _observe(sql, meta, seconds):
    """Materialize only a bounded preview. Verify that the *whole* set was read."""
    from .sql_shape_signals import key

    aliases = _guard(sql, meta)
    with closing(
        connection(
            meta, seconds, cte_names=aliases, map_reads=True, check_cte_counts=True
        )
    ) as db:
        keys = set()
        small = []
        size = 0
        deadline = time.monotonic() + seconds
        for number, row in enumerate(db.execute(sql), 1):
            size += sum(len(cell) for cell in row if isinstance(cell, (bytes, str)))
            if (
                number > 20_000
                or len(row) > 22
                or size > 2_000_000
                or time.monotonic() > deadline
            ):
                raise ValueError("Partial result cannot corroborate a choice")
            keys.add(_row_key(row))
            if number <= 10:
                small.append(row)
    preview = key(small)
    if not preview:
        raise ValueError("No usable observation")
    return sha256(b"".join(sorted(keys))).hexdigest(), preview


def _select(model, question, clues, entries, incumbent, by_group):
    from .sql_shape_signals import panels

    tree = model["tree"]
    expected = tuple(model["cues"])
    if tuple(sorted(clues)) != expected:
        raise ValueError("Incompatible question schema")
    winners = []
    gaps = []
    for rule in ("raw", "unique"):
        labels, _, _, features = panels(entries, question, clues, rule)
        scores = {k: _score(tree, row) for k, row in zip(labels, features, strict=True)}
        first, second = sorted(labels, key=lambda k: -scores[k])[:2]
        if first == incumbent or scores[first] <= scores[second] + 1.0e-9:
            return None, (), 0
        winners.append(first)
        gaps.append(scores[first] - scores[incumbent])
    if winners[0] != winners[1] or min(gaps) <= MARGIN:
        return None, tuple(gaps), 0
    top = by_group[winners[0]]
    return top[0], tuple(gaps), len(top)


def _rank(model, meta, q, prior, frequencies, seconds):
    from .sql_shape_signals import np

    groups = defaultdict(list)
    samples = {}
    home = None
    for sql in frequencies:
        group, sample = _observe(sql, meta, seconds)
        samples[sql] = sample
        groups[group].append(sql)
        if sql == prior:
            home = group
    if not home or len(groups) < 2:
        return Review(prior, "no_conflict", len(frequencies), len(groups))
    question = q["question"]
    hint = q.get("evidence") or ""
    choices = []
    clues = language.question(question, hint)
    for group, options in groups.items():
        options.sort(key=lambda s: (-frequencies[s], len(s), s))
        for sql in options:
            f = language.plan(question, hint, sql, meta)
            if not f or sorted(f) != model["terms"]:
                raise ValueError("Unsupported SQL feature schema")
            vector = np.asarray([f[t] for t in model["terms"]], dtype=np.float32)
            choices.append((group, vector, frequencies[sql], samples[sql]))
    winner, gaps, n = _select(model, question, clues, choices, home, groups)
    return Review(
        winner or prior,
        "dual_margin" if winner else "retain",
        len(frequencies),
        len(groups),
        n,
        gaps,
    )


class OutcomeReviewer:
    """Review one approved, immutable plain-table SQLite snapshot.

    Call within a context manager. Only BIRD-style set equality is supported.
    The calling system owns all slot names, the locked status, and the incumbent.
    A slot denotes one actual reply, never an arbitrary number of extra votes.
    """

    def __init__(self, meta, weights, *, semantics, seconds=3.0):
        if (
            semantics != "set"
            or type(seconds) not in (int, float)
            or not 0 < seconds <= 10
        ):
            raise ValueError("Expected explicit set semantics and a bounded timeout")
        self._model = _load(weights)
        self._meta = copy.deepcopy(meta)
        self._file = verify_snapshot(self._meta)
        self._mark = _stamp(self._meta)
        self._seconds = seconds
        self._active = False

    def _check(self):
        if active_journal(self._file) or self._mark != _stamp(self._meta):
            raise ValueError("Snapshot changed during outcome verification")

    def __enter__(self):
        if self._active:
            raise ValueError("Nested outcome session")
        self._check()
        self._active = True
        return self

    def __exit__(self, *args):
        self._active = False
        self._check()
        verify_snapshot(self._meta)

    def review(self, request, incumbent, slots, *, locked):
        if not self._active:
            raise ValueError("Use the snapshot context manager")
        self._check()
        q = read_question(request)
        if not (
            type(locked) is bool and type(slots) is dict and len(slots) <= MAX_SLOTS
        ):
            raise ValueError("Invalid outcome review request")
        for label, sql in slots.items():
            if not (
                isinstance(label, str)
                and 1 <= len(label) <= 80
                and label.isprintable()
                and isinstance(sql, str)
                and 0 < len(sql) <= 24000
            ):
                raise ValueError("Invalid candidate slot")
        # An invalid incumbent must not slip through even when the job is locked.
        try:
            aliases = _guard(incumbent, self._meta)
            # Compile with the same authorizer as real observations. This also
            # catches unresolved columns, unbound arguments and forbidden
            # functions in protected and singleton plans without fetching rows.
            with closing(
                connection(
                    self._meta,
                    self._seconds,
                    cte_names=aliases,
                    check_cte_counts=True,
                )
            ) as db:
                db.execute("EXPLAIN " + incumbent)
        except (
            ValueError,
            SqlglotError,
            sqlite3.Error,
            TypeError,
            RecursionError,
            LookupError,
            AttributeError,
            ArithmeticError,
        ):
            # An unsupported incumbent must remain in the evaluation denominator.
            # Never forward its SQL or silently pick a different, unverified answer.
            return Review("", "blocked_original")
        finally:
            self._check()
        if locked:
            return Review(incumbent, "protected")
        counts = Counter(slots.values())
        if incumbent not in counts or len(counts) < 2:
            return Review(incumbent, "no_comparison")
        try:
            return _rank(self._model, self._meta, q, incumbent, counts, self._seconds)
        except (
            ValueError,
            SqlglotError,
            sqlite3.Error,
            TypeError,
            ArithmeticError,
            RecursionError,
            LookupError,
            UnicodeError,
            AttributeError,
            TimeoutError,
        ):
            return Review(incumbent, "incomplete")
        finally:
            self._check()
