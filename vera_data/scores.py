"""Recalculate the report's primary contrasts from the distributed scoring units.

The input contains counts and summaries only. A score is historical. Running
this module does not issue model requests or solve any benchmark tasks.
"""
from __future__ import annotations

from hashlib import sha256
from importlib.resources import files
import json
from math import isfinite
from statistics import fmean as mean

DIGEST = "f51076b2bdb297270876729af7051b94ba1dcfe321381845da22db1295bdb7f9"


def check(ok, name):
    if not ok:
        raise ValueError(f"Inconsistent scoring units: {name}")


def load():
    # Allow a checkout with CRLF line endings.
    raw = files("vera_data").joinpath("evidence.json").read_bytes().replace(b"\r\n", b"\n")
    check(sha256(raw).hexdigest() == DIGEST, "evidence.json checksum")
    return json.loads(raw)


def _paired(rows, count, denominator, scale=1):
    check(len(rows) == count and sum(v[0] for v in rows.values()) == denominator, "paired coverage")
    for n, a, b in rows.values():
        check(all(type(x) is int for x in (n, a, b)) and n > 0 and 0 <= min(a, b) <= max(a, b) <= scale*n,
              "paired counts")


def compute(record):
    check(record["schema"] == 1, "schema")
    panels = record["comparisons"]
    out = {}

    def add(key, metric, reference, x, y, unit="%", **detail):
        low, factor = (-1, 1) if unit == "r" else (0, 100)
        check(all(isfinite(a) and low <= a <= 1 for a in (x, y)), key)
        out[key] = dict(metric=metric, reference=reference, unit=unit, nexus=x*factor,
                        comparator=y*factor, difference=(x-y)*factor, detail=detail)

    m = panels["MaDI-Bench"]
    check(len(m) == 20 and sum(v[0] for v in m.values()) == 15548, "MaDI coverage")
    for total, a, b in m.values():
        check(a[3] == b[3], "same entity counts")
        for correct, evaluated, matched, reference in (a, b):
            check(0 < evaluated <= total and 0 <= correct <= evaluated and 0 < matched <= reference,
                  "MaDI strict counts")

    def strict(row):
        correct, evaluated, matched, reference = row
        return (correct/evaluated) * (matched/reference)

    check({k.split("/")[0] for k in m} == {"companies", "music", "games", "papers", "products"}
          and all({k.split("/")[1] for k in m if k.startswith(d + "/")} ==
                  {"base", "easy", "medium", "hard"} for d in {k.split("/")[0] for k in m}), "MaDI cells")
    add("MaDI-Bench", "Strict fusion", "Claude Code P4, rescored tables",
        *(mean(strict(row[i]) for row in m.values()) for i in (1, 2)),
        tasks=len(m), correct_values=[sum(t[i][0] for t in m.values()) for i in (1, 2)])

    auto = panels["AutoDCWorkflow"]
    rows = [r for topic in auto["by_topic"].values() for r in topic]
    check(len(auto["by_topic"]) == 6 and len(rows) == 142 and
          all(len(r) == 3 and all(0 <= v <= 1 for v in r) for r in rows), "cleaning tasks")
    ref = auto["paper_table_7"]
    check(max(ref, key=lambda k: ref[k][0]) == "Gemma 2 27B", "paper comparator")
    add("AutoDCWorkflow", "Answer F1", "AutoDCWorkflow + Gemma 2 27B, paper Table 7",
        mean(r[0] for r in rows), ref["Gemma 2 27B"][0], requests=len(rows),
        workflow_f1=mean(r[2] for r in rows), column_ratio=mean(r[1] for r in rows),
        extra_correct_cells=auto["restricted"]["strict_matches"] - auto["broad"]["strict_matches"])

    graph = panels["KGI-Bench"]
    check(len(graph["Nexus"]) == len(graph["RDF_llm"]) == 3, "RDF batches")
    stages = []
    for a, b in zip(graph["Nexus"], graph["RDF_llm"], strict=True):
        check(len(a) == len(b) == 3 and all(type(v) is int and v >= 0 for v in a+b) and
              a[0] + a[2] == b[0] + b[2] > 0, "same reference graph")
        stages.append([2*tp/(2*tp + fp + fn) for tp, fp, fn in (a, b)])
    add("KGI-Bench", "RDF fact F1", "RDF_llm port", *stages[-1], cumulative_f1=stages)

    lake = panels["LakeBench"]
    _paired(lake, 4, 3171, scale=10)
    slots = sum(v[0] for v in lake.values()) * 10
    hits = [sum(r[i] for r in lake.values()) for i in (1, 2)]
    add("LakeBench", "Precision@10", "Enhanced DeepJoin port",
        *(h/slots for h in hits), hits=hits, slots=slots)

    dab = panels["DataAgentBench"]
    _paired(dab, 12, 270)
    check(all(r[0] % 5 == 0 for r in dab.values()), "five attempts per question")
    add("DataAgentBench", "Macro Pass@1", "Phoenix query-tool port",
        *(mean(r[i]/r[0] for r in dab.values()) for i in (1, 2)),
        attempts=sum(r[0] for r in dab.values()), passes=[sum(r[i] for r in dab.values()) for i in (1, 2)])

    bird = panels["BIRD"]
    check(len(bird) == 11 and all(len(r) == 4 and all(type(x) is int and x >= 0 for x in r)
                                 for r in bird.values()), "BIRD databases")
    lost, ours, theirs, both = map(sum, zip(*bird.values()))
    total = lost + ours + theirs + both
    check(total == 1534, "BIRD questions")
    add("BIRD", "Execution", "CHESS two-template port", (ours+both)/total, (theirs+both)/total,
        questions=total, correct=[ours+both, theirs+both])

    elt = panels["ELT-Bench"]
    _paired(elt, 100, 202)
    n, a, b = map(sum, zip(*elt.values()))
    add("ELT-Bench", "Tables passed", "OpenHands SDK port, resumed", a/n, b/n, tables=n,
        passed=[a, b], complete_pipelines=[sum(r[i] == r[0] for r in elt.values()) for i in (1, 2)])

    prep = panels["DataPrep-Bench"]
    check(set(prep) == {"math", "science", "medicine"} and all(
        len(domain) == 3 and all(len(row) == 2 and all(-1 <= x <= 1 for x in row) for row in domain.values())
        for domain in prep.values()), "correlations")
    add("DataPrep-Bench", "Pearson r", "Internal DAS, local features",
        *(mean(mean(r[i] for r in d.values()) for d in prep.values()) for i in (0, 1)), unit="r", domains=3)

    check(set(out) == set(panels), "panel list")
    extra = dict(record["additional"])
    other = {}
    for version, data in extra["dab_higher_budget"].items():
        groups = data["by_dataset"]
        check(groups.keys() == dab.keys() and all(groups[k][0] == dab[k][0] and
              0 <= groups[k][1] <= dab[k][0] for k in dab), "separate DAB runs")
        other[version] = dict(pass_at_1_pct=100*mean(v/n for n, v in groups.values()),
                              passes=sum(v for n, v in groups.values()), requests=data["requests"])
    extra["dab_higher_budget"] = other
    check(extra["datagovbench"]["nexus"] is None, "DataGovBench has no score")
    return dict(source=record["source"], comparisons=out, separate_conditions=extra)


def run():
    from .bird_dev import summarize

    evidence = load()
    result = compute(evidence)
    roster = {db: sum(row) for db, row in evidence["comparisons"]["BIRD"].items()}
    result["separate_conditions"]["bird_dev1106_review"] = summarize(roster)
    return result


def show(data):
    print("VERA-DATA | historical comparisons | offline arithmetic")
    print(f"{'Benchmark':<18}{'Metric':<15}{'Nexus':>8}{'Ref.':>9}{'Gap':>10}  Reference")
    for name, r in data["comparisons"].items():
        p = 4 if r["unit"] == "r" else 2
        print(f"{name:<18}{r['metric']:<15}{r['nexus']:>8.{p}f}{r['comparator']:>9.{p}f}"
              f"{r['difference']:>+10.{p}f}  {r['reference']}")
    print("Percentages and percentage-point gaps, except Pearson r. Gaps precede rounding.")
    print("Scope: 8 comparisons. See --json and docs/evaluation.md for separate conditions.")
    if "bird_dev1106_review" in data["separate_conditions"]:
        from .bird_dev import show as show_bird

        show_bird(data["separate_conditions"]["bird_dev1106_review"])
