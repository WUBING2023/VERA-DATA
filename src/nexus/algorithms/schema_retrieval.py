"""Compact schema for a bounded schema projection."""
from collections import defaultdict
import re

from .sql_checks import checked_select, quote, require

__all__ = ["checked_select", "quote", "compact_schema", "terms"]


def terms(text):
    return {w.lower() for w in re.findall(r"[a-zA-Z]+|[\d]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text))
            if len(w) > 1 and w.lower() not in {"to", "and", "of", "the", "for", "by", "with", "in", "is"}}


def compact_schema(meta, question, limit=16000):
    """As in R47, retain keys in every table, even when a large schema needs slicing."""
    hints = terms(question)
    priority = []
    required = defaultdict(set)
    for name, item in meta["tables"].items():
        for _, _, src, other, dst in item["fk"]:
            required[name].add(src)
            required[other].add(dst)
        for col, dtype, pk in item["cols"]:
            if pk:
                required[name].add(col)
            relevance = len(hints & terms(col)) * 2 + len(hints & terms(name))
            priority.append((-relevance, name, col, dtype, pk))
    # Preserve at least one field and all primary/foreign keys before adding details.
    for name, item in meta["tables"].items():
        required[name].add(item["cols"][0][0])

    def render():
        lines = []
        for name, item in meta["tables"].items():
            cols = [quote(c)+" "+(typ or "")+(" PK" if pk else "")
                    for c, typ, pk in item["cols"] if c in required[name]]
            for _, _, src, dest, dst in item["fk"]:
                if src and dest and dst:
                    cols.append(quote(src)+" -> "+quote(dest)+"."+quote(dst))
            lines.append(quote(name)+"("+", ".join(cols)+")")
        return "\n".join(lines)

    remaining = limit - len(render())
    require(remaining >= 0, "schema_key_budget")
    for _, name, col, dtype, pk in sorted(priority):
        needed = len(quote(col)) + len(dtype or "") + 3
        if col not in required[name] and needed <= remaining:
            required[name].add(col)
            remaining -= needed
    return render()
