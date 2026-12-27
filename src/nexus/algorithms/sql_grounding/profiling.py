"""Authorized metadata for inference. Limit each table scan to 250 rows.
Only structural format flags and phrases copied from the input may leave this module.
"""

import re
from collections import defaultdict
from contextlib import closing

from nexus.algorithms.sql_checks import quote
from nexus.algorithms.sql_grounding.observations import connection
from .generation import identifier


def fingerprint(meta):
    """Up to 250 local records per table. Only physical formats, sparsity and repeated-key flags leave here."""
    import sqlite3

    result = {}
    with closing(connection(meta, 15)) as db:
        for table, info in meta["tables"].items():
            cols = [c for c, _, _ in info["cols"]]
            q = ",".join(map(quote, cols))
            try:
                rows = db.execute(
                    "select " + q + " from " + quote(table) + " limit 250"
                ).fetchall()
            except (sqlite3.Error, ValueError, UnicodeError, OverflowError):
                continue
            flags = {}
            for (c, tp, pk), col in zip(info["cols"], zip(*rows)):
                vals = [v for v in col if v is not None]
                tags = []
                if vals and len(vals) * 4 <= len(rows) * 3:
                    tags.append("nullable")
                if not vals:
                    tags.append("empty_sample")
                if (
                    len(vals) > 4
                    and re.search("id$|_key$", c, re.I)
                    and len(set(vals)) < len(vals)
                ):
                    tags.append("repeats")
                strings = [s for s in vals if isinstance(s, str)]
                if len(strings) > 1:

                    def mostly(regex):
                        return sum(
                            bool(re.fullmatch(regex, s)) for s in strings
                        ) > 0.8 * len(strings)

                    if mostly(r"\d{4}-\d{2}-\d{2}"):
                        tags.append("YYYY-MM-DD")
                    elif mostly(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?"):
                        tags.append("YYYY-MM-DD hh:mm:ss")
                    elif mostly(r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])") and re.search(
                        "date|month", c, re.I
                    ):
                        tags.append("YYYYMM")
                    elif mostly(r"\d+:\d\d\.\d+"):
                        tags.append("m:ss.s")
                    elif mostly(r"\d{2}:\d{2}:\d{2}(?:\.\d+)?"):
                        tags.append("hh:mm:ss")
                    elif mostly(
                        r"[-+]?(?:[0-9]+\.?[0-9]*|[0-9]*\.[0-9]+)"
                    ) and re.search("char|text", tp or "", re.I):
                        tags.append("numeric_text")
                if tags:
                    flags[c] = tags
            result[table] = flags
    return result


def render(meta, stats):
    types = {
        "integer": "int",
        "real": "real",
        "text": "text",
        "numeric": "num",
        "varchar": "text",
        "datetime": "datetime",
    }
    parts = []
    for t, spec in meta["tables"].items():
        columns = []
        for col, tp, pk in spec["cols"]:
            ty = (tp or "").lower().split("(")[0]
            desc = types.get(ty, ty)
            if pk:
                desc += " PK" + str(pk)
            flags = stats.get(t, {}).get(col, [])
            if flags:
                desc += " " + ",".join(flags)
            columns.append(identifier(col) + ":" + desc)
        refs = list(
            dict.fromkeys(
                identifier(c) + "->" + identifier(b) + "." + identifier(d)
                for _, _, c, b, d in spec["fk"]
                if c and b and d
            )
        )
        parts.append(
            identifier(t)
            + "("
            + ", ".join(columns)
            + ")"
            + ("  FK " + ", ".join(refs) if refs else "")
        )
    return "\n".join(parts)


def lex(text):
    return re.findall(r"[^\W_]+(?:[._+-][^\W_]+)*", text.casefold())


def contiguous(seq, max_words=5):
    for i in range(len(seq)):
        for n in range(1, min(max_words, len(seq) - i) + 1):
            yield tuple(seq[i : i + n])


def links(meta, items):
    """Only input token positions and table+column names leave this routine, never literal cell contents."""
    import sqlite3

    idx = defaultdict(list)
    skip = set(
        "list after before name gender event all none both year date month october may one who under not number total card first some all what how where back for out user real the that this and an has have are new red was his other from between than current information like known with number time link open month same their".split()
    )
    for key, t in items.items():
        phrase = lex(t["question"])
        for combo in set(contiguous(phrase)):
            if len(combo) == 1 and (
                len(combo[0]) < 3 or combo[0] in skip or combo[0].isdigit()
            ):
                continue
            idx[combo].append(key)
    hits = defaultdict(set)
    with closing(connection(meta, 12)) as db:
        for tab, info in meta["tables"].items():
            names = [
                nm
                for nm, tp, _ in info["cols"]
                if not (tp or "")
                .lower()
                .startswith(
                    ("int", "real", "float", "num", "blob", "dob", "decimal", "date")
                )
            ]
            if not names:
                continue
            sql = (
                "SELECT "
                + ",".join(quote(n) for n in names)
                + " FROM "
                + quote(tab)
                + " LIMIT 250"
            )
            try:
                cols = list(zip(*db.execute(sql).fetchall()))
            except (sqlite3.Error, UnicodeError, ValueError):
                continue
            for nm, vs in zip(names, cols):
                for v in set(vs):
                    if not isinstance(v, str) or len(v) > 90 or "@" in v or "://" in v:
                        continue
                    key = tuple(lex(v))
                    if key in idx:
                        hits[key].add(identifier(tab) + "." + identifier(nm))
    summaries = defaultdict(list)
    for part, fields in hits.items():
        if len(fields) > 5:
            continue
        for ident in idx[part]:
            if (
                len(part) == 1
                and part[0]
                in {
                    "yes",
                    "white",
                    "master",
                    "good",
                    "male",
                    "women",
                    "top",
                    "second",
                    "black",
                    "driver",
                    "award",
                }
                and len(fields) > 2
            ):
                continue
            summaries[ident].append((" ".join(part), sorted(fields)))
    return {
        q: sorted(v, key=lambda pair: (-len(pair[0]), pair[0]))[:6]
        for q, v in summaries.items()
    }
