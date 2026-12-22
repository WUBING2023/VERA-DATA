import json
from types import SimpleNamespace

import pytest

from nexus.autonomy_contracts import AutonomyPlan, AutonomyRequest
from nexus.definition_wire import AddressedDefinition
from nexus.plan_bindings import bind_output_primary_key


def var_payload():
    return {"name": "event_id", "semantic": None, "kind": "text", "meaning": "Observed source identifier",
            "alternatives": ["Its business meaning is unresolved"]}


def test_addressed_definition_preserves_the_unresolved_claim_and_source_address():
    result = AddressedDefinition.model_validate_json(json.dumps({"variables": {"events.event_id": var_payload()}}))
    node, = result.variables
    assert node.field.model_dump() == {"source": "events", "field": "event_id"}
    assert node.semantic is None and node.alternatives == ("Its business meaning is unresolved",)
    schema = AddressedDefinition.model_json_schema()
    assert schema["properties"]["variables"]["type"] == "object"
    assert "field" not in schema["$defs"]["Variable"]["properties"]


def test_addressed_definition_rejects_duplicate_json_keys_and_overrides():
    definition = json.dumps(var_payload())
    with pytest.raises(ValueError, match="duplicate_json_member"):
        AddressedDefinition.model_validate_json('{"variables":{"events.event_id":'+definition+',"events.event_id":'+definition+'}}')
    with pytest.raises(ValueError, match="invalid_column_address"):
        AddressedDefinition.model_validate_json(json.dumps({"variables": {"events.event_id": {**var_payload(), "field": {}}}}))


def test_binding_requires_an_unambiguous_copy_of_the_root_primary_key():
    session = SimpleNamespace(request=AutonomyRequest(requirement="Supply the record identifier."),
                              schemas={"events": {"primary_key": ["event_id"]}})
    target = {"name": "record_id", "kind": "text", "description": "Output identifier"}
    copy = {"target": "record_id", "op": "copy", "inputs": [{"source": "events", "field": "event_id"}]}
    base = {"root": "events", "primary_key": "event_id", "proposed_targets": [target]}
    plan = AutonomyPlan.model_validate({**base, "mappings": [copy]})
    bound = bind_output_primary_key(session, plan)
    assert plan.primary_key == "event_id" and bound.primary_key == "record_id" and bound.mappings == plan.mappings
    wrong = AutonomyPlan.model_validate({**base, "mappings": [{**copy, "inputs": [{"source": "events", "field": "appointment_id"}]}]})
    assert bind_output_primary_key(session, wrong) is wrong
    duplicate = AutonomyPlan.model_validate({**base, "mappings": [copy, copy]})
    assert bind_output_primary_key(session, duplicate) is duplicate
    session.schemas["events"]["primary_key"] = ["event_id", "region"]
    assert bind_output_primary_key(session, plan) is plan
