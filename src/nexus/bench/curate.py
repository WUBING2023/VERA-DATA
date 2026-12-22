"""DataPrep Quality. Recompute source selection scores from label-free kernel features."""
import json
import math
import subprocess
import sys

from ..algorithms.coverage import coverage
from . import pinned, protect_solver, read, require, sha, write

VIEWS = ("main", "replicate")


def solve(job):
    require(job.case in ("default", "all", "specialist", "kernel", "shortlist"),
            "Use kernel, specialist or shortlist")
    protect_solver("/scoring-side/", "/predictions.json", "/comparison/", "/board-measured.json",
                   "/round2-20261202/judge/", "/round2-20261202/summary.json")
    if job.case in {"specialist", "shortlist"}:
        from .panel import predict
        return predict(job)
    source = job.project/"receipts/quality-das-template-v1"
    plan = read(pinned(source/"plan.json", "b20860546a16ed27f300645f42ae776d007e67a5cfc974edb64d47e9597eaf22"))
    raw = pinned(source/"statistics.jsonl", "00bbbe6cf5c369ad4e9b7533c71763c82832974d68f28d655dbae7b1c7c43a3f")
    log = [json.loads(line) for line in raw.read_bytes().splitlines()]
    require(log[0]["input_digest"] == plan["input_digest"] and "finish" in log[-1], "Incomplete kernels")
    features = {item["key"]: item for item in log[1:-1]}
    require(len(features) == len(log)-2 and set(features) == set(plan["indices"]), "Missing feature set")
    for key, item in features.items():
        require(item["pair_digest"] == plan["pair_sha256"][key], "Changed training sample")
    write(job.pred/"subset.json", {d: sorted(pool) for d, pool in plan["pools"].items()})
    for view in VIEWS:
        methods = {}
        for domain, pool in plan["pools"].items():
            for candidate in pool:
                r = features[f"{view}/{candidate}"]["statistics"][domain]
                require((r["n"], r["m"]) == (32, 64) and len(r["max_per_proxy"]) == 64,
                        "Different source or target sample size")
                covered = coverage(r["max_per_proxy"])
                distance = r["xx"]/1024 + r["yy"]/4096 - r["xy"]/1024
                require(distance >= -1e-12 and 0 <= covered <= 1.00000001, "Invalid kernel")
                das = -math.sqrt(max(0., distance))
                estimates = {"das_qwen3": das, "nexus_proxy_coverage": covered,
                             "nexus_centroid_cover": (das - math.sqrt(max(0., 2*(1-covered))))/2}
                for method, value in estimates.items():
                    methods.setdefault(method, {}).setdefault(domain, {})[candidate] = value
        write(job.pred/f"{view}.json", {"methods": methods})
    return dict(domains=len(plan["pools"]), pairs_per_view=sum(map(len, plan["pools"].values())),
                views=list(VIEWS), primary="nexus_proxy_coverage", calls=0, features_sha256=sha(raw),
                conditions="frozen 32/64 kernels, not a new embedding or fine-tuning run")


def grade(job, seal):
    judge = pinned(job.delivery/"quality_judge_20261202.py",
                   "37378afe663f0d2e68755162ebc4b6d9679264d4c5d8b99efef3996fd518fc93")
    check = pinned(job.project/"scoring-side/quality-20261202/replay_official.py",
                   "56b7d8a3e7734988913769f7d49cac5b162deffa8c0b33ad3a0038f8b4537688")
    results = {}
    specialist = job.case in {"specialist", "shortlist"}
    reference = "das" if specialist else "das_qwen3"
    for view in (["specialist"] if specialist else VIEWS):
        pred, score = job.pred/f"{view}.json", job.score/f"{view}.json"
        replay = job.score/f"{view}-official.json"
        with (job.score/f"{view}.log").open("xb") as stream:
            for args in ([judge, "quality", pred, score, "--reference", reference,
                          "--subset", job.pred/"subset.json"], [check, pred, score, replay]):
                subprocess.run([sys.executable, "-B", "-X", "utf8", *args], check=True, cwd=job.project,
                               stdout=stream, stderr=subprocess.STDOUT, timeout=300)
        metrics, ref = read(score), read(replay)
        require(sha(pred) == metrics["predictions_sha256"] and ref["max_abs_difference"] < 1e-10,
                "Inconsistent official coefficient")
        results[view] = dict(mean_r=metrics["descriptive_mean_over_domains"], full=metrics["full_panel"],
                             checked=ref["verified_coefficients"], max_error=ref["max_abs_difference"])
        if specialist:
            results[view]["domains"] = {
                name: {d: info["pearson"]["mean"] for d, info in values.items()}
                for name, values in metrics["methods"].items()}
    return results
