"""Compare two complete runs of the same tasks from a frozen external scorer.

Usage: python research/paired_harness.py control.json candidate.json
Each input is a JSON array of {id, status, passed, tokens} with optional extra
fields. A non-delivery stays in the denominator. Never fills in missing runs.
"""
import argparse
import json
import math
import random
from pathlib import Path
from statistics import quantiles


def _index(rows, refusals):
    index = {}
    for row in rows:
        key = row["id"]
        if not isinstance(key, str) or not key or key in index:
            raise ValueError("Task IDs must be distinct nonempty strings.")
        if row["status"] not in {"candidate", "review", "blocked"} or type(row["passed"]) is not bool:
            raise ValueError("Expected scored harness outcomes.")
        if row["passed"]:
            if key in refusals:
                if (row["status"], row.get("reason")) != ("review", "planner_abstained"):
                    raise ValueError("Expected explicit abstention on an infeasible task.")
            elif row["status"] != "candidate":
                raise ValueError("A non-delivery cannot pass.")
        if type(row["tokens"]) is not int or row["tokens"] < 0:
            raise ValueError("Missing or invalid usage.")
        index[key] = row
    return index


def compare(control, candidate, *, expected_refusals=()):
    """Task-paired percentage point difference, percentile CI and exact McNemar p."""
    # Only the independently frozen task manifest can designate infeasible cases.
    refusals = frozenset(expected_refusals)
    a, b = _index(control, refusals), _index(candidate, refusals)
    if not refusals <= a.keys():
        raise ValueError("Missing tasks from the refusal manifest.")
    if not a or a.keys() != b.keys():
        raise ValueError("Require identical, nonempty task sets.")
    ids = sorted(a)
    diff = [b[i]["passed"] - a[i]["passed"] for i in ids]
    gains = [k for k, d in zip(ids, diff, strict=True) if d == 1]
    losses = [k for k, d in zip(ids, diff, strict=True) if d == -1]
    discordant = len(gains) + len(losses)
    tail = sum(math.comb(discordant, k) for k in range(min(len(gains), len(losses)) + 1))
    p = min(1.0, 2 * tail / 2**discordant)
    rng = random.Random(20261218)  # noqa: S311 - fixed seed for reproducible bootstrap samples
    n = len(diff)
    draws = (100 * sum(rng.choices(diff, k=n)) / n for _ in range(10000))
    limits = quantiles(draws, n=40, method="inclusive")

    def totals(index):
        stats = dict(passed=sum(x["passed"] for x in index.values()),
                    wrong=[i for i in ids if index[i]["status"] == "candidate" and not index[i]["passed"]],
                    undelivered=[i for i in ids if index[i]["status"] != "candidate" and not index[i]["passed"]],
                    tokens=sum(x["tokens"] for x in index.values()))

        if refusals:
            stats.update(correct_refusals=sorted(i for i in refusals if index[i]["passed"]),
                         missed_refusals=sorted(i for i in refusals if not index[i]["passed"]))
        return stats

    return dict(n=n, control=totals(a), candidate=totals(b), gains=gains, losses=losses,
                delta_pp=round(100 * sum(diff) / n, 3), exact_p=round(p, 6),
                bootstrap95_pp=[round(limits[i], 3) for i in (0, -1)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("control", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(json.loads(args.control.read_text()), json.loads(args.candidate.read_text())),
                     indent=2, ensure_ascii=False))
