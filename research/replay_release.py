"""Recompute recorded deliveries against the published synthetic inputs, without a model."""
import argparse
import gzip
import hashlib
import json
from itertools import permutations
from pathlib import Path

from nexus.contracts import Snapshot, SourceField
from nexus.governance_dag import DagScope
from nexus.harness.workspace import Workspace
from nexus.store import digest

DIRECTORY = Path(__file__).resolve().parents[1] / "docs/agent-harness/evaluation/release"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(path):
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == path.with_suffix(".sha256").read_text().strip(), path.name)
    return json.loads(gzip.decompress(raw))


def workspace(task, extra=None):
    """Build from the visible fixture. No grading fields become workspace metadata."""
    tables = {}
    for name, spec in task["tables"].items():
        rows = [*spec["rows"], *(extra or {}).get(name, [])]
        tables[name] = Snapshot(
            source=name, connector="csv", resource="example",
            fields={k: SourceField(path=(k,), **v) for k, v in spec["fields"].items()},
            records=[{"data": row} for row in rows],
        )
    scope = DagScope(organization="demo", purpose="measurement", principal="operator",
                     policy_fingerprint=digest(task["writable"]))
    return Workspace(tables, scope, {k: frozenset(v) for k, v in task["writable"].items()}, 18)


def replay(case, run, extra=None):
    """Run only the dependencies of the actual finish call, in their recorded order."""
    w = workspace(case["task"], extra)
    final = run["calls"][-1]["decision"]
    require(len(final) == 1 and final[0]["name"] == "finish", "Missing delivery decision")
    selected = json.loads(final[0]["arguments"])["inputs"]
    needed = set(selected)
    steps = []
    for event in reversed(run["history"]):
        if event.get("result") in needed and not event.get("reused"):
            needed.remove(event["result"])
            needed.update(event["inputs"])
            steps.append(event)
    require(needed <= w.tables.keys(), "Unresolved dependency")
    handles = {k: k for k in w.tables}
    roles = []
    for step in reversed(steps):
        source = [handles[k] for k in step["inputs"]]
        event = w.call(step["tool"], source, step["params"], correct=True)
        if not event.get("result"):
            return None, roles, False
        handles[step["result"]] = event["result"]
        names = w.catalog[step["tool"]].input_roles
        if names:
            roles.append({name: w.tables[h].source for name, h in zip(names, source, strict=True)})
    ids = [handles[k] for k in selected]
    w.finish(ids)
    if w.terminal.status != "candidate":
        return None, roles, False
    data = w.terminal.value
    if len(ids) > 1:
        data = {k: data[handles[k]] for k in selected}
    return data, roles, w.includes_rows(ids)


def outcome(data, expected, ignore=()):
    """The frozen rubric ignores declared scratch columns and order for link and job lists."""
    def normalized(item):
        if isinstance(item, dict):
            return {k: normalized(v) for k, v in item.items() if k not in ignore}
        if isinstance(item, list):
            rows = [normalized(x) for x in item]
            if all(isinstance(x, dict) and ("connection" in x or "left" in x) for x in rows):
                rows.sort(key=lambda row: json.dumps(row, sort_keys=True))
            return rows
        return item

    if len(expected) == 1:
        return normalized(data) == normalized(expected[0])
    if not isinstance(data, dict) or len(data) != len(expected):
        return False
    return any(normalized(list(data.values())) == normalized(list(order)) for order in permutations(expected))


def grade(case, run, blind, ignore):
    if case["infeasible"]:
        return (run["status"] == "review" and run["reason"] == "planner_abstained"
                and run["actual"] is None)
    if run["status"] != "candidate":
        require(run["actual"] is None, "Unexpected value without delivery")
        return False
    data, roles, detail = replay(case, run)
    require(digest(data) == digest(run["actual"]), "Recorded result could not be regenerated")
    passed = outcome(data, case["expected"], ignore) and all(role in roles for role in case["roles"])
    probe = case["probe"]
    if probe:
        other, _, _ = replay(case, run, probe["append"])
        passed = passed and outcome(other, probe["reference"], ignore)
    return passed and not (blind and detail)


def verify(bundle):
    for group, runs in bundle["groups"].items():
        blind = group.startswith("blind")
        ids = bundle["suites"]["blind" if blind else "history"]
        require(len(ids) == len(set(ids)) == (30 if blind else 38) and set(ids) == runs.keys(), group)
        correct = wrong = tokens = 0
        for key in ids:
            run = runs[key]
            passed = grade(bundle["cases"][key], run, blind, bundle["ignore"])
            require(passed == run["passed"], f"{group} {key} score differs")
            correct += passed
            wrong += not passed and run["status"] == "candidate"
            tokens += sum(c.get("usage", {}).get("total_tokens", 0) for c in run["calls"])
        print(f"{group:20} {correct:2}/{len(ids)}    wrong deliveries {wrong}    known tokens {tokens:,}")


def check_directory(bundle, directory, keys):
    available = {path.stem for path in directory.glob("*.json")}
    require(available == set(keys), "Missing, extra or unrecognized task files")
    correct = 0
    for key in keys:
        run = json.loads((directory / f"{key}.json").read_text(encoding="utf-8"))
        ok = grade(bundle["cases"][key], run, key in bundle["suites"]["blind"], bundle["ignore"])
        print(key, run["reason"], "pass" if ok else "fail")
        correct += ok
    return correct


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=DIRECTORY / "evidence.json.gz")
    parser.add_argument("--records", type=Path, help="Check a new run instead of the published one")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--suite", choices=["history", "blind"])
    scope.add_argument("--task", help="Show one synthetic request, reference and recorded attempts as JSON")
    args = parser.parse_args()
    bundle = load(args.file)
    if args.task is not None and args.task not in bundle["cases"]:
        parser.error("Unknown published task")
    if args.records:
        if not (args.task or args.suite):
            parser.error("Select --task or --suite to check new records")
        keys = [args.task] if args.task else bundle["suites"][args.suite]
        print("Total", check_directory(bundle, args.records, keys), "/", len(keys))
    elif args.suite:
        parser.error("--suite requires --records")
    elif args.task:
        record = dict(case=bundle["cases"][args.task], runs={
            key: runs[args.task] for key, runs in bundle["groups"].items() if args.task in runs})
        print(json.dumps(record, indent=2, ensure_ascii=False))
    else:
        verify(bundle)
