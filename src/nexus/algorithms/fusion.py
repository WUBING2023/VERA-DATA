"""Source-exclusive union and provenance-preserving fusion.

The partition is the Companies graph repair from the 2026-12-02 research
pipeline. The deployment adapter admits only scoped, unambiguous anchors.
"""
from collections import Counter, defaultdict
from itertools import combinations
from types import SimpleNamespace

from ..store import canonical


def partition(own, base, author, records, mode="author_first"):
    if mode not in {"keep_add", "author_first"}:
        raise ValueError("Unknown edge order.")
    owner = {key: key for key in records}
    members = {key: [key] for key in records}
    sources = {key: {r.source} for key, r in records.items()}
    votes = set(base) | set(author)
    for group in own.values():
        votes.update(combinations(sorted(group.values()), 2))

    def priority(edge):
        a, b = edge
        first, second = (base, author) if mode == "keep_add" else (author, base)
        return (-(edge in first), -(edge in second), -(first.get(edge, 0.) + second.get(edge, 0.)),
                int(records[a].native_dup) + int(records[b].native_dup), edge)

    def union(a, b):
        x, y = owner[a], owner[b]
        if x == y or sources[x] & sources[y]:
            return
        if len(members[x]) < len(members[y]):
            x, y = y, x
        sources[x].update(sources.pop(y))
        for k in members[y]:
            owner[k] = x
        members[x].extend(members.pop(y))

    if mode == "keep_add":
        for group in own.values():
            for a, b in combinations(group.values(), 2):
                union(a, b)
    for a, b in sorted(votes, key=priority):
        union(a, b)
    return [sorted(group) for group in members.values()]


def scoped_fusion(tables, keys, measures):
    """Use exact declared namespaces. Repeated local ids are not resolved by row order.

    keys maps table to a list of non-null namespace-bound column aliases.
    measures maps an output alias to a list of [table, column] bindings.
    """
    if len(keys) < 2 or not measures:
        raise ValueError("Need multiple sources and a target variable.")
    signatures = {}
    records, rows, anchors = {}, {}, defaultdict(list)
    for table, cols in keys.items():
        data = tables[table]
        signature = tuple(data.fields[col].namespace for col in cols)
        if not cols or not all(signature) or len(set(signature)) != len(cols):
            raise ValueError("Unscoped or redundant identifier.")
        if signatures and set(signature) != set(next(iter(signatures.values()))):
            raise ValueError("Incompatible identifiers.")
        signatures[table] = signature
        # Every part of the configured identifier must participate.
        if set(cols) != {c for c, f in data.fields.items() if f.namespace}:
            raise ValueError("Incomplete identity scope.")
        for pos, entry in enumerate(data.records):
            row, ref = entry["data"], (table, pos + 1)
            key = tuple(sorted((n, str(row[c])) for n, c in zip(signature, cols)))
            records[ref] = SimpleNamespace(source=table, native_dup=False)
            rows[ref] = row
            if all(row[c] is not None and str(row[c]).strip() for c in cols):
                anchors[key].append(ref)
    votes, collisions = {}, []
    for refs in anchors.values():
        if max(Counter(r[0] for r in refs).values()) > 1:
            collisions.append(refs)
            continue
        votes.update({edge: 1. for edge in combinations(sorted(refs), 2)})
    for bindings in measures.values():
        if (not bindings or len({t for t, _ in bindings}) != len(bindings)
                or any(t not in keys or c not in tables[t].fields for t, c in bindings)):
            raise ValueError("Unknown or repeated field owner.")
    groups = partition({}, {}, votes, records)
    results, conflicts = [], 0
    for group in groups:
        evidence = {}
        for name, bindings in measures.items():
            fields = dict(bindings)
            by_value = defaultdict(list)
            for t, n in group:
                if t not in fields:
                    continue
                value = rows[t, n][fields[t]]
                if value is not None and str(value).strip():
                    by_value[canonical(value)].append([t, n, fields[t]])
            options = [{"value": rows[t, i][c], "sources": refs}
                       for refs in by_value.values() for t, i, c in refs[:1]]
            # Retain conflicting alternatives including a minority.
            options.sort(key=lambda x: -len(x["sources"]))
            decided = bool(options) and len(options[0]["sources"]) > sum(map(len, by_value.values())) / 2
            evidence[name] = {"value": options[0]["value"] if decided else None,
                              "conflict": len(options) > 1, "evidence": options}
            conflicts += int(len(options) > 1)
        results.append({"members": group, "fields": evidence})
    return {"entities": results, "merged": sum(len(g) > 1 for g in groups),
            "collisions": collisions, "conflicts": conflicts, "sources": len(keys)}
