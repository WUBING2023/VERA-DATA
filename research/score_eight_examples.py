"""Independent expectations for the nine fully synthetic product exercises."""
import json

from nexus.bench import file_map, read, require
from research.eight_examples import EXAMPLES


def expected(key):
    items = EXAMPLES[key][1]
    if key == "clean":
        return [dict(quantity=item["到货数量"], units=x) for item, x in
                zip(items["arrivals"], [1250, -30, 4], strict=True)]
    if key == "fuse":
        return [{**row, "consensus": label} for row, label in
                zip(items["inspection"], ["通过", None, "退回"], strict=True)]
    return {
        "seek": [dict(input=1, column="tracking", shared=2, union=4, declared=True)],
        "query": [dict(group="甲", rows=2, total=100), dict(group="乙", rows=1, total=100)],
        "build": [dict(connection="index", job="104", state="failed"),
                  dict(connection="sync", state="no_new_job"),
                  dict(connection="upload", job="103", state="pending")],
        "investigate": [dict(group="西区", rows=2, sum=50), dict(group="东区", rows=1, sum=64)],
        "link": [dict(left="n1", right="o1")],
        "curate": [dict(source="logistics", coverage=1.0, samples=2, targets=2, hits=2),
                   dict(source="office", coverage=0.0, samples=2, targets=2, hits=0)],
        "combined": [dict(group="v1", rows=2, total=2050)],
    }[key]


def compare(key, value, trace):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        return False
    if key == "seek":
        # Indices are relative to the planner's actual input order.
        orders = [t["handles"] for t in trace if t.get("method") == "rank_links" and t.get("deliverable")]
        if len(orders) != 1 or len(orders[0]) != 3 or set(orders[0]) != set(EXAMPLES[key][1]):
            return False
        if len(value) != 1 or orders[0][0] != "shipments":
            return False
        return value == [{**expected(key)[0], "input": orders[0].index("receipts")}]
    if key == "link":
        orders = [t["handles"] for t in trace if t.get("method") == "link_entities" and t.get("deliverable")]
        if orders == [["existing", "incoming"]]:
            return value == [{"left": "o1", "right": "n1"}]
    def rendered(rows):
        result = [json.dumps(v, sort_keys=True, allow_nan=False) for v in rows]
        return sorted(result) if key in {"query", "investigate", "build"} else result
    return rendered(expected(key)) == rendered(value)


def verify(name, root):
    receipt = read(root/"receipt.json")
    hashes = file_map(root)
    hashes.pop("receipt.json")
    require(receipt["hashes"] == hashes and name == receipt["example"], "Changed trial")
    require((root/"question.txt").read_text(encoding="utf-8") == EXAMPLES[name][0], "Changed question")
    for label, rows in EXAMPLES[name][1].items():
        content = (root/(label+".ndjson")).read_text(encoding="utf-8")
        require([json.loads(row) for row in content.splitlines()] == rows, "Changed example inputs")
    trace = read(root/"trace.json")
    predicted = receipt["planning"]["route"]["primary"]
    performed = receipt["planning"]["performed"]
    contributing = receipt["planning"].get("contributing", performed)
    values_ok = receipt["status"] == "candidate" and compare(name, read(root/"candidate.json"), trace)
    route_ok = predicted == ("query" if name == "combined" else name)
    methods_ok = all(t in contributing for t in (["clean", "query"] if name == "combined" else [name]))
    return dict(key=name, predicted=predicted, performed=performed, contributing=contributing,
                method_ok=methods_ok, exact=values_ok,
                passed=values_ok and route_ok and methods_ok, calls=receipt["calls"],
                accounted_micro_cny=receipt["accounted_micro_cny"])
