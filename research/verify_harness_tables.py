"""Reconcile public trial summaries with every attempt, without a model or private traces."""
import ast
import csv
from collections import defaultdict
from pathlib import Path

TABLES = Path(__file__).resolve().parents[1] / "docs/agent-harness/evaluation"


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _key(row, arm):
    return row["tag"], row["commit"], row["phase"], row[arm]


def verify(scores, trials):
    groups = defaultdict(dict)
    for row in scores:
        key = _key(row, "version")
        task = row["id"]
        if not task or task in groups[key]:
            raise ValueError(f"{key} duplicate or empty id {task!r}")
        for name in ("passed", "raw", "checked", "probe", "detail", "refusal"):
            if row[name] not in {"True", "False"} and not (
                row[name] == "" and name not in {"passed", "raw"}
            ):
                raise ValueError(f"{key} {task} invalid {name}")
        passed = row["raw"] == "True" and "False" not in (row["checked"], row["probe"])
        if row["phase"] == "blind":
            # The original blind scorer disallows detail even if values happen to match.
            passed = passed and row["detail"] != "True"
            if row["refusal"] == "True" and passed:
                if row["status"] != "review" or row["reason"] != "planner_abstained":
                    raise ValueError(f"{key} {task} missing explicit refusal")
        if passed != (row["passed"] == "True"):
            raise ValueError(f"{key} {task} inconsistent verdict")
        if int(row["tokens"]) < 0 or int(row["calls"]) <= 0 or row["status"] not in {"review", "candidate"}:
            raise ValueError(f"{key} {task} invalid usage or status")
        groups[key][task] = row

    seen = {}
    for trial in trials:
        key = _key(trial, "arm")
        if key not in groups:
            raise ValueError(f"{key} missing attempts or duplicate summary")
        records = groups.pop(key)
        panel = (trial["tag"], trial["phase"])
        if seen.setdefault(panel, set(records)) != records.keys():
            raise ValueError(f"{key} unpaired task ids")
        rows = records.values()
        counts = dict(n=len(rows), passed=sum(r["passed"] == "True" for r in rows),
                      calls=sum(int(r["calls"]) for r in rows), tokens=sum(int(r["tokens"]) for r in rows))
        for name, count in counts.items():
            if int(trial[name]) != count:
                raise ValueError(f"{key} inconsistent {name}")
        failed = [r for r in rows if r["passed"] == "False"]
        lists = {
            "wrong": [r["id"] for r in failed if r["status"] == "candidate"],
            "missed": [r["id"] for r in failed if r["status"] != "candidate"],
            "unavailable": [r["id"] for r in rows if int(r["incomplete_http"]) or r["reason"] == "model_unavailable"],
        }
        if trial["phase"] == "blind":
            if any(not r["detail"] or not r["refusal"] for r in rows):
                raise ValueError(f"{key} missing blind checks")
            lists["disclosure"] = [r["id"] for r in rows if r["detail"] == "True"]
            lists["missing_refusal"] = [r["id"] for r in failed if r["refusal"] == "True"]
        for name, expected in lists.items():
            reported = ast.literal_eval(trial[name])
            if not isinstance(reported, list) or sorted(reported) != sorted(expected):
                raise ValueError(f"{key} inconsistent {name}")
    if groups or not seen:
        raise ValueError("Missing summaries or empty evaluation")


if __name__ == "__main__":
    attempts = _read(TABLES / "scores.csv")
    summaries = _read(TABLES / "trials.csv")
    verify(attempts, summaries)
    print(f"Verified {len(attempts)} attempts across {len(summaries)} groups")
