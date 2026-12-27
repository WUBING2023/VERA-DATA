"""Bounded, local-only measurements for an explicitly authorized frozen SQLite catalog."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from sqlglot import exp, parse_one

from ..sql_checks import checked_select, quote
from .plans import QTY, SKU, UNIT, infer_role, normal


def active_journal(path):
    """An empty WAL has no frames. Never checkpoint or remove sidecars."""
    wal, journal = (Path(str(path) + suffix) for suffix in ("-wal", "-journal"))
    return (
        journal.is_symlink()
        or journal.exists()
        or wal.is_symlink()
        or (wal.exists() and (not wal.is_file() or wal.stat().st_size != 0))
    )


def verify_snapshot(meta):
    path = Path(meta["path"])
    if path.is_symlink() or not path.is_file() or not meta.get("tables"):
        raise ValueError(
            "Expected a regular, frozen database and explicit table allowlist"
        )
    if active_journal(path):
        raise ValueError("Use a complete frozen snapshot, not a live database")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != meta["sha256"]:
            raise ValueError("Snapshot changed")
    return path


def connection(
    meta, seconds, *, cte_names=frozenset(), map_reads=False, check_cte_counts=False
):
    if not 0 < seconds <= 30:
        raise ValueError("Invalid read budget")
    allowed = {name.casefold() for name in meta["tables"]}
    count_sources = set()

    def policy(action, a, b, db, trigger):
        ok = (
            action == sqlite3.SQLITE_SELECT
            or (
                action == sqlite3.SQLITE_READ
                # SQLite reports the innermost CTE in the same argument as
                # a view. Restrict it to names declared by this checked query.
                and (not trigger or trigger.casefold() in cte_names)
                and db in ("main", None)
                and (
                    (a or "").casefold() in allowed
                    # For a column-free COUNT, SQLite may report the statement's
                    # own CTE, without a schema. No physical name may use this rule.
                    or (
                        db is None and b == "" and (a or "").casefold() in count_sources
                    )
                )
            )
            or (
                action == sqlite3.SQLITE_FUNCTION
                and (b or "").casefold()
                not in {
                    "load_extension",
                    "readfile",
                    "writefile",
                    "eval",
                    "fts3_tokenizer",
                    "zipfile",
                    # SQLite calls it random. Some SQL parsers label it RAND.
                    "random",
                    "randomblob",
                    "zeroblob",
                    "changes",
                    "total_changes",
                    "last_insert_rowid",
                }
            )
        )
        return sqlite3.SQLITE_OK if ok else sqlite3.SQLITE_DENY

    db = sqlite3.connect(
        Path(meta["path"]).resolve().as_uri() + "?mode=ro&immutable=1",
        uri=True,
        timeout=0.5,
    )
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if check_cte_counts and cte_names:
            # This connection has no attachments or user-defined temp objects.
            # Check the full namespace, including objects outside the allowlist,
            # before accepting an ephemeral name in a COUNT notification.
            physical = {
                name.casefold()
                for (name,) in db.execute("SELECT name FROM main.sqlite_schema")
            }
            count_sources.update(
                c
                for c in cte_names
                if c not in physical and not c.startswith("sqlite_")
            )
        if map_reads:
            # Read-only virtual mapping on an immutable snapshot. SQLite can
            # fall back to page reads on builds without mmap support.
            db.execute("PRAGMA mmap_size=268435456")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * 1024 * 1024)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 32000)
        db.setlimit(sqlite3.SQLITE_LIMIT_VDBE_OP, 200000)
        db.set_authorizer(policy)
        end = time.monotonic() + seconds
        db.set_progress_handler(lambda: time.monotonic() > end, 2000)
        return db
    except Exception:
        db.close()
        raise


def inspect_query(sql, meta, seconds=3):
    """No row contents in the return value. Invalid or partial results must not justify a repair."""
    checked_select(sql, "sqlite", meta["tables"], schema="main")
    cte_names = {
        cte.alias.casefold() for cte in parse_one(sql, read="sqlite").find_all(exp.CTE)
    }
    with closing(connection(meta, seconds, cte_names=cte_names)) as db:
        cursor = db.execute(sql)
        width = len(cursor.description)
        count = nulls = size = 0
        for row in cursor:
            count += 1
            size += sum(len(x) for x in row if isinstance(x, (str, bytes)))
            if count > 20000 or size > 2_000_000:
                return {"status": "limited"}
            nulls += row.count(None)
        return {"status": "ok", "width": width, "count": count, "nulls": nulls}


def tokens(text):
    return re.findall(r"[^\W_]+(?:[._+-][\w]+)*", text.casefold())


def requested_terms(question):
    seq = tokens(question)
    return {
        " ".join(seq[i : i + n])
        for i in range(len(seq))
        for n in range(1, min(len(seq) - i, 5) + 1)
        if n > 1 or (len(seq[i]) >= 3 and not seq[i].isnumeric())
    }


def profile(meta, questions):
    """At most 250 rows per table. Return format facts, robust dispersion, and occurrences of request terms."""
    terms = {word for q in questions for word in requested_terms(q)}
    found = defaultdict(set)
    scales, formats, measures = {}, {}, {}
    for name, spec in meta["tables"].items():
        cols = [k for k, typ, _ in spec["cols"] if (typ or "").lower() != "blob"]
        if not cols:
            continue
        select = ", ".join(map(quote, cols))
        rows = []
        try:
            with closing(connection(meta, 2)) as db:
                size = 0
                for row in db.execute(
                    "SELECT " + select + " FROM " + quote(name) + " LIMIT 250"
                ):
                    size += sum(len(x) for x in row if isinstance(x, (str, bytes)))
                    if size > 2_000_000:
                        break
                    rows.append(row)
        except (sqlite3.Error, OverflowError, UnicodeError):
            continue
        dim, qty, price = (
            [c for c in cols if pattern.fullmatch(normal(c))]
            for pattern in (SKU, QTY, UNIT)
        )
        if len(dim) == len(qty) == len(price) == 1:
            ix = [cols.index(c[0]) for c in (dim, qty, price)]
            if len(set(ix)) == 3:
                vote = infer_role([[row[i] for i in ix] for row in rows])
                measures[name] = dict(
                    amount=qty[0], price=price[0], dimension=dim[0], **vote
                )
        for c, column in zip(cols, zip(*rows)):
            strings = [str(x) for x in column if isinstance(x, (str, int))]
            if not strings:
                continue
            if len(strings) >= 5:
                if re.search("date|month|period", c, re.I) and all(
                    re.fullmatch(r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])", s) for s in strings
                ):
                    formats.setdefault(name, {})[c] = ["YYYYMM"]
                elif all(
                    re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{1,6}", s)
                    for s in strings
                ):
                    sizes = {len(s) - 20 for s in strings}
                    if len(sizes) == 1:
                        scales[name, c] = sizes.pop()
            if not re.fullmatch(r"[A-Za-z_]\w*", name):
                continue
            for value in set(strings):
                if not (3 <= len(value) <= 90 and value.isalpha()):
                    continue
                if value.casefold() in terms:
                    found[value.casefold()].add(name + "." + c)
    return dict(
        scale=scales,
        formats=formats,
        facts=measures,
        links={k: sorted(v) for k, v in found.items()},
    )
