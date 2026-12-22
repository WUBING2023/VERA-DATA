"""The ELT-Bench v5 REST extraction subtask. Loopback only. No destination writes.

The historical CDK is a separate, existing Windows environment. It is never
installed into the product and receives neither product variables nor model keys.
"""
import os
import subprocess
import sys

from . import pinned, read, require, sha, source_hash

FROZEN = "1f01b1de5b0afb72a9beeca5fd3618e18c818b131afaebb738159f3c9e65dbc9"
# Keep the library search path of the launcher only in the outer process.
# The CDK's own venv must resolve its own packages.
BOOT = """
import os, runpy, sys
os.environ.pop('PYTHONPATH', None)
sys.modules['numexpr'] = sys.modules['bottleneck'] = None
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def runtime(project):
    from .elt_sources import RELEASE
    root = project/"contract-trials/rest-dec02"
    support = project/"pilot_support"
    prior = root.parent/"v5-task-source-lifecycle-v1"
    require(source_hash(root.glob("*.py"), root) == FROZEN
            and source_hash(support.glob("*.py"), support) ==
            "154ec53bf3f12dccbbf49736b78a5067adfbf6c3967e836d56cb81d04204b5ba", "Missing frozen ELT workers")
    pinned(prior/"cdk430/cdk430-frozen-win312.txt",
           "14a7720cd3302ac9425efc8f68e4a7f04cdc1292fdbe932f71cca444dcda8bd2")
    python = pinned(prior/"cdk430/env/Scripts/python.exe",
                    "8afe555632efdbf8b01309532efc9389c5d4417fac976f6ee4389c7750772745")
    source = project/"official-openhands-v5/input"
    pinned(source/"source-archives/data_api.zip",
           "bee1e91bd4ec5f6dc6d97abf3a618881ab7b33c5cadcfc3edf51ba4eec2ce4fc")
    pinned(source/"author-rest-source/setup/elt_snowflake.yaml",
           "3dfbd447f8d1d477af484118e66c08991dd026a760aed98784fcec728462ae42")
    return root, python, RELEASE


def invoke(root, name, args, log, timeout):
    from .__main__ import worker_env
    require(name in ("trial_v2.py", "score.py", "check_pages.py"), "Unsupported loader command")
    command = [sys.executable, "-B", "-X", "utf8", "-c", BOOT, name, *args]
    env = worker_env()
    env.update(NO_PROXY="127.0.0.1,localhost", DO_NOT_TRACK="1", AIRBYTE_DISABLE_TELEMETRY="true")
    with log.open("xb") as stream:
        subprocess.run(command, env=env, cwd=root, stdout=stream, stderr=subprocess.STDOUT,
                       timeout=timeout, check=True)


def solve(job):
    require(not job.live and job.case in {"rest", "rest-stock"}, "Offline REST profile only")
    root, python, release = runtime(job.project)
    require(root.drive.casefold() == job.out.drive.casefold(), "Use the same volume as the REST tools")
    from .__main__ import worker_env
    version = subprocess.check_output([python, "-I", "-B", "-c",
                 "from importlib.metadata import version;print(version('airbyte-cdk'))"],
                 timeout=30, env=worker_env(), text=True).strip()
    require(version == "4.3.0", "Different Airbyte CDK")
    args = [os.path.relpath(job.pred/"rest", root), "byte"]
    if job.case == "rest":
        args.extend(["--runner", "buffered_cursor.py"])
    invoke(root, "trial_v2.py", args, job.out/"reader.log", 1550)
    outcome = read(job.pred/"rest/read.json")
    plan = read(job.pred/"rest/plan.json")
    require(len(set(plan["order"])) == len(plan["order"]) == 193 and plan["seconds"] == 1100
            and plan["order_rule"] == "byte" and plan["mode"] == "mixed", "Unexpected REST scope")
    return dict(calls=0, cdk=version, code=FROZEN, release=release, deadline=1100,
                planned=len(plan["order"]), rows=sum(outcome["rows"].values()),
                stop=outcome["resources"]["terminate_reason"], seconds=outcome["seconds"],
                scope="ELT REST extraction only, no warehouse or final dataset score")


def grade(job, seal):
    root, _, _ = runtime(job.project)
    pinned(root/"reference.json", "299a1d3f5f185a2a6fbddf8af5f9ffc7ebfd3802834e9a1005b7fa761e3e2f5f")
    pinned(root.parent/"v5-task-source-lifecycle-v1/full-original-rest-cdk430/receipt.json",
           "32c5c21e557a842ba46e408438d512ce8505fcbce205141d70c9401ada7910a0")
    pinned(job.project/"official-openhands-v5/input/author-rest-source/evaluation/table.json",
           "4adb5bdbbc8b223c104c89d67ce7182b37d6eaf0315d434ca8906b08dd87ef85")
    output = os.path.relpath(job.score/"streams", root)
    name = os.path.relpath(job.pred/"rest", root)
    invoke(root, "score.py", [output, name], job.score/"score.log", 150)
    invoke(root, "check_pages.py", [output], job.score/"pages.log", 150)
    summary = read(job.score/"streams.json")
    stat = summary["runs"][name]
    pages = read(job.score/"streams-pages.json")["runs"][name]
    totals = stat["groups"]["all"]
    require(summary["independent_http_reference_available"] and not summary["reference_count_mismatches"]
            and totals["streams"] == 193 and totals["expected_rows"] == 8798969
            and totals["exact_complete_streams"] == pages["checked_streams"], "Changed source judge")
    return dict(streams=193, pipelines_with_rest=86, exact_streams=totals["exact_complete_streams"],
                ordered_content_matches=totals["independent_hash_pass_streams"], rows=totals["rows_emitted"],
                expected_rows=totals["expected_rows"], exact_groups=totals["hash_pass_groups"],
                pages_mismatched=len(pages["completed_stream_request_mismatches"]), http_errors=stat["http_errors"],
                read_seconds=stat["seconds"], cap_seconds=1100, scorer_sha=sha(root/"score.py"),
                official_cloud_run=False, metric="REST read only")
