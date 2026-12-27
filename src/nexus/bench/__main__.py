"""Separate solve/grade processes for the eight frozen research profiles."""
import argparse
from dataclasses import replace
from importlib import import_module
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from time import monotonic

from ..algorithms import ALGORITHMS, lookup
from . import Job, file_map, read, require, sha, source_hash, write

PROFILES = {
    "seek": ("OpenData Join", "frozen_ranker", "ranking.jsonl.gz"),
    "clean": ("AutoDCWorkflow 142", "deterministic", "scope.zip"),
    "fuse": ("MaDI", "frozen_upstream", "fused.csv.gz"),
    "link": ("film_10k RDF", "frozen_predicate_map", "result.nt.gz"),
    "curate": ("Quality", "frozen_training_features", "main.json + replicate.json or specialist.json"),
    "query": ("BIRD Dev", "metered", "predict_dev.json"),
    "investigate": ("DataAgentBench", "metered", "answers.jsonl"),
    "build": ("ELT local", "metered", "prediction/*.csv"),
}


def engine(spec):
    root = Path(__file__).resolve().parents[1]
    paths = [root/"bench"/name for name in ("__init__.py", "__main__.py", spec.key+".py")]
    if PROFILES[spec.key][1] == "metered":
        paths += [root/"bench"/name for name in ("model.py", "query_engine.py")]
    if spec.key == "curate":
        paths.append(root/"bench"/"panel.py")
    if spec.key == "clean":
        paths.append(root/"bench"/"clean_worker.py")
    if spec.key == "investigate":
        paths += [root/"bench"/name for name in ("dab_sources.py", "dab_native.py",
                                                 "dab_evidence.py", "duckdb_repair.py")]
        # This is a classifier training input. A different set of synthetic
        # examples changes the solver even if all Python files are identical.
        paths.append(root/"algorithms"/"fictional_desks.json")
    if spec.key == "query":
        paths.append(root/"bench"/"bird_candidates.py")
        paths.append(root/"bench"/"identity_adapter.py")
        paths.append(root/"bench"/"bird_grounded.py")
        paths.append(root/"bench"/"bird_portfolio.py")
        paths.extend((root/"algorithms"/"sql_grounding").glob("*.py"))
    if spec.key == "build":
        paths += [root/"bench"/name for name in ("elt_sources.py", "elt_rest.py", "duckdb_repair.py",
                                                 "elt_contract.py")]
    paths.extend((root / "algorithms").glob("*.py"))
    if spec.key == "seek":
        paths.append(root/"algorithms"/"discovery_trees.json")
    # Link executes the product's entity linker. Do not invalidate unrelated
    # standalone source extractions when the chat planner is being worked on.
    if spec.key == "link":
        paths.extend((root / "harness").glob("*.py"))
    return source_hash(paths, root)


def run_mode(job):
    method = PROFILES[job.spec.key][1]
    if job.spec.key == "query" and job.case in {"r47", "r48", "r49", "r51", "r53"}:
        method = "frozen_candidates"
    if job.spec.key == "build" and job.case in {"rest", "rest-stock"}:
        method = "rest_source_only"
    if job.spec.key == "link" and job.case in {"ontology", "ontology-upstream"}:
        method = "ontology_only"
    return method


def run_job(job, command):
    method = run_mode(job)
    live_profile = method == "metered"
    require(not sys.flags.optimize, "Run with Python assertions enabled")
    require(job.project.is_dir(), f"Missing trusted project: {job.spec.project}")
    require(not job.out.is_relative_to(job.project.parent), "Use an output folder outside the research inputs")
    if job.data:
        require(not job.out.is_relative_to(job.data), "Keep outputs outside inputs")
    if command == "solve":
        require(job.live == live_profile, "Use --live only for metered model profiles")
        require(not job.live or 1 <= job.max_calls <= 512, "Set 1–512 calls per authorized batch")
        job.out.mkdir(mode=0o700, parents=True, exist_ok=False)
        job.pred.mkdir()
    else:
        seal = read(job.out/"seal.json")
        require(seal["profile"] == job.spec.key and seal["case"] == job.case, "Wrong profile or case")
        require(seal["predictions"] == file_map(job.pred), "Changed or missing predictions")
        if "calls_sha256" in seal:
            require(seal["calls_sha256"] == file_map(job.out/"calls"), "Trace changed")
        require(not (job.out/"score.json").exists(), "Already scored. Existing results are immutable")
        if job.score.exists():
            count = 2
            while (job.out/f"scoring-{count}").exists():
                count += 1
            job = replace(job, scoring_dir=f"scoring-{count}")
        job.score.mkdir()
    original = engine(job.spec)
    began = monotonic()
    try:
        module = import_module("." + job.spec.key, __package__)
        stats = module.solve(job) if command == "solve" else module.grade(job, seal)
    except Exception as exc:
        # Write only within a directory we created for this attempt.
        directory = job.out if command == "solve" else job.score
        write(directory/(command + "-failure.json"), {"stage": command, "exception": type(exc).__name__})
        raise
    require(original == engine(job.spec), "Code changed while running")
    common = dict(profile=job.spec.key, benchmark=job.spec.benchmark, case=job.case,
                  engine=original, seconds=round(monotonic()-began, 3),
                  python=platform.python_version(), result=stats, submitted=False)
    if command == "solve":
        predictions = file_map(job.pred)
        require(bool(predictions), "Missing predictions")
        write(job.out/"seal.json", dict(common, predictions=predictions, live=job.live,
                                      calls_sha256=file_map(job.out/"calls"),
                                      max_calls=job.max_calls, mode=method))
    else:
        require(seal["predictions"] == file_map(job.pred), "Scoring changed predictions")
        write(job.out/"score.json", dict(common, seal_sha256=sha(job.out/"seal.json"),
                                        solver_engine=seal["engine"], scoring_dir=job.scoring_dir,
                                        scores=file_map(job.score)))
    print(json.dumps({k: common[k] for k in ("profile", "case", "seconds", "result")},
                     ensure_ascii=False, allow_nan=False), flush=True)


def worker_env(live=False):
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "COMSPEC", "NUMBER_OF_PROCESSORS",
               "PROCESSOR_ARCHITECTURE", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
               "PYTHONPATH", "LANG", "LC_ALL", "HOME", "JAVA_HOME", "LD_LIBRARY_PATH", "VIRTUAL_ENV",
               "NEXUS_BENCH_PROJECTS"}
    if live:
        allowed.update({"OPENAI_BASE_URL", "OPENAI_API_BASE", "OPENAI_API_KEY", "NEXUS_RESEARCH_MODEL"})
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", LANGSMITH_TRACING="false",
               LANGCHAIN_TRACING_V2="false", PYTHONHASHSEED="0", OMP_NUM_THREADS="2",
               POLARS_MAX_THREADS="2", OPENBLAS_NUM_THREADS="2")
    return env


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("list", "run", "solve", "grade", "recheck", "verify"))
    parser.add_argument("profile", nargs="?")
    parser.add_argument("--assets", type=Path, default=os.environ.get(
        "NEXUS_BENCH_PROJECTS", "runs/nexus-research-programs/projects"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--data", type=Path, help="Separate precomputed feature root, e.g. MaDI")
    parser.add_argument("--case", default="default",
                        help="Public case(s). Examples: investigate evidence, build audit@frozen, query r47, r48, r49, r51, r53 or batch-1, "
                             "curate specialist, fuse games/base, build student_loan or rest, link ontology")
    parser.add_argument("--live", action="store_true", help="Enable a bounded, metered benchmark solver")
    parser.add_argument("--max-calls", type=int, default=4)
    args = parser.parse_args(argv)
    if args.command == "list":
        for item in ALGORITHMS:
            offline = {"query": "r47, r48, r49, r51, r53", "build": "rest, rest-stock", "link": "ontology"}.get(item.key)
            extra = [f"offline --case {offline}"] if offline else []
            print(item.key, item.benchmark, *PROFILES[item.key], *extra, sep=" | ")
        return 0
    if not args.profile or not args.out:
        parser.error("Choose an algorithm or benchmark and a new --out folder.")
    spec = lookup(args.profile)
    if spec.key == "investigate" and args.command in {"run", "solve"} and args.case == "default":
        # A tiny source-native smoke test. Projected stores require an explicit case.
        args.case = "native@agnews:1"
    if args.live and args.command not in ("run", "solve"):
        parser.error("Live inference is permitted only during solving.")
    if args.command == "verify":
        from .receipts import verify
        print(json.dumps(verify(args.out, spec.key)))
        return 0
    if args.out.resolve().is_relative_to(args.assets.resolve()):
        parser.error("Use an output outside the frozen research inputs.")
    if args.command == "run":
        # No credentials or in-memory solver state are passed to the grading process.
        for stage in ("solve", "grade"):
            args_ = [sys.executable, "-B", "-X", "utf8", "-m", "nexus.bench", stage, spec.key,
                     "--assets", str(args.assets), "--out", str(args.out)]
            if args.data:
                args_ += ["--data", str(args.data)]
            if stage == "solve":
                args_ += ["--case", args.case, "--max-calls", str(args.max_calls)]
                if args.live:
                    args_.append("--live")
            env = worker_env(stage == "solve" and args.live)
            rc = subprocess.call(args_, env=env)
            if rc:
                return rc
        return 0
    case = read(args.out/"seal.json")["case"] if args.command == "grade" else args.case
    job = Job(spec, (args.assets/spec.project).resolve(), args.out.resolve(),
              args.data.resolve(strict=True) if args.data else None, case, args.live, args.max_calls)
    if spec.key in {"build", "investigate"}:
        # Force portable pandas kernels in this CLI worker. Some archived environments
        # contain optional accelerators compiled for an incompatible NumPy ABI.
        for name in ("numexpr", "bottleneck"):
            sys.modules.setdefault(name, None)
    if args.command == "recheck":
        from .recheck import run
        run(job)
    else:
        run_job(job, args.command)
    return 0


if __name__ == "__main__":
    # Strip unrelated environment variables even for a direct grade/recheck invocation.
    isolated = worker_env("--live" in sys.argv and len(sys.argv) > 1 and sys.argv[1] in ("solve", "run"))
    os.environ.clear()
    os.environ.update(isolated)
    sys.exit(main())
