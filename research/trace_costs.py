"""Summarize execution traces without loading prompts, reference answers or records.

Run with one or more directories of JSON traces. An operation outside the delivery
lineage may still have supplied useful information to the planner. Its cost is an
exploration diagnostic, never a change to a task score.
"""
import argparse
import json
from collections import Counter
from pathlib import Path


def analyze(trace):
    calls = trace["calls"]
    events = trace["history"]
    selected = []
    if trace["status"] == "candidate":
        last = calls[-1]["decision"]
        if len(last) != 1 or last[0]["name"] != "finish":
            raise ValueError("Missing single final submission.")
        selected = json.loads(last[0]["arguments"])["inputs"]
        if not selected or len(set(selected)) != len(selected):
            raise ValueError("Invalid delivery handles.")
    producers = {}
    failed = Counter()
    for turn, event in enumerate(events):
        handle = event.get("result")
        if not handle:
            failed[event["tool"]] += 1
        elif event.get("reused"):
            if handle not in producers:
                raise ValueError("Reused handle before creation.")
        elif handle in producers:
            raise ValueError("Result handle was overwritten.")
        else:
            producers[handle] = turn
    if not set(selected) <= producers.keys():
        raise ValueError("Missing producer for submitted output.")
    needed = set(selected)
    upstream = Counter()
    outside = Counter()
    for turn, event in reversed(list(enumerate(events))):
        h = event.get("result")
        if not h or event.get("reused"):
            continue
        if not selected:
            continue
        if h in needed:
            if any(producers.get(source, -1) >= turn for source in event["inputs"]):
                raise ValueError("Input dependency is out of order.")
            needed.update(event["inputs"])
            upstream[event["tool"]] += 1
        else:
            outside[event["tool"]] += 1
    counts = Counter(tasks=1, submitted=int(bool(selected)), actions=len(events),
                     rejected=sum(failed.values()), submitted_path=sum(upstream.values()),
                     other_results_on_submissions=sum(outside.values()), calls=len(calls))
    for call in calls:
        usage = call.get("usage", {})
        counts["missing_usage"] += int("total_tokens" not in usage)
        counts["tokens"] += usage.get("total_tokens", 0)
        counts["http_failures"] += int(call.get("http") != 200)
    return dict(counts=counts, rejected=failed, submitted_path=upstream, outside=outside)


def summarize(traces):
    totals = {}
    ids = set()
    for trace in traces:
        if trace["id"] in ids:
            raise ValueError("Each task may appear only once per arm.")
        ids.add(trace["id"])
        for group, counts in analyze(trace).items():
            totals.setdefault(group, Counter()).update(counts)
    if not ids:
        raise ValueError("No traces.")
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arms", type=Path, nargs="+")
    for root in parser.parse_args().arms:
        stats = summarize(json.loads(p.read_text()) for p in sorted(root.glob("*.json")))
        print(root, json.dumps(stats, sort_keys=True))
