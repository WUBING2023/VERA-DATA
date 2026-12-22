"""Read-only discovery, integer rollups and snapshot change detection."""
from collections import Counter, defaultdict
from itertools import groupby
from operator import itemgetter

from ..contracts import Snapshot
from ..store import canonical
from .binding import binding_tool
from .runtime import Audit, Tool


def rows(document):
    return [r["data"] for r in document["records"]]


def _discover(data, preset):
    from ..autonomy_relationship import RelationshipVerifier

    left, right = (Snapshot.model_validate(data[name]) for name in ("base", "reference"))
    verifier = RelationshipVerifier({left.source: left, right.source: right}, {})
    candidates = []
    for hint in verifier.suggestions():
        link = hint["definition"]
        if link["left"]["source"] == left.source and link.get("method", "exact") == "exact" and not link.get("pairs"):
            candidates.append({"left": link["left"]["field"], "right": link["right"]["field"],
                               "matched": hint["matched"]})
    return sorted(candidates, key=lambda item: (-item["matched"], item["left"], item["right"]))


def _discovery_audit(data, preset, output):
    left, right = rows(data["base"]), rows(data["reference"])
    for item in output:
        keys = [r[item["right"]] for r in right if str(r[item["right"]]).strip() and r[item["right"]] is not None]
        distinct = set(keys)
        if (len(keys) != len(distinct) or not item["matched"]
                or sum(r[item["left"]] in distinct for r in left) != item["matched"]):
            return Audit(verified=False)
    return Audit(verified=True, usable=bool(output), counts={"candidates": len(output), "rows": len(left)})


def _source(data):
    for key in ("enriched", "normalized"):
        if key in data:
            return data[key]
    return rows(data["base"])


def _rollup(data, preset):
    summary = data["task"]["summary"]
    group, amount = summary["group"], summary["sum_integer"]
    counts, totals = Counter(), defaultdict(int)
    for row in _source(data):
        if row[group] is None or not str(row[group]).strip() or (amount and type(row[amount]) is not int):
            return None
        counts[row[group]] += 1
        if amount:
            totals[row[group]] += row[amount]
    return [{"group": k, "rows": counts[k], **({"sum": totals[k]} if amount else {})} for k in sorted(counts)]


def expected_summary(summary, records):
    group, amount = summary.group, summary.sum_integer
    if any(r[group] is None or not str(r[group]).strip() or
           (amount and type(r[amount]) is not int) for r in records):
        return None
    key = itemgetter(group)
    result = []
    for value, items in groupby(sorted(records, key=key), key):
        bucket = list(items)
        result.append({"group": value, "rows": len(bucket),
                       **({"sum": sum(r[amount] for r in bucket)} if amount else {})})
    return result


def _rollup_audit(data, preset, output):
    from .contracts import Summary
    source = _source(data)
    expected = expected_summary(Summary.model_validate(data["task"]["summary"]), source)
    return Audit(verified=canonical(output) == canonical(expected), usable=output is not None,
                 counts={"groups": len(output or []), "rows": len(source), "invalid_input": int(output is None)})


def _diff(data, preset):
    key = data["task"]["compare_by"]
    before, after = rows(data["reference"]), rows(data["base"])
    old, new = ({r[key]: r for r in records} for records in (before, after))
    if len(old) != len(before) or len(new) != len(after) or any(
            x is None or not str(x).strip() for x in old.keys() | new.keys()):
        return None
    return {"inserted": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
            "updated": sorted(x for x in old.keys() & new.keys() if canonical(old[x]) != canonical(new[x]))}


def _diff_audit(data, preset, output):
    key = data["task"]["compare_by"]
    indexed = defaultdict(dict)
    for role in ("base", "reference"):
        for row in rows(data[role]):
            value = row[key]
            if value is None or not str(value).strip() or role in indexed[value]:
                return Audit(verified=output is None, usable=False, counts={"invalid_key": 1})
            indexed[value][role] = canonical(row)
    expected = {"inserted": [], "removed": [], "updated": []}
    for value, pair in sorted(indexed.items()):
        if pair.get("reference") != pair.get("base"):
            kind = "removed" if "base" not in pair else "inserted" if "reference" not in pair else "updated"
            expected[kind].append(value)
    return Audit(verified=canonical(output) == canonical(expected), counts={k: len(v) for k, v in expected.items()})


def analysis_tools(source, *, bind=False):
    discovery = binding_tool() if bind else Tool(
        "discover_keys", "1", "Rank possible single-column joins, without accepting them",
        ("base", "reference"), "suggestions", "read_frozen",
        {"bounded": "Search a bounded candidate set"}, _discover, _discovery_audit)
    return [
        discovery,
        Tool("summarize_groups", "1", "Group counts and optional integer totals",
             (source, "task"), "summary", "read_frozen",
             {"exact": "Complete groups with nonmissing keys"}, _rollup, _rollup_audit),
        Tool("compare_batches", "1", "Compare a current snapshot with its previous version",
             ("base", "reference", "task"), "delta", "read_frozen",
             {"unique": "Unique key, no mutations"}, _diff, _diff_audit),
    ]


def accept_analysis(task, inputs, output):
    if task.discover:
        return bool(output) and _discovery_audit(inputs, "bounded", output).verified
    return output is not None and _diff_audit(inputs, "unique", output).verified
