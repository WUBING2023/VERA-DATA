"""Read-only evidence for competing SQLite plans.

The caller supplies only SQL and provenance from its own generator slots. Never
pass model-supplied weights, execution results or correctness labels. Every slot
is measured locally. Set equality must be requested explicitly, e.g. by BIRD.
Agreement does not certify user intent, access or delivery rights.
"""

from __future__ import annotations

import copy
import hashlib
import math
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
from typing import Literal, Sequence

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from ..sql_checks import checked_select
from . import _stamp
from .observations import active_journal, connection, verify_snapshot
from .families import GenerationViews, corroborate


@dataclass(frozen=True)
class Candidate:
    """The caller assigns the owner. A sampled variant is never a new generator."""

    slot: str
    owner: str
    sql: str
    stage: Literal["direct", "draft", "final"] = "direct"


@dataclass(frozen=True)
class Observation:
    state: str
    group: str = ""
    width: int = 0
    count: int = 0


@dataclass(frozen=True)
class Recommendation:
    """A suggestion for the calling planner, not an approval or result dataset."""

    sql: str
    action: str
    source: str
    states: dict[str, str]
    competing_results: int
    direct_votes: int
    view_votes: int


def _row_key(row):
    """Keep SQLite storage classes separate except for equal numeric values."""
    if any(type(v) is float and not math.isfinite(v) for v in row):
        raise ValueError("Non-finite output")
    key = tuple(int(v) if type(v) is float and v.is_integer() else v for v in row)
    return hashlib.sha256(repr(key).encode()).digest()


def _read(sql, meta, seconds, semantics, row_cap):
    checked_select(sql, "sqlite", meta["tables"], schema="main")
    tree = parse_one(sql, read="sqlite")
    if tree.find(exp.Rand) is not None:
        raise ValueError("Random results cannot support a vote")
    names = {cte.alias.casefold() for cte in tree.find_all(exp.CTE)}
    end = time.monotonic() + seconds
    with closing(connection(meta, seconds, cte_names=names, map_reads=True)) as db:
        cur = db.execute(sql)
        width = len(cur.description)
        rows, size, nonempty = [], 0, False
        for r in cur:
            if time.monotonic() > end:
                return Observation("timeout")
            size += sum(len(x) for x in r if isinstance(x, (str, bytes)))
            if len(rows) >= row_cap or size > 2_000_000:
                return Observation("partial")
            nonempty |= any(x is not None for x in r)
            rows.append(_row_key(r))
    if not nonempty:
        return Observation("empty", width=width, count=len(rows))
    if semantics == "set":
        keys = sorted(set(rows))
    elif semantics == "bag":
        keys = sorted(rows)
    else:
        keys = rows
    return Observation(
        "ok", hashlib.sha256(b"".join(keys)).hexdigest(), width, len(rows)
    )


def _leader(scores, current):
    if not scores:
        return ""
    high = max(scores.values())
    heads = [k for k, n in scores.items() if high == n]
    return heads[0] if high > 0 and len(heads) == 1 and current not in heads else ""


def _rank(base, candidates, readings, locked):
    """Keep the incumbent on incomplete evidence, ties and single-owner agreement."""
    home = readings[base].group
    owners, drafts, finals = defaultdict(set), Counter(), Counter()
    plans = defaultdict(list)
    nested = {v.owner for v in candidates if v.stage != "direct"}
    for c in candidates:
        key = readings[c.sql].group
        if not key:
            continue
        plans[key].append(c)
        if c.stage == "direct":
            owners[key].add(c.owner)
        elif c.stage == "draft":
            drafts[key] += 1
        else:
            finals[key] += 1
    states = {"incumbent": readings[base].state}
    states.update((c.slot, readings[c.sql].state) for c in candidates)

    def proposal(action, key=""):
        choice = (
            min(plans[key], key=lambda c: (len(c.sql), c.sql, c.slot)) if key else None
        )
        return Recommendation(
            choice.sql if choice else base,
            action,
            choice.slot if choice else "incumbent",
            states,
            len(set(plans).difference({home})),
            len(owners[key or home]),
            drafts[key or home] + finals[key or home],
        )

    if locked:
        return proposal("preserve_verified_transform")
    if readings[base].state not in {"ok", "empty"}:
        return proposal("incomplete_incumbent")
    if len(owners[home]) >= 2:
        return proposal("supported_incumbent")
    direct = _leader({k: len(owners[k]) for k in plans}, home)
    if direct and len(owners[direct]) >= 2:
        return proposal("independent_agreement", direct)
    # View diversity is corroborating information. It cannot replace an
    # independent family. An owner also contributing drafts only votes once.
    external = {k: len(owners[k] - nested) for k in plans}
    score = {k: 3 * external[k] + drafts[k] + finals[k] for k in plans}
    view = _leader(score, home)
    if (
        view
        and drafts[view] >= 2
        and external[view] >= 1
        and external[view] + drafts[view] + finals[view] >= 4
    ):
        return proposal("cross_view_corroboration", view)
    return proposal("retained")


class QueryPortfolio:
    """Use a caller-approved, immutable whole-table snapshot. Recheck on batch exit."""

    def __init__(self, catalog, *, semantics="ordered", seconds=3, row_cap=20000):
        if semantics not in ("ordered", "bag", "set"):
            raise ValueError("Choose ordered, bag or set equality")
        if (
            type(seconds) not in (int, float)
            or not 0 < seconds <= 10
            or type(row_cap) is not int
            or not 1 <= row_cap <= 20000
        ):
            raise ValueError("Invalid execution limits")
        self._meta = copy.deepcopy(catalog)
        self._semantics = semantics
        self._seconds, self._limit = seconds, row_cap
        self._path = verify_snapshot(self._meta)
        self._mark = _stamp(self._meta)

    def _unchanged(self):
        if active_journal(self._path) or _stamp(self._meta) != self._mark:
            raise ValueError("Snapshot changed during comparison")

    def verify(self):
        self._unchanged()
        verify_snapshot(self._meta)

    def __enter__(self):
        self._unchanged()
        return self

    def __exit__(self, *_):
        self.verify()

    def _observe(self, sql):
        try:
            return _read(sql, self._meta, self._seconds, self._semantics, self._limit)
        except sqlite3.Error as exc:
            return Observation(
                "timeout"
                if getattr(exc, "sqlite_errorname", "") == "SQLITE_INTERRUPT"
                else "invalid"
            )
        except (
            ValueError,
            TypeError,
            UnicodeError,
            OverflowError,
            RecursionError,
            SqlglotError,
        ):
            return Observation("invalid")

    def compare(
        self,
        incumbent: str,
        candidates: Sequence[Candidate],
        *,
        locked=False,
        shape_prior=None,
        variants: GenerationViews | None = None,
    ):
        """Explicit solver-side provenance. Never execute untrusted SQL outside the guard."""
        self._unchanged()
        if (
            len(candidates) > 24
            or not isinstance(incumbent, str)
            or type(locked) is not bool
        ):
            raise ValueError("Bad portfolio")
        seen = {"incumbent"}
        direct = set()
        depth = Counter()
        for c in candidates:
            if not isinstance(c, Candidate) or any(
                not isinstance(s, str) or not 1 <= len(s) <= 80 or not s.isprintable()
                for s in (c.slot, c.owner)
            ):
                raise ValueError("Bad generator slot")
            if (
                c.stage not in ("direct", "draft", "final")
                or c.slot in seen
                or not isinstance(c.sql, str)
            ):
                raise ValueError("Invalid or duplicated generator slot")
            seen.add(c.slot)
            if c.stage == "direct":
                if c.owner in direct:
                    raise ValueError("A generator cannot be counted twice")
                direct.add(c.owner)
            else:
                depth[c.stage] += 1
        if depth["draft"] > 5 or depth["final"] > 3:
            raise ValueError("View budget exceeded")
        # Sibling generations are executed separately but occupy one direct slot.
        # Keep the original provenance, including unfilled slots, for auditing.
        family_slots = ("generation.typed", "generation.schema", "generation.resolver")
        extra = ()
        if variants is not None:
            if (
                not isinstance(variants, GenerationViews)
                or not isinstance(variants.owner, str)
                or not 1 <= len(variants.owner) <= 80
                or not variants.owner.isprintable()
                or variants.owner in {c.owner for c in candidates}
                or {variants.owner, *family_slots} & seen
                or variants.owner in family_slots
                or len(candidates) > 21
            ):
                raise ValueError("Invalid or duplicated sibling producer")
            extra = (variants.typed, variants.schema, variants.resolver)
            if any(not isinstance(s, str) or len(s) > 24000 for s in extra):
                raise ValueError("Bad sibling query")
        slots = dict.fromkeys(
            [incumbent] + [c.sql for c in candidates] + [s for s in extra if s]
        )
        readings = {s: self._observe(s) for s in slots}
        self._unchanged()
        if readings[incumbent].state == "invalid":
            raise ValueError("Invalid or unauthorized incumbent")
        independent = list(candidates)
        if variants is not None:
            from .adaptive import _choose

            siblings = [readings[s] if s else Observation("absent") for s in extra]
            elected, _, _ = _choose(extra, siblings)
            if elected:
                candidates = [
                    *candidates,
                    Candidate(variants.owner, variants.owner, elected),
                ]
            independent.extend(
                Candidate(k, variants.owner, s, "draft")
                for k, s in zip(family_slots, extra, strict=True)
                if s
            )
        result = _rank(incumbent, candidates, readings, locked)
        if shape_prior is not None:
            from .role_prior import prefer_role

            result = prefer_role(result, incumbent, candidates, readings, shape_prior)
        if variants is not None:
            result = replace(
                result,
                states={
                    **result.states,
                    **{k: v.state for k, v in zip(family_slots, siblings, strict=True)},
                },
            )
            if not locked:
                result = corroborate(
                    result, incumbent, independent, readings, self._meta
                )
        return result
