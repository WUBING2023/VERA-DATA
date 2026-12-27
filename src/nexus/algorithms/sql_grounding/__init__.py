"""Offer evidence-bound alternatives for authorized, frozen SQLite data.

This API never publishes a dataset, accepts an answer label or calls a provider.
The caller authorizes whole tables explicitly; partial-table grants require a
separate, policy-filtered snapshot. An alternative is not a business certification.
"""

from __future__ import annotations

import copy
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from ..sql_checks import checked_select, quote
from . import plans as rules
from .observations import (
    active_journal,
    connection,
    inspect_query,
    profile,
    requested_terms,
    verify_snapshot,
)


@dataclass(frozen=True)
class Proposal:
    kind: str
    sql: str
    evidence: str
    original_columns: int
    proposed_columns: int


def _stamp(meta):
    path = Path(meta["path"])
    status = path.stat()
    return (status.st_size, status.st_mtime_ns, status.st_ino)


def _binding_absent(stmt, meta):
    """Require a literal miss on its own table, not merely an empty final join."""
    direct = rules.bindings(stmt, meta)
    absent = set()
    with closing(connection(meta, 1)) as db:
        for test in stmt.find_all(exp.EQ):
            source = direct.get(id(test.this))
            val = test.expression
            if not source or not isinstance(val, exp.Literal) or not val.is_string:
                continue
            table, col = source
            check = (
                "SELECT 1 FROM "
                + quote(table)
                + " WHERE "
                + quote(col)
                + " = ? LIMIT 1"
            )
            if not db.execute(check, (val.this,)).fetchone():
                absent.add((table, col, val.this))
    return absent


class QueryGrounder:
    """Batch reader. One bounded profile per snapshot, then local per-query checks."""

    def __init__(self, catalog, questions):
        self._catalog = copy.deepcopy(catalog)
        meta = self._catalog
        verify_snapshot(meta)
        self._initial = _stamp(meta)
        self._profile = profile(meta, questions)
        self._require_same()

    def _require_same(self):
        path = Path(self._catalog["path"])
        if self._initial != _stamp(self._catalog) or active_journal(path):
            raise ValueError("Frozen source changed during review")

    def verify(self):
        self._require_same()
        verify_snapshot(self._catalog)

    def _options(self, task, stmt, obs):
        meta = self._catalog
        info = self._profile
        spec = rules.sales(task, meta, info["facts"])
        if spec:
            both = rules.encoded_dates(
                parse_one(spec.sql, read="sqlite"), meta, info["formats"]
            )
            if both:
                yield rules.Option(
                    "price_and_date", both.sql, spec.support + " + " + both.support
                )
            yield spec
        if rules.unusable(obs):
            yield rules.timestamps(task, meta, info["scale"])
        yield rules.names(stmt, task, meta)
        if not rules.unusable(obs):
            return
        yield rules.ranked_entity(stmt, obs, task)
        links = [
            (word, info["links"][word])
            for word in sorted(requested_terms(task["question"]))
            if word in info["links"]
        ]
        if links:
            alt = rules.literal_binding(stmt, obs, task, meta, links)
            if alt:
                misses = _binding_absent(stmt, meta)
                if misses and not _binding_absent(
                    parse_one(alt.sql, read="sqlite"), meta
                ):
                    yield alt
        yield rules.encoded_dates(stmt, meta, info["formats"])

    def alternatives(self, question, sql, evidence=""):
        """Return only checked, nonempty options. No SQL is replaced implicitly."""
        if (
            not isinstance(question, str)
            or not question.strip()
            or not isinstance(evidence, str)
        ):
            raise ValueError("Expected a question and optional evidence text")
        if len(question) + len(evidence) > 32000:
            raise ValueError("Input too long")
        self._require_same()
        meta = self._catalog
        checked_select(sql, "sqlite", meta["tables"], schema="main")
        stmt = parse_one(sql, read="sqlite")
        # Avoid touching expressions with set operations or subqueries outside a SELECT.
        if not isinstance(stmt, exp.Select):
            return ()
        task = {"question": question, "evidence": evidence, "base": sql}
        out = []
        obs = inspect_query(sql, meta)
        if obs["status"] != "ok":
            return ()
        for opt in self._options(task, stmt, obs):
            if not opt or opt.sql == sql:
                continue
            try:
                after = inspect_query(opt.sql, meta)
            except (
                ValueError,
                TypeError,
                OverflowError,
                RecursionError,
                UnicodeError,
                SqlglotError,
                sqlite3.Error,
            ):
                continue
            if after["status"] != "ok" or rules.unusable(after):
                continue
            if opt.kind == "name_fields" and (
                obs["count"] != after["count"] or after["width"] <= obs["width"]
            ):
                continue
            out.append(
                Proposal(opt.kind, opt.sql, opt.support, obs["width"], after["width"])
            )
        self._require_same()
        return tuple(out)
