from copy import deepcopy
from dataclasses import replace
import json

import pytest

from nexus.governance_dag import DagCheck, DagOperation, DagScope
from nexus.governance_planner import AuthorizedInput, GovernanceOperator, GovernancePlanner, OperatorPreset, PresetRepair
from nexus.store import IntegrityError, digest


def make_workflow(tmp_path, *, ready=None, effects=frozenset({"transform", "stage_private"}), failing_replacement=False):
    calls = []
    ready = {"frozen": True} if ready is None else ready
    presets = {"default": OperatorPreset("Current policy", {"shift": 0}),
               "legacy": OperatorPreset("Old policy", {"shift": 1}),
               "still_wrong": OperatorPreset("Intermediate policy", {"shift": 2})}

    def preconditions(inputs, config):
        return DagCheck(ready["frozen"], {"source_version_checked": ready["frozen"]})

    def project(inputs, config):
        calls.append("project")
        return inputs["value"] + config["shift"]

    def verify_project(inputs, config, output):
        if output == inputs["value"]:
            return DagCheck(True, {"exact": True})
        return DagCheck(False, {"verification_code": "different_amount"})

    def stage(inputs, config):
        calls.append("stage")
        return {"total": sum(inputs.values()), "external_release": False}

    def verify_stage(inputs, config, output):
        return DagCheck(output["total"] == inputs["price"] + inputs["fee"] and output["external_release"] is False)

    catalog = {
        "project": GovernanceOperator("Verify the governed amount", "transform", {"value": "cents"}, "cents",
                                      DagOperation("v1", project, verify_project), preconditions, presets,
                                      (PresetRepair("legacy", "different_amount", "still_wrong" if failing_replacement else "default"),
                                       PresetRepair("still_wrong", "different_amount", "default"))),
        "stage": GovernanceOperator("Stage the result", "stage_private", {"price": "cents", "fee": "cents"}, "candidate",
                                    DagOperation("v1", stage, verify_stage), preconditions, {"default": OperatorPreset("Private")}),
    }
    scope = DagScope(organization="test", purpose="validate amounts", principal="test-runner",
                     policy_fingerprint=digest({"allowed_effects": sorted(effects)}))
    planner = GovernancePlanner(catalog, {"payments": AuthorizedInput("cents", "Frozen payment", 397391),
                                         "service": AuthorizedInput("cents", "Frozen fee", 17)},
                                scope=scope, allowed_effects=effects, output_kind="candidate", cache_dir=tmp_path)
    proposal = {"output": "asset", "steps": [
        {"id": "price", "operator": "project", "preset": "legacy", "inputs": {"value": "payments"}},
        {"id": "fee", "operator": "project", "inputs": {"value": "service"}},
        {"id": "asset", "operator": "stage", "inputs": {"price": "price", "fee": "fee"}},
    ]}
    return planner, proposal, calls


def test_independent_check_repairs_only_the_failed_branch_and_descendants(tmp_path):
    planner, proposal, calls = make_workflow(tmp_path)
    assert "397391" not in json.dumps(planner.request("Verify and stage the payment including its fee."))
    result = planner.execute(json.dumps(proposal))
    assert result.first.nodes["price"].reason == "verification_failed"
    assert result.first.nodes["asset"].state == "blocked"
    assert result.repair == {"step": "price", "verification_code": "different_amount", "before": "legacy", "after": "default"}
    assert result.final.nodes["fee"].state == "reused"
    assert result.final.nodes["price"].cache == result.final.nodes["asset"].cache == "invalidated"
    assert result.require_output() == {"total": 397408, "external_release": False}
    assert result.trace()["effect_scopes"]["asset"] == "stage_private"
    assert calls.count("project") == 3 and calls.count("stage") == 1


def test_repair_is_bounded_even_when_another_rewrite_is_registered(tmp_path):
    planner, proposal, calls = make_workflow(tmp_path, failing_replacement=True)
    result = planner.execute(proposal)
    assert result.repair["after"] == "still_wrong"
    assert result.final.nodes["price"].reason == "verification_failed"
    assert result.final.nodes["asset"].state == "blocked"
    assert "stage" not in calls
    with pytest.raises(IntegrityError):
        result.require_output()


@pytest.mark.parametrize(("field", "data", "message"), [
    ("operator", "arbitrary_sql", "Unauthorized governance operator"),
    ("preset", "supply_model_arguments", "Unknown preset"),
    ("effect_scope", "stage_private", "Extra inputs are not permitted"),
    ("config", {"sql": "select 1"}, "Extra inputs are not permitted"),
    ("inputs", {"value": "other_tenant_snapshot"}, "Incompatible or unauthorized source"),
    ("inputs", {"value": "price"}, "cycle"),
])
def test_invalid_model_plan_has_no_operator_side_effect(tmp_path, field, data, message):
    planner, proposal, calls = make_workflow(tmp_path)
    proposal["steps"][0][field] = data
    with pytest.raises(ValueError, match=message):
        planner.execute(proposal)
    assert not calls


def test_only_authorized_effects_and_connected_steps_are_accepted(tmp_path):
    restricted, proposal, calls = make_workflow(tmp_path, effects=frozenset({"transform"}))
    assert "stage" not in restricted.request("Take the payment to a candidate.")["operators"]
    with pytest.raises(ValueError, match="Unauthorized governance operator"):
        restricted.execute(proposal)
    assert not calls

    planner, proposal, calls = make_workflow(tmp_path)
    detached = deepcopy(proposal["steps"][0])
    detached["id"] = "unnecessary"
    proposal["steps"].append(detached)
    with pytest.raises(ValueError, match="must contribute"):
        planner.execute(proposal)
    assert not calls


def test_preconditions_are_checked_again_before_checkpoint_reuse(tmp_path):
    ready = {"frozen": True}
    planner, proposal, calls = make_workflow(tmp_path, ready=ready)
    proposal["steps"][0]["preset"] = "default"
    assert planner.execute(proposal).final.status == "verified"
    previous_calls = calls[:]
    ready["frozen"] = False
    result = planner.execute(proposal)
    assert result.final.status == "failed"
    assert result.final.nodes["price"].evidence == {"error": "GovernancePreconditionFailed"}
    assert result.final.nodes["asset"].state == "blocked"
    assert result.repair is None and calls == previous_calls


def make_terminal_planner(tmp_path, defect=None):
    calls = []

    def precheck(inputs, config):
        return DagCheck(type(inputs["value"]) is int)

    def normalize(inputs, config):
        calls.append("normalize")
        return inputs["value"] * 100

    def verify_normalization(inputs, config, output):
        return DagCheck(divmod(output, 100) == (inputs["value"], 0))

    def stage(inputs, config):
        calls.append("stage")
        return {"cents": inputs["value"], "external_release": False}

    def verify_stage(inputs, config, output):
        return DagCheck(output["cents"] == inputs["value"] and output["external_release"] is False)

    default = {"default": OperatorPreset("Approved configuration")}
    catalog = {
        "normalize": GovernanceOperator("Convert dollars", "transform", {"value": "dollars"}, "cents",
                                        DagOperation("v1", normalize, verify_normalization), precheck, default),
        "stage": GovernanceOperator("Store private candidate", "stage_private", {"value": "cents"}, "candidate",
                                    DagOperation("v1", stage, verify_stage), precheck, default),
    }
    assets = {"step_1": AuthorizedInput("dollars", "Authorized ledger", 12)}
    effects = frozenset({"transform", "stage_private"})
    if defect == "sources":
        assets["another_ledger"] = AuthorizedInput("dollars", "Other authorized ledger", 5)
    if defect == "operators":
        catalog["another_normalizer"] = catalog["normalize"]
    if defect == "cycle":
        catalog["normalize"] = replace(catalog["normalize"], input_kinds={"value": "cents"})
    if defect == "presets":
        catalog["normalize"] = replace(catalog["normalize"], presets=default | {"other": OperatorPreset("Other rule")})
    if defect == "role":
        effects = frozenset({"transform"})
    if defect == "missing":
        effects = frozenset({"stage_private"})
    scope = DagScope(organization="terminal-test", purpose="validate that the approved asset is unambiguous",
                     principal="test-runner", policy_fingerprint=digest(sorted(effects)))
    return GovernancePlanner(catalog, assets, scope=scope, allowed_effects=effects,
                             output_kind="candidate", cache_dir=tmp_path), calls


def test_terminal_choice_builds_and_executes_the_unique_typed_ancestry(tmp_path):
    planner, calls = make_terminal_planner(tmp_path)
    proposal = planner.plan_from_output("stage")
    assert proposal.steps[0].inputs == {"value": "step_1"}
    assert proposal.steps[1].inputs == {"value": proposal.steps[0].id}
    assert proposal.output == proposal.steps[1].id
    assert not calls
    assert planner.execute(proposal).require_output() == {"cents": 1200, "external_release": False}
    assert calls == ["normalize", "stage"]
    with pytest.raises(ValueError, match="Unauthorized terminal operator"):
        planner.plan_from_output("normalize")


@pytest.mark.parametrize(("defect", "message"), [
    ("sources", "No unique authorized producer"),
    ("operators", "No unique authorized producer"),
    ("missing", "No unique authorized producer"),
    ("cycle", "contain a cycle"),
    ("presets", "does not have a unique preset"),
    ("role", "Unauthorized terminal operator"),
])
def test_terminal_compilation_stops_before_effects_when_dependencies_are_uncertain(tmp_path, defect, message):
    planner, calls = make_terminal_planner(tmp_path, defect=defect)
    with pytest.raises(ValueError, match=message):
        planner.plan_from_output("stage")
    assert not calls
