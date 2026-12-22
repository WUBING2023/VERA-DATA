from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest

from nexus.governance_dag import DagCheck, DagCondition, DagNode, DagOperation, DagScope, run_dag
from nexus.store import IntegrityError, digest, file_digest


SCOPE = DagScope(organization="north", purpose="review-invoices", principal="steward",
                 policy_fingerprint=digest({"read": ["invoice"], "write": []}))


def test_parallel_branches_and_conditional_join():
    workers = Barrier(2)

    def cleanse(inputs, config):
        workers.wait(timeout=5)
        return int(inputs["record"]["amount"].replace(",", ""))

    def check_cleanse(inputs, config, output):
        return DagCheck(output == inputs["record"]["known_cents"], {"type": "integer"})

    def reconcile(inputs, config):
        return sum(inputs.values())

    operations = {
        "cleanse": DagOperation("1", cleanse, check_cleanse),
        "reconcile": DagOperation("1", reconcile, lambda i, c, o: DagCheck(o == 3250)),
    }
    left = DagNode(id="left", operation="cleanse", inputs={"record": "receipts"})
    right = DagNode(id="right", operation="cleanse", inputs={"record": "adjustments"},
                    when=DagCondition(input="record", path=("valid",), equals=True))
    alternate = DagNode(id="alternate", operation="cleanse", inputs={"record": "adjustments"},
                        when=DagCondition(input="record", path=("valid",), equals=False))
    join = DagNode(id="reconcile", operation="reconcile",
                   inputs={"receipt": "left", "credit": "right", "alternate": "alternate"},
                   optional_inputs=("credit", "alternate"))
    result = run_dag([join, alternate, right, left], operations, {
        "receipts": {"amount": "2,000", "known_cents": 2000},
        "adjustments": {"amount": "1,250", "known_cents": 1250, "valid": True},
    }, scope=SCOPE, max_workers=2)
    assert result.require_output("reconcile") == 3250
    assert result.nodes["alternate"].state == "skipped"
    assert list(result.nodes) == ["alternate", "left", "reconcile", "right"]
    assert result.trace()["bindings"]["reconcile"]["inputs"]["receipt"] == "left"
    assert "2,000" not in json.dumps(result.trace())


def test_failed_verification_restarts_only_failed_and_downstream(tmp_path):
    faults = ["omit-cents"]
    calls = []

    def execute(inputs, config):
        calls.append(config["phase"])
        if config["phase"] == "merge" and faults:
            faults.pop()
            return -1
        return sum(inputs.values())

    def verify(inputs, config, output):
        expected = sum(inputs.values())
        return DagCheck(output == expected, {"expected_cents": expected})

    nodes = [
        DagNode(id="receipts", operation="checked", inputs={"raw": "income"}, config={"phase": "receipts"}),
        DagNode(id="credits", operation="checked", inputs={"raw": "returns"}, config={"phase": "credits"}),
        DagNode(id="merge", operation="checked", inputs={"a": "receipts", "b": "credits"}, config={"phase": "merge"}),
        DagNode(id="asset", operation="checked", inputs={"amount": "merge"}, config={"phase": "asset"}),
    ]
    operations = {"checked": DagOperation("1", execute, verify)}
    inputs = {"income": 3200, "returns": -750}
    first = run_dag(nodes, operations, inputs, scope=SCOPE, cache_dir=tmp_path)
    assert first.status == "failed"
    assert first.nodes["merge"].reason == "verification_failed"
    assert first.nodes["asset"].state == "blocked"
    assert first.outputs == {"credits": -750, "receipts": 3200}
    with pytest.raises(TypeError):
        first.nodes["merge"] = first.nodes["credits"]
    with pytest.raises(IntegrityError):
        first.require_output("receipts")
    assert len(list(tmp_path.glob("*/*.json"))) == 2

    calls.clear()
    resumed = run_dag(nodes, operations, inputs, scope=SCOPE, cache_dir=tmp_path)
    assert resumed.nodes["receipts"].state == resumed.nodes["credits"].state == "reused"
    assert resumed.require_output("asset") == 2450
    assert calls == ["merge", "asset"]

    changed = run_dag(nodes, operations, {"income": 4200, "returns": -750}, scope=SCOPE, cache_dir=tmp_path)
    assert changed.nodes["credits"].state == "reused"
    assert changed.nodes["receipts"].state == changed.nodes["merge"].state == changed.nodes["asset"].state == "executed"
    assert changed.require_output("asset") == 3450

    forced = run_dag(nodes, operations, inputs, scope=SCOPE, cache_dir=tmp_path, invalidate=("merge",))
    assert forced.nodes["credits"].state == forced.nodes["receipts"].state == "reused"
    assert forced.nodes["merge"].state == forced.nodes["asset"].state == "executed"


@pytest.mark.parametrize("field,value", [
    ("organization", "south"),
    ("purpose", "internal-settlement"),
    ("principal", "reviewer"),
    ("policy_fingerprint", digest({"read": ["invoice_total"], "write": []})),
])
def test_same_plan_cannot_share_outputs_across_access_scopes(tmp_path, field, value):
    nodes = [DagNode(id="invoice", operation="read", inputs={"frozen": "input"})]
    operations = {"read": DagOperation("1", lambda i, c: i["frozen"],
                                      lambda i, c, o: DagCheck(o == i["frozen"]))}
    first = run_dag(nodes, operations, {"input": 25}, scope=SCOPE, cache_dir=tmp_path)
    updated = DagScope.model_validate({**SCOPE.model_dump(), field: value})
    second = run_dag(nodes, operations, {"input": 25}, scope=updated, cache_dir=tmp_path)
    assert first.scope_fingerprint != second.scope_fingerprint
    assert second.nodes["invoice"].state == "executed"


def test_cache_rechecks_frozen_artifacts_and_operation_versions(tmp_path):
    path = tmp_path / "staged.txt"

    def execute(inputs, config):
        path.write_text(str(inputs["frozen"]), encoding="utf-8")
        return {"content_sha256": file_digest(path)}

    def verify(inputs, config, output):
        return DagCheck(output["content_sha256"] == file_digest(path)
                        and path.read_text(encoding="utf-8") == str(inputs["frozen"]))

    nodes = [DagNode(id="asset", operation="materialize", inputs={"frozen": "raw"})]
    checkpoints = tmp_path / "checkpoints"
    old = {"materialize": DagOperation("1", execute, verify)}
    first = run_dag(nodes, old, {"raw": 50}, scope=SCOPE, cache_dir=checkpoints)
    path.unlink()
    restored = run_dag(nodes, old, {"raw": 50}, scope=SCOPE, cache_dir=checkpoints)
    assert restored.nodes["asset"].cache == "rejected"
    assert restored.require_output("asset") == first.require_output("asset")
    assert restored.nodes["asset"].state == "executed"

    new = {"materialize": DagOperation("2", execute, verify)}
    after_change = run_dag(nodes, new, {"raw": 50}, scope=SCOPE, cache_dir=checkpoints)
    assert after_change.nodes["asset"].state == "executed"
    assert after_change.nodes["asset"].fingerprint != restored.nodes["asset"].fingerprint


def test_optional_inputs_do_not_suppress_failures_and_paths_are_validated():
    operations = {"count": DagOperation("1", lambda i, c: 1, lambda i, c, o: DagCheck(o == 1))}
    branch = DagNode(id="branch", operation="count", inputs={"data": "raw"},
                     when=DagCondition(input="data", path=("absent",), equals=True))
    join = DagNode(id="join_results", operation="count", inputs={"optional": "branch"}, optional_inputs=("optional",))
    failure = run_dag([branch, join], operations, {"raw": {"valid": True}}, scope=SCOPE)
    assert failure.nodes["branch"].reason == "invalid_condition"
    assert failure.nodes["join_results"].state == "blocked"
    assert failure.outputs == {}

    with pytest.raises(ValueError, match="acyclic"):
        run_dag([branch.model_copy(update={"inputs": {"data": "join_results"}}), join], operations, {}, scope=SCOPE)
    with pytest.raises(ValueError, match="Unknown governance input bindings"):
        run_dag([branch, join], operations, {}, scope=SCOPE)
    with pytest.raises(ValueError, match="Unregistered"):
        run_dag([branch, join], {}, {"raw": {}}, scope=SCOPE)


def test_checkpoint_writes_are_atomic_for_two_identical_runs(tmp_path):
    workers = Barrier(2)

    def execute(inputs, config):
        workers.wait(timeout=5)
        return inputs["raw"]

    operations = {"check": DagOperation("1", execute, lambda i, c, o: DagCheck(o == i["raw"]))}
    nodes = [DagNode(id="normalized", operation="check", inputs={"raw": "item"})]

    def run():
        return run_dag(nodes, operations, {"item": ["A", "B"]}, scope=SCOPE, cache_dir=tmp_path, max_workers=1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [result.result() for result in (pool.submit(run), pool.submit(run))]
    assert first.require_output("normalized") == second.require_output("normalized") == ["A", "B"]
    assert run().nodes["normalized"].state == "reused"
    assert len(list(tmp_path.glob("*/*"))) == 1
