import json
import sqlite3
from contextlib import closing
from dataclasses import replace

from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, create_app
from nexus.autonomy_contracts import AutonomyConfig, AutonomyPlan
from nexus.contracts import FieldRef, Source
from nexus.dataset_builder import DatasetBuilderConfig
from nexus.model import ModelError
from nexus.optimization_contracts import Definition


WORKFLOWS = "/v1/optimization/workflows"
OWNER = {"Authorization": "Bearer work-order-requester"}
REVIEWER = {"Authorization": "Bearer work-order-reviewer"}
APPROVER = {"Authorization": "Bearer work-order-approver"}


def ref(source, field):
    return {"source": source, "field": field}


def target(name):
    return {"name": name, "kind": "text", "description": name.replace("_", " ")}


class DepotModel:
    def __init__(self, forbidden=False):
        self.forbidden = forbidden
        self.contexts = []

    def define_semantics(self, context, phase):
        variables = [{"field": ref(source, field), "name": field, "kind": "text", "meaning": field}
                     for source, fields in (("loads", ("ticket", "assigned", "charged")),
                                            ("depots", ("code", "network", "facility"))) for field in fields]
        groups = [{"id": field, "label": label, "basis": label, "fields": [ref("depots", field)],
                   "selected": False, "output": target("reporting_scope")}
                  for field, label in (("network", "Depot network"), ("facility", "Physical depot"))]
        return Definition.model_validate({"variables": variables, "groups": groups}), {"mode": "fixture"}

    def autonomy(self, context, phase):
        self.contexts.append(context)
        bill = {"left": ref("loads", "charged"), "right": ref("depots", "code"), "role": "billed_depot"}
        selected = {"left": ref("loads", "assigned"), "right": ref("depots", "code"), "role": "assigned_depot"}
        source = ref("depots", "sealed_label" if self.forbidden else "network")
        return AutonomyPlan.model_validate({"root": "loads", "primary_key": "ticket",
                 "associations": [selected], "probes": [{"association": bill},
                   {"quality": {"kind": "not_null", "source": "depots", "fields": ["sealed_label"]}}],
                 "mappings": [{"target": "ticket", "op": "copy", "inputs": [ref("loads", "ticket")]},
                              {"target": "reporting_scope", "op": "copy", "inputs": [ref("depots", "network")]},
                              {"target": "depot_label", "op": "copy", "inputs": [source]}],
                 "quality": [{"kind": "not_null", "source": "loads", "fields": ["ticket"]}]}), {"mode": "fixture"}


def app(tmp_path, model, *, show_platform=False):
    cargo, fleet = tmp_path / "cargo.sqlite", tmp_path / "fleet.sqlite"
    with closing(sqlite3.connect(cargo)) as db, db:
        db.execute("CREATE TABLE work(ticket TEXT PRIMARY KEY, assigned TEXT, charged TEXT)")
        db.executemany("INSERT INTO work VALUES (?, ?, ?)", [("K-1", "X", "Z"), ("K-2", "Y", "X"), ("K-3", "Z", "Y")])
    with closing(sqlite3.connect(fleet)) as db, db:
        db.execute("CREATE TABLE places(code TEXT PRIMARY KEY, network TEXT, facility TEXT, sealed_label TEXT)")
        db.executemany("INSERT INTO places VALUES (?, ?, ?, ?)", [
            ("X", "G-A", "Road North", "RESTRICTED-CANARY-ALPHA"),
            ("Y", "G-A", "Road West", "RESTRICTED-CANARY-BETA"),
            ("Z", "G-B", "Road East", "RESTRICTED-CANARY-GAMMA")])
    actors = {"work-order-requester": Actor("dispatcher", "requester", ("operations",)),
              "work-order-reviewer": Actor("steward", "reviewer"), "work-order-approver": Actor("publisher", "approver")}
    sources = (Source(id="loads", connector="sqlite", table="work", location=str(cargo)),
               Source(id="depots", connector="sqlite", table="places", location=str(fleet)))
    config = AutonomyConfig(conditional_governance=True, restricted_fields=(FieldRef(source="depots", field="sealed_label"),))
    return create_app(Settings(tmp_path / "state.sqlite", sources, (), actors, ("loads", "depots"), "operations", model,
                               autonomy=config, dataset_builder=DatasetBuilderConfig() if show_platform else None))


def open_workflow(client):
    return client.post(WORKFLOWS, headers=OWNER, json={
        "requirement": "Attribute each freight load to a depot for oversight. Include the depot label.",
        "dataset": "depot_load", "primary_key": "ticket", "automation": "hybrid",
        "targets": [target("ticket"), target("reporting_scope"), target("depot_label")],
    }).raise_for_status().json()


def test_readonly_compares_groups_and_conflicting_fully_matched_keys(tmp_path):
    model = DepotModel()
    with TestClient(app(tmp_path, model)) as client:
        run = open_workflow(client)
        work = run["optimization"]
        choices = work["investigation"]
        assert run["state"] == "needs_definition_review" and "active_plan" not in run and "version" not in run
        assert work["knowledge"] == {} and work["knowledge_reused"] == []
        assert choices["mode"] == "read_only" and choices["requires_definition_review"]
        primary, grouping, competitor = choices["candidates"]
        assert all(item["technical"]["status"] == "checked" and item["business"]["status"] == "pending"
                   for item in choices["candidates"])
        assert primary["preview"]["group_cardinality"] == {"reporting_scope": 2}
        assert grouping["preview"]["group_cardinality"] == {"reporting_scope": 3}
        assert grouping["difference"]["affected_rows"] == 3
        assert grouping["difference"]["changed_cells_by_target"] == {"reporting_scope": 3}
        assert competitor["difference"]["different_entity_rows"] == 3
        assert primary["preview"]["accepted"] == competitor["preview"]["accepted"] == 3
        assert choices["group_questions"] == [{"output": "reporting_scope", "choices": [primary["id"], grouping["id"]]}]
        assert len(choices["probes"]) == 1
        assert not any(value in json.dumps(choices) for value in ("K-1", "Road West", "RESTRICTED-CANARY"))
        approval = {"kind": "release", "decision": "approve", "version": run["id"],
                    "content_digest": "0" * 64, "purpose_ref": "operations", "note": "Safety regression check."}
        assert client.post(f'/v1/runs/{run["id"]}/decisions', headers=APPROVER, json=approval).status_code == 409
        assert client.get("/v1/datasets/depot_load/versions", headers=OWNER).json() == []
        assert client.post(f'/v1/runs/{run["id"]}/replay', headers=OWNER).status_code == 409

        groups = work["definition"]["groups"]
        groups[1]["selected"] = True
        intervention = {"action": "edit", "stage": "groups", "revision": run["revision"],
                        "definition_digest": work["definition_digest"], "reason": "Charge operations to the physical depot.",
                        "changes": {"groups": groups}}
        route = f'{WORKFLOWS}/{run["id"]}/interventions'
        assert client.post(route, headers=OWNER, json=intervention).status_code == 403
        revised = client.post(route, headers=REVIEWER, json=intervention).raise_for_status().json()
        assert revised["state"] == "needs_definition_review" and "version" not in revised
        assert revised["optimization"]["investigation"]["candidates"][0]["groups"][0]["id"] == "facility"
        assert revised["optimization"]["change"]["affected"]["mapping"] == ["reporting_scope"]
        assert len(model.contexts) == 2
        assert client.post(route, headers=REVIEWER, json=intervention).status_code == 409


def test_new_conditional_evaluation_omits_restricted_candidate_values(tmp_path):
    model = DepotModel(forbidden=True)
    with TestClient(app(tmp_path, model)) as client:
        run = open_workflow(client)
    investigation = run["optimization"]["investigation"]
    assert run["state"] == "needs_definition_review" and "version" not in run
    assert all(item["technical"]["status"] == "policy_blocked" and "preview" not in item and "plan" not in item
               for item in investigation["candidates"])
    assert "sealed_label" not in json.dumps(model.contexts[0])
    assert "RESTRICTED-CANARY" not in json.dumps(run)


def test_platform_distinguishes_investigation_paths_from_verified_relationships(tmp_path):
    with TestClient(app(tmp_path, DepotModel(), show_platform=True)) as client:
        run = open_workflow(client)
        denied = client.get("/v1/platform?purpose_ref=foreign", headers=OWNER)
        assert denied.status_code == 403
        view = client.get("/v1/platform?purpose_ref=operations", headers=OWNER).raise_for_status().json()
        assert view["models"] == []
        edges = view["pending_relationships"]
        assert {(edge["left"]["field"], edge["status"], edge["difference"]) for edge in edges} == {
            ("assigned", "uncertain", 0), ("charged", "conflict", 3)}
        assert all(edge["run"] == run["id"] and edge["evidence"]["matches"] == 3 for edge in edges)
        assert "sealed_label" not in json.dumps(view) and "RESTRICTED-CANARY" not in json.dumps(view)


def test_failed_model_review_retains_formal_draft_with_original_review_requirement(tmp_path):
    from test_optimization import SyntheticModel, act, sample, submit

    class BrokenReview(SyntheticModel):
        def autonomy(self, context, phase):
            if phase == "review":
                raise ModelError("Synthetic verification request unavailable.")
            draft, receipt = super().autonomy(context, phase)
            return draft.model_copy(update={"uncertainties": ("Confirm the authorized reporting scope.",)}), receipt

    settings = sample(tmp_path, BrokenReview())
    config = settings.autonomy.model_copy(update={"conditional_governance": True})
    with TestClient(create_app(replace(settings, autonomy=config))) as client:
        first = submit(client)
        assert first["state"] == "needs_mapping_review" and first["active_plan"] and "version" not in first
        assert first["optimization"]["plan_proposal"]["review_error"]
        question, = [item["id"] for item in first["pending"]]
        assert question.startswith("question_")
        reviewed = act(client, first, "confirm", "dataset", confirmed=[question]).raise_for_status().json()
        assert reviewed["state"] == "awaiting_release"


def test_catalog_reuses_same_snapshot_expert_meaning_and_stops_on_conflicts_or_new_data(tmp_path):
    from test_optimization import SyntheticModel, act, sample, submit

    class CatalogModel(SyntheticModel):
        followup_semantic = None

        def autonomy(self, context, phase):
            if context["governance"].get("conditional_planning"):
                return AutonomyPlan(), {"mode": "fixture"}
            return super().autonomy(context, phase)

        def define_semantics(self, context, phase):
            definition, receipt = super().define_semantics(context, phase)
            if self.followup_semantic:
                updated = [item.model_copy(update={"semantic": self.followup_semantic, "key": True,
                                                  "alternatives": ("Could mean another amount.",)})
                           if item.name == "amount" else item for item in definition.variables]
                definition = definition.model_copy(update={"variables": tuple(updated)})
            return definition, receipt

    model = CatalogModel(ambiguous=True)
    settings = sample(tmp_path, model, label_amount=False)
    config = settings.autonomy.model_copy(update={"conditional_governance": True})
    node = "variable:receipts.amount"
    with TestClient(create_app(replace(settings, autonomy=config))) as client:
        first = submit(client)
        variables = first["optimization"]["definition"]["variables"]
        amount = next(item for item in variables if item["name"] == "amount")
        amount.update(semantic="net_paid", meaning="Net USD after refunds.", alternatives=[])
        affirmed = act(client, first, "edit", "semantics", changes={"variables": variables}).raise_for_status().json()
        asset = affirmed["optimization"]["knowledge"][node]
        model.ambiguous, model.followup_semantic = False, "net_paid"
        reused = submit(client, requirement="Reuse the confirmed receipt amount definition in another report.")
        assert asset in reused["optimization"]["knowledge_reused"]
        assert reused["optimization"]["definition_checks"][node]["basis"] == "catalog"
        model.followup_semantic = "gross_total"
        conflicting = submit(client, requirement="Confirm a possible gross amount definition for a separate report.")
        assert any(issue["id"] == node for issue in conflicting["pending"])
        with closing(sqlite3.connect(settings.sources[0].location)) as db, db:
            db.execute("UPDATE incoming SET amount=amount+1 WHERE id='r-01'")
        model.followup_semantic = "net_paid"
        refreshed = submit(client, requirement="Reassess the data after the updated source batch.")
        assert any(issue["id"] == node for issue in refreshed["pending"])
