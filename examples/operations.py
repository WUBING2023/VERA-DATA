"""Run eight operations and one composition on synthetic data, with explicit plans.

Usage: python -m examples.operations (from the unpacked source tree).
Only the planner is scripted. All operators run through the local workspace.
No model API is called. This example does not solve benchmark questions.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from nexus.harness.local import LocalWorkspace, plan_files
from research.eight_examples import EXAMPLES, prepare
from research.score_eight_examples import compare


STEPS = {
    "seek": [("rank_links", "shipments receipts storage", {"column": "waybill"})],
    "clean": [("parse_quantity", "arrivals", dict(column="quantity", target="units"))],
    "fuse": [("vote_with_exceptions", "inspection", dict(first="warehouse", second="carrier",
                                                          third="supplier", target="consensus"))],
    "link": [("link_entities", "incoming existing", dict(left_id="id", left_label="label",
                                                        left_type="kind", right_id="id",
                                                        right_label="label", right_type="kind"))],
    "investigate": [("probe_relation", "purchases", dict(column="signed_on", keep="present")),
                    ("append_lookup", "@ stores", dict(value="region", target="region")),
                    ("summarize_groups", "@", dict(group="region", sum_integer="amount"))],
    "query": [("extreme_groups", "sales", dict(group="store", amount="amount", direction="highest"))],
    "build": [("reconcile_sync", "before after", dict(connection="connection", job="job", status="status"))],
    "curate": [("rank_training_sources", "targets samples",
                dict(target_text="goal", source="source", sample="example"))],
    "combined": [("parse_quantity", "orders", dict(column="quantity", target="units")),
                 ("extreme_groups", "@", dict(group="vendor", amount="units", direction="highest"))],
}


def scripted(steps):
    calls = iter(steps)

    def choose(ctx):
        last = ctx["history"][-1].get("result") if ctx["history"] else None
        step = next(calls, None)
        if step is None:
            return {"tool": "finish", "inputs": [last]} if last else {"tool": "review"}
        method, sources, params = step
        return dict(tool=method, inputs=[last if name == "@" else name for name in sources.split()], params=params)
    return choose


def run():
    results = {}
    with TemporaryDirectory(prefix="vera-operations-") as directory:
        for key, steps in STEPS.items():
            root = Path(directory) / key
            question, spec = prepare(key, root)
            before = {p.name:p.read_bytes() for p in root.iterdir()}
            candidate = plan_files(LocalWorkspace.model_validate(spec), root, question, scripted(steps))
            if candidate.status != "candidate":
                raise RuntimeError(f"{key}: {candidate.reason}")
            expected = ["clean", "query"] if key == "combined" else [key]
            if candidate.planning["contributing"] != expected or not compare(key, candidate.value, candidate.trace):
                raise RuntimeError(f"{key}: unexpected answer or contributing method")
            if before != {p.name:p.read_bytes() for p in root.iterdir()}:
                raise RuntimeError(f"{key}: source changed")
            results[key] = dict(operations=candidate.planning["contributing"], answer=candidate.value)
    if set(results) != set(EXAMPLES):
        raise RuntimeError("Missing synthetic cases")
    return results


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
