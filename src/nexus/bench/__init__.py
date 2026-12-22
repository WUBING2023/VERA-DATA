"""Explicit, offline-by-default research entry points. Never registered as agent tools."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys

from ..algorithms.routing import Algorithm


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(Path(path).read_bytes())


def write(path, data):
    with Path(path).open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
        out.write("\n")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pinned(path, expected):
    require(sha(path) == expected, "Changed input or executable: " + Path(path).name)
    return path


def file_map(folder):
    result = {}
    for path in sorted(folder.rglob("*")):
        require(not path.is_symlink(), "Symlinks are not prediction files")
        if path.is_file():
            result[path.relative_to(folder).as_posix()] = sha(path)
    return result


def source_hash(paths, root):
    pairs = [(p.relative_to(root).as_posix(), sha(p)) for p in sorted(paths)]
    return hashlib.sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest()


def protect_solver(*fragments):
    """Tripwire against known score/answer paths, not a sandbox for untrusted code."""
    import os
    def check(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)):
            name = os.fsdecode(args[0]).replace("\\", "/").casefold()
            if any(s in name for s in fragments):
                raise PermissionError("Scoring asset denied to solver")
    sys.addaudithook(check)


@dataclass(frozen=True)
class Job:
    spec: Algorithm
    project: Path
    out: Path
    data: Path | None
    case: str
    live: bool
    max_calls: int
    scoring_dir: str = "scoring"

    @property
    def pred(self):
        return self.out / "predictions"

    @property
    def score(self):
        return self.out / self.scoring_dir

    @property
    def delivery(self):
        return self.project / "deliverables"


def one_tool(tool, tables, params, question, writable=None):
    """Use the ordinary product executor, with a fixed benchmark binding instead of a chat."""
    from ..harness.agent import plan_request
    from ..governance_dag import DagScope
    from ..store import digest

    def choose(context):
        if not context["history"]:
            return {"tool": tool, "inputs": list(tables), "params": params}
        handle = context["history"][-1].get("result")
        return {"tool": "finish", "inputs": [handle]} if handle else {"tool": "review"}

    scope = DagScope(organization="public", principal="bench", purpose="benchmark",
                     policy_fingerprint=digest([tool, list(tables), params, writable or {}]))
    result = plan_request(question, tables, scope=scope, writable=writable or {}, planner=choose, max_steps=8)
    require(result.status == "candidate", f"{tool} failed: {result.reason}")
    return result
