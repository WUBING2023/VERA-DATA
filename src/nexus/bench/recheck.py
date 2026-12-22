"""Local-only regrade of frozen archives. No new predictions and no model access."""
from collections import Counter, defaultdict
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import sys
from time import monotonic

from . import file_map, pinned, read, require, sha, write


def _dab_roots(job, cards):
    from .investigate import manifest
    domains = {
        "googlelocal": "3f319f6f2687be66d1e2fe517f43ae362412cc7194c354d03fcfee1cb3c95d29",
        "music_brainz_20k": "e298939376f01c97a7f6a21ae0ab9e804a7375dbd7c6b516ae6fad1b7a38a866",
        "stockindex": "e298939376f01c97a7f6a21ae0ab9e804a7375dbd7c6b516ae6fad1b7a38a866",
    }
    results = {}
    for item in cards:
        d, q = item["dataset"], item["query"]
        authority = item["grader_authority"]
        if authority["host"] == "workspace":
            path = (job.project.parents[3]/authority["path"]).resolve(strict=True)
            domain = common = path.parents[3]
            pinned(domain/"manifest.json", domains[d])
        else:
            domain, _ = manifest(job, d)
            common, _ = manifest(job, "agnews")
            path = domain/f"scoring/query_{d}/query{q}/validate.py"
        pinned(path, authority["sha256"])
        results[d, q] = path, domain, common, authority["sha256"]
    require(len(results) == 54, "Missing DAB judges")
    return results


def dab(job):
    from .investigate import COMMIT
    pinned(job.delivery/"score_attached_dab.py",
           "f689959346c44bfcb2319e4dee8aec7369984b326834a69d49a0d0af1c380f78")
    sys.path.insert(0, str(job.delivery))
    from score_attached_dab import grade_in_root
    lock = read(pinned(job.delivery/"question-authorities-v2.json",
                       "a6797dcc2842378de1daf9136185f2c61162346c526ed3d5ad34e5080ca3dff8"))
    require(lock["commit"] == COMMIT, "Unexpected DAB official revision")
    roots = _dab_roots(job, lock["questions"])
    runs = {
        "first": ("night-20261202/e22-learned-desk/full",
                  "71c7a4d1844ce90a2581286ce16bf6f7f425ba5b33d6871d85c5427eb85c8932"),
        "repeat": ("e22-repeat-20261203/e22/full",
                   "c88c7ebf839e3615fc5fe9aa667a9b38f555babd71588997f2398ccb19fb46bf"),
    }
    require(job.case in {"default", "all", *runs}, "Use first, repeat or all")
    results = {}
    for label, (subpath, fingerprint) in runs.items():
        if job.case not in {"all", "default", label}:
            continue
        folder = job.project/"receipts"/subpath
        ref = read(pinned(folder/"original-grades.json", fingerprint))
        require(ref["official_commit"] == COMMIT, "Changed grader revision")
        expected = {(d, q, i) for d, q in roots for i in range(5)}
        entries = {(r["dataset"], r["query"], r["run"]): r for r in ref["rows"]}
        require(len(ref["rows"]) == 270 and set(entries) == expected, "Incomplete DAB archive")
        per_domain = defaultdict(list)
        matches = 0
        with (job.score/(label+".jsonl")).open("x", encoding="utf-8") as out:
            for key, old in sorted(entries.items()):
                d, q, i = key
                path, domain, common, digest = roots[d, q]
                trial = pinned(folder/f"candidate/{d}/{q}-{i}/final.json", old["trace_sha256"])
                answer = read(trial)["answer"]
                require(isinstance(answer, str) and hashlib.sha256(answer.encode()).hexdigest() ==
                        old["answer_sha256"] and digest == old["validator_sha256"], "Unbound DAB answer")
                data = dict(dataset=d, query=q, run=i, answer=answer, commit=COMMIT,
                            grader_path=str(path), grader_sha256=digest, trace_sha256=sha(trial))
                row = grade_in_root(data, domain, common)
                matches += int(row["pass"] == old["pass"])
                per_domain[d].append(int(row["pass"]))
                out.write(json.dumps(row, sort_keys=True)+"\n")
                out.flush()
                if len(per_domain[d]) == 5*sum(1 for name, _ in roots if name == d):
                    print(label, d, sum(per_domain[d]), len(per_domain[d]), flush=True)
        strat = sum(Fraction(sum(v), len(v)) for v in per_domain.values())/len(per_domain)
        results[label] = dict(passes=sum(map(sum, per_domain.values())), total=len(entries),
                              concordant=matches, stratified=float(strat), exact=str(strat),
                              historical_receipt=fingerprint, frozen_commit=ref["frozen_commit"],
                              domains={k: [sum(v), len(v)] for k, v in per_domain.items()})
    return dict(official_commit=COMMIT, historical_solver="E22", task_specific_rules=9,
                current_rules_eligible=False, trials=results)


def bird(job):
    from dataclasses import replace
    from .query import evaluate
    require(job.case in ("all", "default"), "R47 requires the complete Dev set")
    root = job.delivery/"bird-r47-full-dev-sprint"
    frozen = pinned(root/"local-official-dev-format/predict_dev.json",
                    "14c18919766fd85b4e1da549cafb9a3596b07008cdf78272c7e04626088c5868")
    report = evaluate(replace(job, case="all"), frozen, frozen=True)
    results = read(job.score/"ex.json")
    by_db = defaultdict(list)
    for item in results.values():
        by_db[item["db"]].append(int(item["verdict"]["official"]["res"]))
    report.update(predictions_sha256=sha(frozen), historical_solver="R47",
                  databases={k: [sum(v), len(v)] for k, v in by_db.items()})
    return report


def elt(job):
    """Rerun the author's typed comparator. Preserve the historical source content gates."""
    require(job.case in ("default", "all"), "ELT audit retains the full 202-model denominator")
    root = job.project/"contract-trials/round-20261202"
    index = read(pinned(root/"spill202/prejudge.json",
                        "c04805556a77624e082826077d2b9d7cc01f42049a6e405e44391e44c3127fcb"))
    old = read(pinned(root/"spill202/score.json",
                      "cb77e6380e4af411bbd4bff7c0b1fdfb1a6cb978cf31cf44565f44c9a654f281"))
    require(set(index["sealed"]) == set(old["matrix"]) and len(index["sealed"]) == 202,
            "Expected all 202 release-v5 models")
    tasks = {key.split("/")[0] for key in index["sealed"]}
    require(len(tasks) == 100 and tasks == set(index["checks"]), "Missing source checks")
    support = job.project/"pilot_support"
    pinned(support/"score_native_v5_batch.py", "5039573db2920dfb75ab5c516dc2398301162cc67aa172b227309e58577d9b6f")
    sys.path.insert(0, str(support))
    from score_native_v5_batch import reference_identities, evaluate_arm
    judge = job.project/"official-openhands-v5/judge"
    pinned(judge/"reference-manifest.json", "4a606c9f98d0eff160aa7d33d20bcad8d04b0ef25f133b81e4994ed4cdb60147")
    evaluation = judge/"author-v5-snowflake-evaluators/evaluation"
    pinned(evaluation/"eva_stage2.py", old["judge_sha"])
    paths = read(judge/"reference-manifest.json")["references"]
    names = [Path(k).relative_to("gt_snowflake").with_suffix("").as_posix() for k in paths if k.endswith(".csv")]
    original = {k.casefold(): k for k in names}
    require(len(names) == len(original) == 202 and set(original) == set(index["sealed"]),
            "Different or ambiguous ELT target names")
    pairs = [dict(task=k.split("/")[0], model=k.split("/")[1]) for k in sorted(names)]
    reference, _ = reference_identities(judge, pairs)
    results = {}
    for arm, name in (("verify", "nexus"), ("sdkcheck", "openhands_port")):
        files = {}
        for key, row in index["sealed"].items():
            frozen = row[arm]["file"]
            if frozen is not None:
                path = (root/frozen["path"]).resolve(strict=True)
                require(path.is_relative_to(root), "ELT prediction outside snapshot")
                files[tuple(original[key].split("/"))] = pinned(path, frozen["sha"])
        print(name, len(files), "verified frozen tables", flush=True)
        comparison = evaluate_arm(evaluation, reference, files, tasks, job.score/name)
        table_results = {}
        success = Counter()
        for k in sorted(index["sealed"]):
            t, model = original[k].split("/")
            actual = comparison.get(t, {}).get(model, comparison.get(t, {}).get(model.casefold(), {}))
            available = (t, model) in files
            passed = available and actual.get("match") is True
            gate = index["checks"][t]["passed"]
            strict = passed and gate
            historic = old["matrix"][k][arm+"_r"]
            table_results[k] = dict(output=available, typed=passed, strict=strict, frozen_source_gate=gate,
                                    identical=passed == historic["stage2_match"] and strict == historic["match"])
            success[t] += int(strict)
        counts = Counter(row["task"] for row in pairs)
        write(job.score/(name+".json"), table_results)
        results[name] = dict(frozen=len(files), typed=sum(x["typed"] for x in table_results.values()),
                             passed=sum(success.values()), pipelines=sum(success[k] == counts[k] for k in tasks),
                             concordant=sum(x["identical"] for x in table_results.values()))
    rest = read(pinned(job.delivery/"rest-dec02.json",
                       "bd4b3a18fb277004938a8bc91149ba169898a54c3ced032af6df2e1b11a42db3"))
    for path, fingerprint in {**rest["evidence"], **rest["source_files"]}.items():
        pinned(job.project/path, fingerprint)
    return dict(tasks=len(tasks), models=len(index["sealed"]), results=results, source_gate="frozen",
                cloud_dual_judge=False,
                archival_rest_only={k: [v["exact_streams"], v["seconds"]] for k, v in rest["trials"].items()})


def run(job):
    profiles = {"investigate": dab, "query": bird, "build": elt}
    require(job.spec.key in profiles and not job.live and not job.data,
            "Select an offline archive with a registered score protocol.")
    require(job.project.is_dir() and not job.out.is_relative_to(job.project.parent), "Invalid paths")
    job.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    job.score.mkdir()
    start = monotonic()
    report = profiles[job.spec.key](job)
    write(job.out/"recheck.json", dict(archive_only=True, profile=job.spec.key, case=job.case,
          grader=sha(Path(__file__)), calls=0, submitted=False, scores=file_map(job.score),
          seconds=round(monotonic()-start, 3), result=report))
    print(json.dumps(report, ensure_ascii=False), flush=True)
