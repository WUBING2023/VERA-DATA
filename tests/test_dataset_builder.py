from dataclasses import replace
import sqlite3
from contextlib import closing
from uuid import uuid4

from fastapi.testclient import TestClient

from nexus.api import Actor, create_app
from nexus.autonomy_contracts import FieldRef
from nexus.dataset_builder import DatasetBuilderConfig
from nexus.intelligence import Catalog
from nexus.store import Store
from test_proof_based_autonomy import (APPROVER, OWNER, PURPOSE, REVIEWER, ModelFromFixture,
                                       approval, create_lanes, deployment, request, start, verify_release)


class SemanticPlanner(ModelFromFixture):
    def __init__(self, lanes):
        super().__init__(lanes)
        self.builder_contexts = []
        self.unknown_base = False

    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        assert schema_key == "dataset_builder_schema"
        self.builder_contexts.append(context)
        base = context["catalog"][0]
        assert set(base) == {"version", "dataset", "grain", "primary_key", "sources", "fields", "groups"}
        assert "CONFIDENTIAL_CANARY" not in str(context)
        return contract(candidates=[{"base_version": str(uuid4()) if self.unknown_base else base["version"],
                                     "fields": ["record_id", "result"], "reason": "Choose the eligible certified lane."}]), {
                                         "mode": "local_unit_fixture"}


def environment(path):
    lanes = create_lanes(path)
    planner = SemanticPlanner(lanes)
    settings = deployment(path, lanes, planner)
    settings.actors["other-bearer"] = Actor("other", "requester", (PURPOSE,))
    return replace(settings, dataset_builder=DatasetBuilderConfig(strict_purposes=("other_purpose",))), planner, lanes


def launch(client, **extra):
    return client.post("/v1/dataset-builder", headers=OWNER, json={
        "requirement": "Produce a dataset from the certified package inspections with the facility name.",
        "purpose_ref": PURPOSE, **extra}).raise_for_status().json()


def attest(client, run, action="choose", **extra):
    return client.post(f"/v1/dataset-builder/{run['id']}/review", headers=REVIEWER, json={
        "action": action, "revision": run["revision"], "decision_digest": run["builder"]["decision_digest"],
        "reason": "Use the authorized facility definition.", **extra})


def test_rebuilds_and_publishes_authorized_dataset_with_revision_and_replay(tmp_path):
    settings, planner, lanes = environment(tmp_path)
    with TestClient(create_app(settings)) as client:
        base = start(client, "standalone")
        approval(client, base).raise_for_status()
        run = launch(client)
        assert run["state"] == "awaiting_release"
        version = run["version"]
        uri = f"/v1/datasets/{version['dataset']}/versions/{version['id']}/artifacts/data?purpose_ref={PURPOSE}"
        assert client.get(uri, headers=OWNER).status_code == 403
        assert approval(client, run, content_digest="0" * 64).status_code == 409
        approval(client, run).raise_for_status()
        expected = lanes["standalone"][0].expected(tmp_path / "standalone.sqlite")
        assert client.get(uri, headers=OWNER).json() == expected
        assert client.get(uri, headers={"Authorization": "Bearer other-bearer"}).status_code == 403
        assert client.post(f"/v1/runs/{run['id']}/replay", headers=OWNER).json()["matches"]
        revised = launch(client, revises=run["id"])
        assert revised["version"]["dataset"] == version["dataset"] and revised["version"]["id"] != version["id"]
        assert planner.builder_contexts[-1]["prior_selection"]["base_version"] == base["id"]


def test_source_update_recheck_and_regenerate_an_authorized_dataset(tmp_path):
    settings, planner, lanes = environment(tmp_path)
    lane, _, _ = lanes["standalone"]
    source = tmp_path / "standalone.sqlite"
    with TestClient(create_app(settings)) as client:
        base = start(client, "standalone")
        approval(client, base).raise_for_status()
        previous = launch(client)
        expected_original = lane.expected(source)
        assert verify_release(client, previous, expected_original)["exact"]

        review = f"/v1/platform/semantic-recheck/{base['id']}?purpose_ref={PURPOSE}"
        assert client.post(review, headers=OWNER).status_code == 403
        assert client.post(review, headers=REVIEWER).raise_for_status().json()["status"] == "unchanged"
        with closing(sqlite3.connect(source)) as db, db:
            db.execute(f"UPDATE {lane.directory} SET display_value = ? WHERE registry_id = ?", ("North Workshop", "G4"))
            db.execute(f"INSERT INTO {lane.events} VALUES (?,?,?)", ("S04", "L6", "CONFIDENTIAL_CANARY"))
        changed = client.post(review, headers=REVIEWER).raise_for_status().json()
        assert changed["status"] == "technically_verified" and changed["model_calls"] == 0
        assert changed["previous_snapshots"] != changed["snapshots"]
        assert any(item["current"]["records"] == 4 for item in changed["profile_changes"])
        assert changed["relationships"][0]["current"]["matches"] == 4
        snapshot = client.get(f"/v1/platform?purpose_ref={PURPOSE}", headers=OWNER).raise_for_status().json()
        assert snapshot["models"][0]["recheck"] == {"status": "technically_verified"}
        options_route = f"/v1/dataset-builder/{previous['id']}/refresh-options"
        fresh = start(client, "standalone")
        assert client.get(options_route, headers=OWNER).json() == []
        approval(client, fresh).raise_for_status()
        assert [item["id"] for item in client.get(options_route, headers=OWNER).json()] == [fresh["id"]]
        calls = len(planner.builder_contexts)
        current = launch(client, revises=previous["id"], refresh_base=fresh["id"])
        assert current["builder"]["model_receipt"]["model_calls"] == 0 and len(planner.builder_contexts) == calls
        assert current["version"]["dataset"] == previous["version"]["dataset"]
        delta = current["builder"]["impact"]["revision"]
        assert (delta["added_rows"], delta["removed_rows"], delta["changed_rows"]) == (1, 0, 2)
        assert len(delta["changed_snapshots"]) == 2
        delivery = verify_release(client, current, lane.expected(source))
        assert delivery["exact"] and delivery["prior_read"] == 403 and delivery["replay"]["matches"]
        assert client.post(f"/v1/runs/{previous['id']}/replay", headers=OWNER).json()["matches"]
        with closing(sqlite3.connect(source)) as db, db:
            db.execute(f"DELETE FROM {lane.directory} WHERE registry_id = ?", ("G4",))
        interrupted = client.post(review, headers=REVIEWER).raise_for_status().json()
        assert interrupted["status"] == "review_needed" and interrupted["relationships"][0]["current"]["matches"] == 2
        with closing(sqlite3.connect(source)) as db, db:
            db.execute(f"ALTER TABLE {lane.directory} RENAME COLUMN display_value TO title")
        incompatible = client.post(review, headers=REVIEWER).raise_for_status().json()
        assert incompatible["status"] == "schema_changed"
        assert "dataset:" + current["id"] in incompatible["impacted_datasets"]
        assert client.post(f"/v1/runs/{current['id']}/replay", headers=OWNER).json()["matches"]


def test_strict_and_expert_checkpoints_gate_release_and_validate_direct_edits(tmp_path):
    settings, planner, _ = environment(tmp_path)
    with TestClient(create_app(settings)) as client:
        approval(client, start(client, "standalone")).raise_for_status()
        strict = launch(client, mode="strict")
        assert strict["builder"]["decision"] == "strict_checkpoint"
        attempt = client.post(f"/v1/runs/{strict['id']}/decisions", headers=APPROVER, json={
            "kind": "release", "decision": "approve", "version": strict["id"], "content_digest": "0" * 64,
            "purpose_ref": PURPOSE, "note": "Try premature approval."})
        assert attempt.status_code == 409
        assert attest(client, strict, choice=0, revision=99).status_code == 409
        chosen = strict["builder"]["options"][0]["selection"]
        edited = attest(client, strict, action="edit", selection={**chosen, "fields": ["record_id"]}).raise_for_status().json()
        assert edited["state"] == "awaiting_release" and edited["builder"]["reviews"][0]["action"] == "edit"
        approval(client, edited).raise_for_status()
        expert = launch(client, mode="expert")
        assert expert["builder"]["decision"] == "expert_checkpoint"
        assert attest(client, expert, choice=0).json()["state"] == "awaiting_release"
        calls = len(planner.builder_contexts)
        controlled = launch(client, mode="autonomous", purpose_ref="other_purpose")
        assert controlled["request"]["mode"] == "strict" and "version" not in controlled
        assert len(planner.builder_contexts) == calls


def test_unknown_or_restricted_basis_and_stale_asset_fail_closed(tmp_path):
    settings, planner, lanes = environment(tmp_path)
    with TestClient(create_app(settings)) as client:
        base = start(client, "standalone")
        approval(client, base).raise_for_status()
        planner.unknown_base = True
        bad = launch(client)
        assert bad["state"] == "needs_dataset_review" and not bad["builder"]["options"][0]["valid"]
        planner.unknown_base = False
        draft = launch(client)
        root = lanes["standalone"][1]
        protected = settings.autonomy.model_copy(update={"restricted_fields": (FieldRef(source=root, field="entry_id"),)})
        with TestClient(create_app(replace(settings, autonomy=protected))) as closed:
            before = len(planner.builder_contexts)
            assert "version" not in launch(closed)
            assert len(planner.builder_contexts) == before
            assert approval(closed, draft).status_code == 409
        state = Store(settings.state).get(base["id"])
        catalog = Catalog(settings.state, settings.autonomy.organization)
        catalog.invalidate(state["optimization"]["release_asset"]["key"], "source_drift")
        assert approval(client, draft).status_code == 409


def test_platform_scope_binding_and_strict_governance_are_enforced_by_the_server(tmp_path):
    settings, planner, _ = environment(tmp_path)
    original = planner.define_semantics

    def declared_variables(context, phase):
        definition, receipt = original(context, phase)
        return definition.model_copy(update={"variables": tuple(item for item in definition.variables if item.semantic)}), receipt

    planner.define_semantics = declared_variables
    settings.actors.update({"same-owner-reviewer": Actor("requester", "reviewer"),
                            "same-steward-approver": Actor("reviewer", "approver")})
    with TestClient(create_app(settings)) as client:
        base = start(client, "standalone")
        approval(client, base).raise_for_status()
        assert launch(client, semantic_scope=base["id"])["state"] == "awaiting_release"
        calls = len(planner.builder_contexts)
        assert "version" not in launch(client, semantic_scope=str(uuid4()))
        assert len(planner.builder_contexts) == calls
        protected = request("standalone", purpose="other_purpose")
        legacy = {key: protected[key] for key in ("purpose_ref", "requirement")}
        assert client.post("/v1/runs", headers=OWNER, json=legacy).status_code == 403
        assert client.post("/v1/autonomy/runs", headers=OWNER, json=legacy).status_code == 403
        strict = client.post("/v1/optimization/workflows", headers=OWNER, json={
            **protected, "governance_mode": "autonomous"}).raise_for_status().json()
        assert strict["request"]["governance_mode"] == "strict"
        assert strict["state"] == "needs_definition_review"
        assert any(issue["id"] == "definition:checkpoint" for issue in strict["pending"])
        path = f"/v1/optimization/workflows/{strict['id']}/interventions"
        body = {"action": "confirm", "stage": "variables", "revision": strict["revision"],
                "definition_digest": strict["optimization"]["definition_digest"], "reason": "Definitions checked against source.",
                "confirmed": ["definition:checkpoint"]}
        assert client.post(path, headers={"Authorization": "Bearer same-owner-reviewer"}, json=body).status_code == 403
        revised = client.post(path, headers=REVIEWER, json=body).raise_for_status().json()
        assert revised["state"] == "awaiting_release"
        params = {"kind": "release", "decision": "approve", "version": revised["id"], "purpose_ref": "other_purpose",
                  "content_digest": revised["version"]["content_digest"], "note": "Independent release."}
        route = f"/v1/runs/{revised['id']}/decisions"
        assert client.post(route, headers={"Authorization": "Bearer same-steward-approver"}, json=params).status_code == 403
        assert client.post(route, headers=APPROVER, json=params).raise_for_status().json()["state"] == "released"
