"""BIRD input projection and local-only read checks. No grading code."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import time

from nexus.algorithms.schema_retrieval import checked_select, compact_schema, quote, terms
from sqlglot.errors import SqlglotError

SEPARATOR = "\t----- bird -----\t"


def questions(path):
    source = json.loads(path.read_bytes())
    if not isinstance(source, list) or not source:
        raise ValueError("Expected a nonempty JSON array")
    rows = []
    for index, item in enumerate(source):
        db = item["db_id"]
        question, evidence = item["question"], item.get("evidence") or ""
        if (not isinstance(db, str) or not re.fullmatch(r"[\w .()-]+", db)
                or db.strip(". ") == "" or not isinstance(question, str)
                or not question.strip() or not isinstance(evidence, str)):
            raise ValueError(f"Invalid input at position {index}")
        # Position, not an optional external ID, defines BIRD prediction order.
        rows.append({"db_id": db, "question": question, "evidence": evidence})
    return rows


def db_path(root, name):
    path = (root / name / (name + ".sqlite")).resolve(strict=True)
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("Database outside the input directory")
    return path


def connect(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
    db.execute("PRAGMA query_only = ON")
    db.execute("PRAGMA trusted_schema = OFF")
    db.execute("PRAGMA temp_store = MEMORY")
    db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8_000_000)
    db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 64000)
    db.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 200)
    db.text_factory = lambda b: b.decode("utf8", "replace")
    return db


def inspect(path, declared):
    tables = {}
    with closing(connect(path)) as db:
        for (table,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table' "
                                   "AND name NOT GLOB 'sqlite_*' ORDER BY name"):
            cols = [(r[1], r[2], r[5]) for r in db.execute("PRAGMA table_info("+quote(table)+")")]
            fk = [(r[0], r[1], r[3], r[2], r[4]) for r in
                  db.execute("PRAGMA foreign_key_list("+quote(table)+")")]
            if cols:
                tables[table] = {"cols": cols, "fk": fk}
    if not tables:
        raise ValueError("Database has no readable tables")
    # Some SQLite exports omit declared constraints. Accept only matching physical columns.
    names = declared.get("table_names_original", [])
    cols = declared.get("column_names_original", [])
    physical = {t: {c for c, _, _ in spec["cols"]} for t, spec in tables.items()}
    def lookup(i):
        pos, col = cols[i]
        if pos < 0 or names[pos] not in tables or col not in physical[names[pos]]:
            return None
        return names[pos], col
    for i, j in declared.get("foreign_keys", []):
        a, b = lookup(i), lookup(j)
        if a and b:
            links = tables[a[0]]["fk"]
            if not any(e[2:] == (a[1], *b) for e in links):
                links.append((len(links), 0, a[1], *b))
    for i in declared.get("primary_keys", []):
        if isinstance(i, int) and (a := lookup(i)):
            info = tables[a[0]]
            info["cols"] = [(c, t, pk or c == a[1]) for c, t, pk in info["cols"]]
    return {"tables": tables}


def project(row, meta, path, samples):
    context = row["question"] + " " + row["evidence"]
    task = {"question": row["question"], "evidence": row["evidence"],
            "schema": compact_schema(meta, context, limit=24000)}
    if not samples:
        return task
    # No aggregates, model-derived filters, query outputs or whole records.
    hints = terms(context)
    fields = sorted((-(len(hints & terms(c)) * 3 + len(hints & terms(t))), t, c)
                    for t, spec in meta["tables"].items() for c, dtype, pk in spec["cols"]
                    if not pk and "BLOB" not in dtype.upper() and quote(c) in task["schema"])
    bounded = []
    with closing(connect(path)) as db:
        deadline = time.monotonic() + 1
        db.set_progress_handler(lambda: time.monotonic() > deadline, 5000)
        for _, table, col in fields[:12]:
            try:
                values = []
                for (value,) in db.execute(f"SELECT {quote(col)} FROM {quote(table)} LIMIT 8"):
                    if value is None or isinstance(value, bytes):
                        continue
                    value = str(value)[:48]
                    if value and value not in values:
                        values.append(value)
                    if len(values) == 2:
                        break
                if values:
                    bounded.append([table, col, values])
            except sqlite3.Error:
                break
    task["value_samples"] = bounded
    return task


def authorize(action, arg, fn, schema, source):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ):
        if action == sqlite3.SQLITE_READ and (
                schema not in ("main", None) or (arg or "").lower().startswith("sqlite_")):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (fn or "").lower() not in {
            "load_extension", "readfile", "writefile", "random", "randomblob", "zeroblob"}:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def check(sql, meta, path, seconds=6):
    """Return local evidence for voting. Never expose row contents to the API."""
    if not isinstance(sql, str) or not sql.strip() or SEPARATOR in sql:
        return "missing", None
    try:
        checked_select(sql, "sqlite", meta["tables"], schema="main")
        with closing(connect(path)) as db:
            db.set_authorizer(authorize)
            end = time.monotonic() + seconds
            db.set_progress_handler(lambda: time.monotonic() > end, 3000)
            result = db.execute(sql)
            hashes = set()
            size = 0
            for i, row in enumerate(result):
                data = repr(row).encode()
                size += len(data)
                if i >= 50000 or size > 8_000_000 or time.monotonic() > end:
                    return "limited", None
                hashes.add(sha256(data).digest())
            key = (len(result.description), sha256(b"".join(sorted(hashes))).digest())
            return ("ok" if hashes else "empty"), key
    except (sqlite3.Error, ValueError, TypeError, OverflowError, RecursionError, SqlglotError):
        return "invalid", None
