import json
import sqlite3
from dataclasses import replace

from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, create_app
from nexus.autonomy_contracts import AutonomyConfig, AutonomyPlan, Database, FieldObservation
from nexus.model import ChatModel
from nexus.store import Store


OWNER = {"Authorization": "Bearer demo-owner"}
REVIEWER = {"Authorization": "Bearer demo-reviewer"}
APPROVER = {"Authorization": "Bearer demo-approver"}


def ref(source, field):
    return {"source": source, "field": field}


def sample(tmp_path):
    left_path, right_path = tmp_path / "dev_facts.sqlite", tmp_path / "dev_directory.sqlite"
    with sqlite3.connect(left_path) as db:
        db.execute("CREATE TABLE measurements (event_key TEXT PRIMARY KEY, lab_ref TEXT NOT NULL, length_cm INTEGER NOT NULL)")
        db.executemany("INSERT INTO measurements VALUES (?,?,?)", ((f"event-{i}", f"lab-{i % 3}", (i + 12) * 5) for i in range(20)))
    with sqlite3.connect(right_path) as db:
        db.execute("CREATE TABLE locations (lab_key TEXT PRIMARY KEY, lab_title TEXT NOT NULL)")
        db.executemany("INSERT INTO locations VALUES (?,?)", [(f"lab-{i}", f"PRIVATE_RAW_CANARY_{i}") for i in range(3)])
    from nexus.contracts import Source

    sources = (Source(id="measurements", connector="sqlite", location=str(left_path), table="measurements"),
               Source(id="locations", connector="sqlite", location=str(right_path), table="locations"))
    notes = {"measurements": {"event_key": FieldObservation(semantic="event_id"),
                              "lab_ref": FieldObservation(namespace="test-site"),
                              "length_cm": FieldObservation(semantic="length_m", unit="cm")},
             "locations": {"lab_key": FieldObservation(namespace="test-site"),
                           "lab_title": FieldObservation(semantic="location_name")}}
    request = {"requirement": "Return each event with the location and measured length in meters.",
               "source_refs": ["measurements", "locations"], "dataset": "measurements_unified", "primary_key": "event_id",
               "targets": [{"name": "event_id", "kind": "text", "description": "measurement event identifier"},
                           {"name": "length_m", "kind": "decimal", "unit": "m", "description": "measured length in meters"},
                           {"name": "location_name", "kind": "text", "description": "site name"}]}
    plan = {"root": "measurements",
            "schema": [{"source": "measurements", "field": "length_cm", "semantic": "length_m", "confidence": 0.97}],
            "associations": [{"left": ref("measurements", "lab_ref"), "right": ref("locations", "lab_key")}],
            "mappings": [{"target": "event_id", "op": "copy", "inputs": [ref("measurements", "event_key")]},
                         {"target": "length_m", "op": "unit", "inputs": [ref("measurements", "length_cm")],
                          "params": {"from_unit": "cm", "to_unit": "m"}},
                         {"target": "location_name", "op": "copy", "inputs": [ref("locations", "lab_title")]}],
            "quality": [{"source": "measurements", "kind": "not_null", "fields": ["length_cm"]}]}
    actors = {"demo-owner": Actor("owner", "requester", ("research",)), "demo-reviewer": Actor("expert", "reviewer"),
              "demo-approver": Actor("release", "approver")}
    settings = Settings(tmp_path / "test.sqlite", sources, (), actors, ("measurements", "locations"), "research", None,
                        autonomy=AutonomyConfig(organization="lab_group", notes=notes,
                                                databases=(Database(id="labs_db", connector="sqlite", location=str(left_path)),)))
    return settings, request, plan, left_path


class PlanRecorder:
    def __init__(self, plan, review_changes=True):
        self.plan = plan
        self.calls = []
        self.review_changes = review_changes

    def autonomy(self, context, phase):
        self.calls.append(phase)
        payload = json.dumps(context)
        assert "PRIVATE_RAW_CANARY" not in payload
        assert "violation_refs" not in payload
        initial = json.loads(json.dumps(self.plan))
        if phase == "initial" and self.review_changes:
            initial["mappings"][1]["params"]["to_unit"] = "kg"
            initial["probes"] = [{"mapping": self.plan["mappings"][1]}]
        if phase == "review" and self.review_changes:
            assert any(item["hard"] for item in context["assessment"]["blockers"])
            assert context["probe_results"][0]["result"]["converted"] == 20
        return AutonomyPlan.model_validate(initial), {"mode": "fixture", "usage": {}}


def grant(client, run):
    version = run["version"]
    payload = {"kind": "release", "decision": "approve", "version": version["id"],
               "content_digest": version["content_digest"], "purpose_ref": "research", "note": "Approved synthetic example"}
    endpoint = f"/v1/runs/{run['id']}/decisions"
    assert client.post(endpoint, headers=OWNER, json=payload).status_code == 403
    assert client.post(endpoint, headers=APPROVER, json=payload).raise_for_status().json()["state"] == "released"
    return f"/v1/datasets/{version['dataset']}/versions/{version['id']}/artifacts/data"


def test_model_evidence_verified_delivery_reuse_and_drift(tmp_path):
    settings, request, plan, source_path = sample(tmp_path)
    model = PlanRecorder(plan)
    settings = replace(settings, model=model)
    client = TestClient(create_app(settings))
    url = "/v1/autonomy/runs"
    run = client.post(url, headers=OWNER, json=request).raise_for_status().json()
    assert run["state"] == "awaiting_release", run
    assert model.calls == ["initial", "review"]
    assert run["first_plan"]["plan"]["mappings"][1]["params"]["to_unit"] == "kg"
    assert run["active_plan"]["mappings"][1]["params"]["to_unit"] == "m"
    rows = client.get(grant(client, run), params={"purpose_ref": "research"}, headers=OWNER).raise_for_status().json()
    assert len(rows) == 20 and rows[0]["length_m"] == "0.6"
    assert client.post(f"/v1/runs/{run['id']}/replay", headers=OWNER).raise_for_status().json()["matches"]

    client = TestClient(create_app(settings))
    again = client.post(url, headers=OWNER, json=request).raise_for_status().json()
    assert again["reuse"]["model_calls"] == 0 and model.calls == ["initial", "review"]
    assert again["version"]["content_digest"] == run["version"]["content_digest"]

    differently_worded = {**request, "requirement": "List measured events at their sites, using meters."}
    new_task = client.post(url, headers=OWNER, json=differently_worded).raise_for_status().json()
    assert new_task["state"] == "awaiting_release", new_task
    assert all(item["revalidated_catalog_asset"] for item in new_task["assessment"]["mappings"].values())

    with sqlite3.connect(source_path) as db:
        db.execute("ALTER TABLE measurements RENAME COLUMN length_cm TO changed_length")
    refreshed = client.post("/v1/autonomy/catalog/refresh", headers=REVIEWER,
                            json={"source_refs": ["measurements", "locations"]}).raise_for_status().json()
    assert next(item for item in refreshed["observations"] if item["source"] == "measurements")["schema_changed"]
    catalog = client.get("/v1/autonomy/catalog", headers=REVIEWER).raise_for_status().json()
    assert all(asset["status"] == "stale" for asset in catalog["assets"] if asset["kind"] == "dataset")
    assert client.post(f"/v1/runs/{run['id']}/replay", headers=OWNER).raise_for_status().json()["matches"]


def test_expert_required_for_unproved_identity_and_wrong_organization_cannot_read(tmp_path):
    settings, request, plan, _ = sample(tmp_path)
    notes = {source: {name: observation for name, observation in fields.items() if not observation.namespace}
             for source, fields in settings.autonomy.notes.items()}
    settings = replace(settings, model=PlanRecorder(plan, review_changes=False), autonomy=AutonomyConfig(organization="lab_group", notes=notes))
    client = TestClient(create_app(settings))
    run = client.post("/v1/autonomy/runs", headers=OWNER, json=request).raise_for_status().json()
    assert run["state"] == "needs_mapping_review" and len(run["pending"]) == 1
    assert run["pending"][0]["reason"] == "insufficient_identity_evidence"
    path = f"/v1/autonomy/runs/{run['id']}/review"
    body = {"revision": run["revision"], "plan_digest": run["plan_digest"], "note": "Site IDs use the same organization registry.",
            "confirmed": [item["id"] for item in run["pending"]]}
    assert client.post(path, headers=OWNER, json=body).status_code == 403
    final = client.post(path, headers=REVIEWER, json=body).raise_for_status().json()
    assert final["state"] == "awaiting_release"
    release = grant(client, final)
    second_settings = replace(settings, autonomy=AutonomyConfig(organization="other_group", notes=notes))
    other = TestClient(create_app(second_settings))
    assert other.get(release, headers=OWNER, params={"purpose_ref": "research"}).status_code == 404
    assert other.get(f"/v1/runs/{run['id']}", headers=OWNER).status_code == 404
    assert not other.get("/v1/autonomy/catalog", headers=REVIEWER).raise_for_status().json()["assets"]


def test_unknown_sqlite_discovery_and_external_model_scope(tmp_path, monkeypatch):
    settings, request, _, _ = sample(tmp_path)
    called = []
    model = ChatModel("https://autonomy.invalid/v1", "validator", "local-fixture-key")
    monkeypatch.setattr(model, "autonomy", lambda *args: called.append(args))
    client = TestClient(create_app(replace(settings, model=model)))
    response = client.get("/v1/autonomy/databases/labs_db", headers=REVIEWER).raise_for_status().json()
    tables = [item for item in response["tables"] if item["readable"]]
    assert len(tables) == 1 and "length_cm" in tables[0]["schema"]["fields"]
    assert client.get("/v1/autonomy/catalog", headers=OWNER).status_code == 403
    assert client.post("/v1/autonomy/runs", headers=OWNER, json=request).status_code == 403
    assert not called
    denial = next(iter(Store(settings.state).recent("owner")))
    assert Store(settings.state).audits(denial["id"])[0]["result"] == "denied"


def test_registry_can_onboard_an_unfamiliar_database_without_preregistered_tables(tmp_path, monkeypatch):
    from nexus.server import read_settings

    _, _, _, source = sample(tmp_path)
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"default_purpose": "research",
                                    "actors": {"TEST_OWNER_TOKEN": {"name": "owner", "role": "requester", "purposes": ["research"]},
                                               "TEST_REVIEW_TOKEN": {"name": "expert", "role": "reviewer"}},
                                    "autonomy": {"organization": "new_org", "databases": [{"id": "new_db", "connector": "sqlite",
                                                                                           "location": source.name}]}}),
                        encoding="utf-8")
    monkeypatch.setenv("TEST_OWNER_TOKEN", "demo-owner")
    monkeypatch.setenv("TEST_REVIEW_TOKEN", "demo-reviewer")

    class ObserveOnly:
        def autonomy(self, context, _phase):
            profile, = context["source_profiles"]
            assert profile["fields"]["length_cm"]["type"] == "integer"
            return AutonomyPlan.model_validate({"schema": [{"source": profile["source"], "field": "length_cm",
                                                            "semantic": "length_cm", "kind": "integer"}]}), {"mode": "fixture"}

    monkeypatch.setattr(ChatModel, "from_env", lambda: ObserveOnly())
    settings = read_settings(registry, tmp_path / "onboarded_state.sqlite")
    client = TestClient(create_app(settings))
    assert client.post("/v1/autonomy/catalog/refresh", headers=REVIEWER, json={"database_refs": ["new_db"]}).status_code == 200
    request = {"database_refs": ["new_db"], "requirement": "Identify the recorded physical quantities.",
               "semantic_vocabulary": {"length_cm": "recorded physical length in cm"}}
    response = client.post("/v1/autonomy/runs", headers=OWNER, json=request).raise_for_status().json()
    assert response["state"] == "observed", response
    assert all(not observation["schema_changed"] for observation in response["observations"].values())
    before = client.get("/v1/autonomy/catalog", headers=REVIEWER).raise_for_status().json()
    assert any(asset["kind"] == "semantic" for asset in before["assets"])

    with sqlite3.connect(source) as db:
        db.execute("DROP TABLE measurements")
    refreshed = client.post("/v1/autonomy/catalog/refresh", headers=REVIEWER,
                            json={"database_refs": ["new_db"]}).raise_for_status().json()
    assert refreshed["observations"][0]["schema_changed"]
    assert refreshed["observations"][0]["invalidated_assets"]


def test_new_database_can_extend_a_task_with_revalidated_organization_knowledge(tmp_path):
    settings, request, plan, _ = sample(tmp_path)
    first = TestClient(create_app(replace(settings, model=PlanRecorder(plan, review_changes=False))))
    assert first.post("/v1/autonomy/runs", headers=OWNER, json=request).raise_for_status().json()["state"] == "awaiting_release"

    additions = tmp_path / "addition.sqlite"
    with sqlite3.connect(additions) as db:
        db.execute("CREATE TABLE shift_codes (site_id TEXT PRIMARY KEY, shift_name TEXT NOT NULL)")
        db.executemany("INSERT INTO shift_codes VALUES (?, ?)", [(f"lab-{i}", f"shift-{i}") for i in range(3)])
    config = settings.autonomy.model_copy(update={"databases": (Database(id="shifts", connector="sqlite", location=str(additions)),)})
    added = TestClient(create_app(replace(settings, autonomy=config, model=None))).get(
        "/v1/autonomy/databases/shifts", headers=REVIEWER).raise_for_status().json()["tables"][0]["id"]
    new_notes = {**config.notes, added: {"site_id": FieldObservation(namespace="test-site"),
                                       "shift_name": FieldObservation(semantic="shift_name")}}
    config = config.model_copy(update={"notes": new_notes})
    extended = {**plan, "associations": [*plan["associations"], {"left": ref("locations", "lab_key"), "right": ref(added, "site_id")}],
                "mappings": [*plan["mappings"], {"target": "shift_name", "op": "copy", "inputs": [ref(added, "shift_name")] }]}

    class UsesCandidates(PlanRecorder):
        def autonomy(self, context, phase):
            relationship_assets = [item for item in context["known_verified_assets"] if item["kind"] == "relationship"]
            assert any(item["payload"]["right"]["source"] == "locations" for item in relationship_assets)
            assert any(item["definition"]["right"]["source"] == added for item in context["candidate_relationships"])
            return super().autonomy(context, phase)

    client = TestClient(create_app(replace(settings, autonomy=config, model=UsesCandidates(extended, review_changes=False))))
    body = {**request, "requirement": "Report site measurements together with the new work shifts.",
            "database_refs": ["shifts"], "source_refs": [*request["source_refs"], added],
            "targets": [*request["targets"], {"name": "shift_name", "kind": "text", "description": "The applicable work shift"}]}
    run = client.post("/v1/autonomy/runs", headers=OWNER, json=body).raise_for_status().json()
    assert run["state"] == "awaiting_release", run
    assert sum(item["revalidated_catalog_asset"] for item in run["assessment"]["mappings"].values()) == 3
    records = client.get(grant(client, run), params={"purpose_ref": "research"}, headers=OWNER).raise_for_status().json()
    assert len(records) == 20 and records[0]["shift_name"] == "shift-0"
