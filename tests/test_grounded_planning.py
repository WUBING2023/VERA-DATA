from dataclasses import replace

from fastapi.testclient import TestClient

from nexus.api import create_app
from nexus.autonomy_contracts import Association, AutonomyPlan
from nexus.autonomy_planning import UnderstandingSession
from nexus.decision_evidence import scope_observations
from nexus.optimization_api import restore_session
from nexus.store import Store
from test_proof_based_autonomy import ModelFromFixture, create_lanes, deployment, start, verify_release


class EmptyDefinitionModel(ModelFromFixture):
    def define_semantics(self, context, phase):
        proposed, receipt = super().define_semantics(context, phase)
        return proposed.model_copy(update={"variables": ()}), receipt


def settings(tmp_path, lanes, model, **changes):
    base = deployment(tmp_path, lanes, model)
    config = base.autonomy.model_copy(update={"dependency_governance": True, "grounded_planning": True, **changes})
    return replace(base, autonomy=config)


def test_empty_definition_checks_all_plan_dependencies_before_certification(tmp_path):
    lanes = create_lanes(tmp_path)
    model = EmptyDefinitionModel(lanes)
    with TestClient(create_app(settings(tmp_path, lanes, model))) as client:
        run = start(client, "standalone")
        assert run["state"] == "awaiting_release"
        assert run["optimization"]["definition_proposal"]["proposal"]["variables"] == []
        completion = run["optimization"]["definition_completion"]
        assert len(completion["required_fields"]) == len(completion["added_variables"]) == 4
        assert all(item["basis"] == "declared_source_semantic" for item in completion["added_variables"])
        data = verify_release(client, run, lanes["standalone"][0].expected(tmp_path / "standalone.sqlite"))
        assert data["exact"] and data["prior_read"] == 403 and data["incorrect_fingerprint"] == 409


def test_missing_business_meaning_and_protected_dependency_still_block(tmp_path):
    lanes = create_lanes(tmp_path)
    model = EmptyDefinitionModel(lanes)
    _, root, right = lanes["standalone"]
    base = settings(tmp_path, lanes, model)
    config = base.autonomy.model_dump()
    config["notes"][root]["plant_reference"].pop("semantic")
    config["restricted_fields"] = [{"source": right, "field": "display_value"}]
    modified = replace(base, autonomy=type(base.autonomy).model_validate(config))
    with TestClient(create_app(modified)) as client:
        run = start(client, "standalone")
    assert run["state"] == "needs_definition_review" and "version" not in run
    completion = run["optimization"]["definition_completion"]
    added = next(item for item in completion["added_variables"] if item["field"]["field"] == "plant_reference")
    assert added["basis"] == "requires_business_definition"
    assert completion["unresolved_references"] == [{"source": right, "field": "display_value"}]
    assert not run["optimization"]["dependency_report"]["completeness"]["required_definitions_present"]


def test_scope_observation_counts_pairs_but_cannot_witness_its_own_key(tmp_path):
    lanes = create_lanes(tmp_path)
    model = ModelFromFixture(lanes)
    deployment_settings = settings(tmp_path, lanes, model)
    with TestClient(create_app(deployment_settings)) as client:
        run = start(client, "standalone")
    store = Store(deployment_settings.state)
    base = restore_session(store.get(run["id"]), store)
    _, root, lookup = lanes["standalone"]
    for source, column in ((root, "plant_reference"), (lookup, "registry_id")):
        base.schemas[source]["fields"][column].update(semantic="test_role", namespace="test_scope")
    session = UnderstandingSession(base.snapshots, base.schemas, base.request, base.standards)
    selected = AutonomyPlan.model_validate(run["active_plan"]).associations[0]
    assert scope_observations(session, selected, (0, 1, 0), ())[0]["status"] == "uses_candidate_field"
    competitor = Association.model_validate({"left": {"source": root, "field": "entry_id"},
                                            "right": {"source": lookup, "field": "display_value"}})
    read = scope_observations(session, competitor, (0, 0, 1), ())[0]
    assert read["checked_pairs"] == 3 and read["different_role_values"] == 2
    assert scope_observations(session, competitor, (0, 0, 1), {f"{root}.plant_reference"}) == []
