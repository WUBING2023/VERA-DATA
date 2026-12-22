from dataclasses import replace

from fastapi.testclient import TestClient

from nexus.api import create_app
from nexus.governance_dependencies import TrackedDefinition, TrackedPlan
from test_proof_based_autonomy import ModelFromFixture, REVIEWER, ROOT, create_lanes, deployment, start, verify_release


class TrackedFixture(ModelFromFixture):
    def __init__(self, lanes, subject="unused"):
        super().__init__(lanes)
        self.subject = subject

    def define_semantics(self, context, phase):
        definition, receipt = super().define_semantics(context, phase)
        _, root, _ = self.find_lane(context)
        item = {"question": "Confirm the business meaning of this field.", "kind": "field_meaning",
                "fields": [{"source": root, "field": "local_memo" if self.subject == "unused" else "plant_reference"}]}
        return TrackedDefinition.model_validate({**definition.model_dump(), "questions": [item],
                                                 "notes": ["The export contains a local comment."]}), receipt

    def autonomy(self, context, phase):
        plan, receipt = super().autonomy(context, phase)
        lane, root, lookup = self.find_lane(context)
        fields = [{"source": root, "field": lane.key}, {"source": lookup, "field": "registry_id"}]
        valid = {"question": "Does the declared FK match the complete current batch?", "kind": "foreign_key_complete", "fields": fields}
        invalid = {"question": "Does each observation refer to a different facility?", "kind": "unique", "fields": fields[:1]}
        return TrackedPlan.model_validate({**plan.model_dump(by_alias=True),
                                          "questions": [invalid if self.subject == "invalid" else valid]}), receipt


def settings(tmp_path, model, lanes):
    original = deployment(tmp_path, lanes, model)
    return replace(original, autonomy=original.autonomy.model_copy(update={"dependency_governance": True}))


def test_snapshot_facts_and_unused_meaning_are_separate_from_authorization(tmp_path):
    lanes = create_lanes(tmp_path)
    with TestClient(create_app(settings(tmp_path, TrackedFixture(lanes), lanes))) as client:
        run = start(client, "standalone")
        assert run["state"] == "awaiting_release"
        report = run["optimization"]["dependency_report"]
        assert report["completeness"]["required_definitions_present"]
        assert [row["status"] for row in report["questions"]] == ["deferred_outside_output", "verified_on_snapshot"]
        assert not report["questions"][0]["dependencies"]["dataset"]
        assert report["questions"][1]["dependencies"]["relationship"]
        assert report["questions"][1]["dependencies"]["output_fields"] == ["record_id", "result"]
        delivery = verify_release(client, run, lanes["standalone"][0].expected(tmp_path / "standalone.sqlite"))
        assert delivery["exact"] and delivery["prior_read"] == 403 and delivery["approval"] == 200
        assert delivery["replay"]["matches"] and delivery["replay"]["model_calls"] == 0


def test_real_business_dependency_requires_reviewer_and_false_claim_cannot_be_confirmed(tmp_path):
    lanes = create_lanes(tmp_path)
    model = TrackedFixture(lanes, "business")
    with TestClient(create_app(settings(tmp_path, model, lanes))) as client:
        run = start(client, "standalone")
        question = run["optimization"]["dependency_report"]["questions"][0]
        assert question["status"] == "business_review" and question["dependencies"]["dataset"]
        assert "version" not in run
        body = {"action": "confirm", "stage": "semantics", "revision": run["revision"],
                "definition_digest": run["optimization"]["definition_digest"], "confirmed": [question["id"]],
                "reason": "The field means the physical facility used for this report."}
        followup = client.post(f"{ROOT}/{run['id']}/interventions", headers=REVIEWER, json=body).raise_for_status().json()
        assert followup["state"] == "awaiting_release"
        assert followup["optimization"]["dependency_report"]["questions"][0]["status"] == "confirmed_by_expert"

        model.subject = "invalid"
        fail = start(client, "standalone")
        question = fail["optimization"]["dependency_report"]["questions"][1]
        attempt = {**body, "stage": "dataset", "revision": fail["revision"], "confirmed": [question["id"]],
                   "definition_digest": fail["optimization"]["definition_digest"]}
        assert "version" not in fail and question["status"] == "physical_fact_unproven"
        assert client.post(f"{ROOT}/{fail['id']}/interventions", headers=REVIEWER, json=attempt).status_code == 422


def test_registered_foreign_key_role_canonicalizes_only_the_declared_target_alias(tmp_path):
    lanes = create_lanes(tmp_path)

    class RegistryAlias(TrackedFixture):
        semantic = "registry_key"

        def define_semantics(self, context, phase):
            definition, receipt = super().define_semantics(context, phase)
            return definition.model_copy(update={"variables": tuple(
                item.model_copy(update={"semantic": self.semantic}) if item.field.field == "plant_reference" else item
                for item in definition.variables)}), receipt

    model = RegistryAlias(lanes)
    with TestClient(create_app(settings(tmp_path, model, lanes))) as client:
        valid = start(client, "standalone")
        assert valid["state"] == "awaiting_release"
        binding, = valid["optimization"]["declared_label_bindings"]
        assert binding["declared_semantic"] == "packaging_location" and binding["current_foreign_key"]["matched"] == 3
        model.semantic = "billing_office"
        conflict = start(client, "standalone")
        assert conflict["state"] == "needs_definition_review"
        assert conflict["optimization"]["declared_label_bindings"] == []
