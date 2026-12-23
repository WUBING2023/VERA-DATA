"""Optional maintainer check against the two existing, authorized archives.

Does not solve, score, inspect generated SQL or copy answer strings. The script
reads structured action kinds, judge bits and version metadata locally. Only
aggregate counters can be emitted. No raw data are required by recalculate.py.
"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def require(ok):
    if not ok:
        raise ValueError("Archive scope, plan structure, identifier or recorded verdict mismatch")


def dab_counts(path):
    registration = read(path/"prespecified.json")
    settings = registration["protocol"]
    require(settings["tuned"] and settings["hints"] and settings["trials_per_question"] == 5)
    first = defaultdict(Counter)
    routes, kinds = Counter(), Counter()
    seen = set()
    identities = set()
    for round_id in range(1, 6):
        root = path/f"r19.34-t{round_id}"
        mark = read(root/"score.json")
        seals = read(root/"seal.json")
        require(not mark["submitted"] and not seals["submitted"] and
                sha256((root/"seal.json").read_bytes()).hexdigest() == mark["seal_sha256"] and
                sha256((root/"scoring/verdicts.json").read_bytes()).hexdigest() == mark["scores"]["verdicts.json"])
        verdicts = read(root/"scoring/verdicts.json")
        index = {(v["dataset"], int(v["query"])): int(v["pass"]) for v in verdicts}
        require(len(index) == len(verdicts) == 54 and
                all(v["official_commit"] == settings["upstream"] for v in verdicts))
        if round_id == 1:
            identities = set(index)
        require(set(index) == identities)
        for pred in (root/"predictions").glob("*.json"):
            require(sha256(pred.read_bytes()).hexdigest() == seals["predictions"][pred.name])
            verdict = read(pred)
            key = (verdict["dataset"], int(verdict["query"]))
            require(key in index and (round_id, key) not in seen and
                    verdict["commit"] == settings["upstream"])
            seen.add((round_id, key))
            steps = verdict["steps"]
            picked = [i for i, s in enumerate(steps) if s.get("selected")]
            passed = index.pop(key)
            states = [s["shape"]["status"] for s in steps]
            for step in steps:
                action = tuple(step["action"].keys())
                require(action in (("sql",), ("keep",), ()))
                kinds[action[0] if action else "empty"] += 1
            first[key[0]][states[0]] += 1
            if states == ["abstained"]:
                require(passed == 0 and not picked)
                routes["empty"] += 1
            elif states == ["ok"]:
                require(passed == 1 and picked == [0])
                routes["first_without_review"] += 1
            elif states == ["ok", "audit_kept"]:
                require(passed == 1 and picked == [0])
                routes["first_then_kept"] += 1
            else:
                require(len(states) == 3 and states[0] not in ("ok", "abstained") and
                        states[1:] == ["ok", "audit_kept"] and passed == 1 and picked == [1])
                routes["revised_then_kept"] += 1
        require(not index)
    require(len(seen) == 270)
    return dict(first=dict(first), routes=dict(routes), actions=dict(kinds),
                build=registration["commit"], upstream=settings["upstream"])


def bird_counts(path):
    prefix = "R47_ENTITY_IDENTITY_PREDICTIONS"
    pred = path/(prefix+".json")
    data, audit = read(pred), read(path/(prefix+"_SCORES.json"))
    require(sha256(pred.read_bytes()).hexdigest() == audit["predictions"])
    scores = {r["key"]: r for r in audit["rows"]}
    require(len(data["rows"]) == len(audit["rows"]) == len(scores) == 1534)
    out = {}
    for row in data["rows"]:
        require(row["key"] in scores)
        receipt = scores.pop(row["key"])
        require(receipt["db"] == row["db"] and row["split"] == "dev")
        bits = receipt["scores"]
        group = "development" if row["partition"] == "development" else "other_dev"
        for k in ("r45", "base"):
            require({bits[k], bits["combined"]} <= {0, 1})
            item = out.setdefault(group, {}).setdefault(k, {"changed": 0, "pairs_00_01_10_11": [0]*4})
            item["changed"] += int(row["choices"][k] != row["choices"]["combined"])
            item["pairs_00_01_10_11"][2*bits[k]+bits["combined"]] += 1
    require(not scores)
    return dict(initial_judge=out, upstream=audit["official"], predictions_sha256=audit["predictions"])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--dab", required=True, type=Path, help="R19.34 archive root")
    parser.add_argument("--bird", required=True, type=Path, help="R47 exported Dev root")
    parser.add_argument("--print-aggregates", action="store_true")
    args = parser.parse_args()
    outcomes = dict(dab=dab_counts(args.dab), bird=bird_counts(args.bird))
    if args.print_aggregates:
        print(json.dumps(outcomes, sort_keys=True, indent=2, ensure_ascii=True))
    else:
        require(outcomes == read(Path(__file__).with_name("decision-flows.json")))
        print("270 action traces and 1,534 Dev pairs match the published flow counts.")


if __name__ == "__main__":
    main()
