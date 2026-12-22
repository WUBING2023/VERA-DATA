"""AutoDCWorkflow. Rebuild workflows and tables with the protected research worker."""
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile
import json
import hashlib

from . import pinned, read, require, sha, source_hash, write


def paths(job):
    home = job.delivery/"autodcworkflow-scope-20261201-v3/full"
    solver = home/"solver"
    require(source_hash(solver.glob("*.py"), solver) ==
            "146f9c42818d8792f58f6ce1f336749706b495caec682a8f3ebd82ad983204df",
            "Restore the frozen AutoDC worker")
    return home, solver


def solve(job):
    require(job.case in ("default", "all", "shared"), "AutoDC uses the complete release")
    home, solver = paths(job)
    inp = job.out/"inputs"
    inp.mkdir()
    config = read(home/"inputs/config.json")
    requests = pinned(home/"inputs/requests.json",
                      "0e255a340976d8c00665659e997c99345bcb7f84760aedf1fb42e28ac83c2d72")
    tasks = read(requests)["cases"]
    require(len(tasks) == len(config["raw_paths"]) == 142, "Incomplete AutoDC raw data")
    for task in tasks:
        pinned(config["raw_paths"][str(task["id"])], task["raw_sha256"])
    config["output"] = str(job.pred)
    write(inp/"config.json", config)
    (inp/"requests.json").write_bytes(requests.read_bytes())
    java = Path(config["java"]).resolve(strict=True)
    require(java.name.lower() in ("java", "java.exe"), "Missing Java runtime")
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "ComSpec") if k in os.environ}
    system = Path(env["SystemRoot"])/"System32" if "SystemRoot" in env else Path("/usr/bin")
    env.update(PATH=os.pathsep.join([str(java.parent), str(system)]), TEMP=str(job.pred),
               TMP=str(job.pred), PYTHONUTF8="1")
    script = Path(__file__).with_name("clean_worker.py") if job.case=="shared" else solver/"autodc_scope_worker.py"
    cmd = [sys.executable, "-X", "utf8", "-B", str(script), str(inp/"config.json")]
    protected = read(home/"execution.json")["probe_arguments"]
    require(protected and all(Path(x).is_file() for x in protected), "Missing negative access probes")
    for stage, args in [("probe", protected), ("solve", [])]:
        with (job.out/(stage+".log")).open("xb") as stream:
            subprocess.run(cmd + args, cwd=solver, env=env, stdout=stream, stderr=subprocess.STDOUT,
                           timeout=900, check=True)
        if stage == "probe":
            test = read(job.out/"probe.log")
            require(test["read_denials"] == protected and test["nonloopback_denied"],
                    "Worker data boundary did not hold")
    stats = read(job.pred/"observations.json")
    taps = {}
    if job.case=="shared":
        taps, = [json.loads(row.split(" ",1)[1]) for row in (job.out/"solve.log").read_text("utf8").splitlines()
                 if row.startswith("shared_clean_functions ")]
        require(taps.get("select_type",0)>0, "Shared AutoDC type inference did not run")
    with ZipFile(job.pred/"scope.zip") as predictions:
        raw = predictions.read("predictions.json")
        rows = json.loads(raw)["rows"]
    require(len(rows) == 142, "Missing predictions")
    return dict(tasks=len(tasks), outputs=sum(x["status"] == "ok" for x in rows),
                calls=stats["new_model_calls"], protected_paths=len(protected),
                predictions_sha256=hashlib.sha256(raw).hexdigest(), requests_sha256=sha(requests),
                method=config["method"], arm="scope", shared_functions=taps)


def grade(job, seal):
    home, solver = paths(job)
    scorer = pinned(job.project/"work/cleanroom_judge.py",
                    "03cd85c604ede67b40e7b1ba9510de0934fe56be60a5c3d206fc4cfe23ff836e")
    requests = pinned(home/"inputs/requests.json", seal["result"]["requests_sha256"])
    ids = [str(t["id"]) for t in read(requests)["cases"]]
    target = job.score/"scope.json"
    cmd = [sys.executable, "-B", "-X", "utf8", str(scorer), str(job.pred/"scope.zip"),
           "--prediction-sha256", seal["result"]["predictions_sha256"], "--source-dir", str(solver),
           "--method", seal["result"]["method"], "--output", str(target), "--ids", *ids]
    env = dict(os.environ, TEMP=str(job.score), TMP=str(job.score))
    env.pop("PYTHONPATH", None)
    with (job.score/"judge.log").open("xb") as stream:
        subprocess.run(cmd, env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=600, check=True)
    scores = read(target)
    require(len(scores["rows"]) == len(ids) == 142, "No reduced denominator")
    return dict(judge="cleanroom_judge", sha256=sha(scorer), tasks=len(ids),
                errors=sum(bool(t["errors"]) for t in scores["rows"]),
                **{metric: scores["all"][metric]["failure_zero_mean"]
                   for metric in ("answer", "column", "workflow")})
