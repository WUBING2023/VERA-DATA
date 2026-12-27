"""Evidence for a minimal case-only predicate repair on a frozen SQLite database.

Internal to an already-authorized runner. Use the snapshot contract and execution
limits in QueryGrounder. A missing literal alone never justifies changing a query.
No rows, spelling variants or observed codes are exposed to model calls or logs.
"""

from __future__ import annotations

import re
from contextlib import closing

from sqlglot import exp, parse_one

from nexus.algorithms.sql_checks import checked_select, quote
from nexus.algorithms.sql_grounding.observations import connection, inspect_query
from nexus.algorithms.sql_grounding.plans import Option, bindings

_EXACT = re.compile(
    r"\b(exact|case[ -]?sensitive|lower[ -]?case|upper[ -]?case|spelled|"
    r"precisely|literally|binary|case matters|capitalized)\b",
    re.I,
)
_PROTECTED = re.compile(
    r"(?:id|code|url|hash|(?:api)?key|address|email|password|uuid|phone|"
    r"token|symbol|secret|uuid|credential|serial|handle|login|username)$",
    re.I,
)
_LABEL = re.compile(r"[A-Za-z](?=[-A-Za-z0-9&' ]{2,67}\Z)[-A-Za-z0-9&' ]+")


def _unambiguous_variant(db, table, column, value):
    """Check the true domain, with no materialization of raw values in Python."""
    source, field = quote(table), quote(column)
    raw = f"SELECT 1 FROM {source} WHERE {field} = ? LIMIT 1"
    if db.execute(raw, (value,)).fetchone() is not None:
        return False
    unique = (
        f"SELECT count(*) FROM (SELECT DISTINCT {field} COLLATE BINARY FROM {source} "
        f"WHERE {field} = ? COLLATE NOCASE LIMIT 2)"
    )
    return db.execute(unique, (value,)).fetchone()[0] == 1


def literal_case(sql, question, evidence, meta):
    """Repair a single mismatched equality for a phrase in the request.

    Reject negation, coded identifiers, user-directed case, ambiguous domains,
    unbound names, explicit collations and queries without a reliable token span.
    Reparse the exact modified string rather than re-serializing the entire AST.
    """
    text = question + " " + (evidence or "")
    if not sql or _EXACT.search(text):
        return None
    checked_select(sql, "sqlite", meta["tables"], schema="main")
    tree = parse_one(sql, read="sqlite")
    if not isinstance(tree, exp.Select) or tree.find(exp.Collate):
        return None
    bound = bindings(tree, meta)
    pending = []
    for eq in tree.find_all(exp.EQ):
        col, atom = eq.this, eq.expression
        if not (
            isinstance(col, exp.Column)
            and isinstance(atom, exp.Literal)
            and atom.is_string
        ):
            continue
        if not eq.find_ancestor(exp.Where) or eq.find_ancestor(
            exp.Not, exp.Case, exp.Or
        ):
            continue
        address = bound.get(id(col))
        if not address or _PROTECTED.search(address[1]):
            continue
        value = atom.this
        if (
            not _LABEL.fullmatch(value)
            or value != value.strip()
            or not re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.I)
        ):
            continue
        if any(
            pk or not re.search("char|text|clob", typ or "", re.I)
            for name, typ, pk in meta["tables"][address[0]]["cols"]
            if name == address[1]
        ):
            continue
        left, end = atom.meta.get("start"), atom.meta.get("end")
        if (
            left is None
            or end is None
            or sql[left : end + 1] != "'" + value.replace("'", "''") + "'"
        ):
            continue
        pending.append((address, value, end + 1))
    if not 1 <= len(pending) <= 5:
        return None
    with closing(connection(meta, 1.6, map_reads=True)) as db:
        edits = [k for (t, c), v, k in pending if _unambiguous_variant(db, t, c, v)]
    if len(edits) != 1:
        return None
    pos = edits[0]
    suggested = sql[:pos] + " COLLATE NOCASE" + sql[pos:]
    prior = inspect_query(sql, meta)
    if prior["status"] != "ok":
        return None
    after = inspect_query(suggested, meta)
    if (
        after["status"] != "ok"
        or not after["count"]
        or prior["width"] != after["width"]
        or after["nulls"] == after["count"] * after["width"]
    ):
        return None
    return Option(
        "literal_case",
        suggested,
        "Requested label has no exact hit and a unique ASCII case-insensitive spelling in a text domain.",
    )
