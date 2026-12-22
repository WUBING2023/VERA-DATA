import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace

from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, create_app
from nexus.autonomy_contracts import AutonomyConfig, AutonomyPlan, Database
from nexus.database_schema import discover_database
from nexus.intelligence import Catalog
from nexus.model import ChatModel
from nexus.optimization_contracts import Definition


PURPOSE = "factory_reporting"
OWNER = {"Authorization": "Bearer requester-v092"}
REVIEWER = {"Authorization": "Bearer reviewer-v092"}
APPROVER = {"Authorization": "Bearer approver-v092"}
ROOT = "/v1/optimization/workflows"
ROLE = "physical_production_site"
DOMAIN = "production_location_role_v1"


@dataclass(frozen=True)
class Lane:
    name: str
    events: str
    directory: str
    origin: str
    key: str
    values: tuple[str, ...]
    claim: str | None = ROLE
    declared: str | None = None

    def write(self, path):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f"CREATE TABLE {self.directory}(registry_id TEXT PRIMARY KEY, display_value TEXT NOT NULL)")
            db.execute(f"""CREATE TABLE {self.events}(entry_id TEXT PRIMARY KEY,
                       {self.key} TEXT NOT NULL REFERENCES {self.directory}(registry_id), local_memo TEXT)""")
            db.executemany(f"INSERT INTO {self.directory} VALUES (?,?)", zip(self.values[:2], ("North Shop", "South Shop"), strict=True))
            db.executemany(f"INSERT INTO {self.events} VALUES (?,?,?)",
                           [(f"{self.origin}{index:02d}", key, "CONFIDENTIAL_CANARY") for index, key in enumerate(self.values, 1)])

    def expected(self, path):
        with closing(sqlite3.connect(path)) as db:
            return [{"record_id": key, "result": name} for key, name in db.execute(
                f"SELECT events.entry_id, directory.display_value FROM {self.events} events JOIN {self.directory} directory "
                f"ON events.{self.key}=directory.registry_id ORDER BY events.entry_id")]


LANES = (
    Lane("legacy", "manufacturing_checks", "original_sites", "H", "factory_code", ("P1", "Q2", "P1"), claim=None),
    Lane("renamed", "supplier_audits", "location_directory", "N", "supplier_site_id", ("X8", "Y9", "Y9")),
    Lane("conflict", "invoice_records", "billing_offices", "C", "invoice_location_ref", ("R4", "S5", "R4"),
         declared="billing_office"),
    Lane("broken", "material_availability", "plant_location_map", "B", "observed_site", ("K2", "J8", "missing")),
    Lane("standalone", "packaging_records", "facility_directory", "S", "plant_reference", ("G4", "L6", "G4"),
         claim="packaging_location", declared="packaging_location"),
)


def field(source, name):
    return {"source": source, "field": name}


class ModelFromFixture:
    def __init__(self, lanes):
        self.lanes = lanes
        self.views = []

    def find_lane(self, context):
        ids = {profile["source"] for profile in context["source_profiles"]}
        lane, root, lookup = next((lane, root, lookup) for lane, root, lookup in self.lanes.values() if root in ids)
        return lane, root, lookup

    def define_semantics(self, context, phase):
        self.views.append(context)
        lane, root, lookup = self.find_lane(context)
        variables = [(root, "entry_id", "record_id"), (root, lane.key, lane.claim), (root, "local_memo", None),
                     (lookup, "registry_id", "registry_key"), (lookup, "display_value", "result")]
        return Definition.model_validate({"variables": [{"field": field(source, name), "name": name, "semantic": semantic,
                      "meaning": name, "kind": "text", "confidence": 0.96} for source, name, semantic in variables]}), {"mode": "fixture"}

    def autonomy(self, context, phase):
        lane, root, lookup = self.find_lane(context)
        return AutonomyPlan.model_validate({
            "root": root,
            "mappings": [{"target": "record_id", "op": "copy", "inputs": [field(root, "entry_id")]},
                         {"target": "result", "op": "copy", "inputs": [field(lookup, "display_value")]}],
            "associations": [{"left": field(root, lane.key), "right": field(lookup, "registry_id"), "method": "exact"}],
            "quality": [{"kind": "unique", "source": root, "fields": ["entry_id"]}],
        }), {"mode": "fixture"}


def create_lanes(path):
    observed = {}
    for lane in LANES:
        file = path / (lane.name + ".sqlite")
        lane.write(file)
        ids = {table.table: table.id for table in discover_database(lane.name, "sqlite", str(file), "public", max_fields=20)}
        observed[lane.name] = (lane, ids[lane.events], ids[lane.directory])
    return observed


def deployment(path, lanes, model, *, enabled=True):
    databases, notes = [], {}
    for lane, root, lookup in lanes.values():
        databases.append(Database(id=lane.name, connector="sqlite", location=str(path / (lane.name + ".sqlite"))))
        notes[root] = {"entry_id": {"semantic": "record_id"}, lane.key: {
            "namespace": DOMAIN, "comment": f"Identifier used in {lane.events}.",
            **({"semantic": lane.declared} if lane.declared else {}),
        }}
        notes[lookup] = {"registry_id": {"semantic": "registry_key", "namespace": DOMAIN}, "display_value": {"semantic": "result"}}
    actors = {"requester-v092": Actor("requester", "requester", (PURPOSE, "other_purpose")),
              "reviewer-v092": Actor("reviewer", "reviewer"), "approver-v092": Actor("approver", "approver")}
    config = AutonomyConfig.model_validate({
        "organization": "workshop", "databases": databases, "notes": notes, "conditional_governance": True,
        "definition_format": "field_map", "bind_output_keys": True, "proof_based_autonomy": enabled,
        "portable_role_namespaces": [DOMAIN], "external_model": isinstance(model, ChatModel),
        "allow_expert_model_guidance": isinstance(model, ChatModel), "model_sources": list(notes),
    })
    return Settings(path / "state.sqlite", (), (), actors, (), PURPOSE, model, autonomy=config)


def request(name, purpose=PURPOSE):
    focus = "billing office" if name == "conflict" else "producing site"
    return {"requirement": f"Report one record per inspection. Include the original record_id and the {focus} name as result. "
                           f"Use the declared foreign key. Ignore local memo and retain original text.",
            "dataset": name + "_report", "primary_key": "record_id", "automation": "fully_ai", "purpose_ref": purpose,
            "database_refs": [name], "targets": [{"name": "record_id", "description": "Original record identifier",
                                                        "semantic": "record_id", "kind": "text"},
                   {"name": "result", "description": "Registry display name", "semantic": "result", "kind": "text"}]}


def start(client, lane, purpose=PURPOSE, requirement=None):
    body = request(lane, purpose)
    if requirement:
        body["requirement"] = requirement
    return client.post(ROOT, headers=OWNER, json=body).raise_for_status().json()


def certify(client, run, column, semantic):
    variables = run["optimization"]["definition"]["variables"]
    for variable in variables:
        if variable["field"]["field"] == column:
            variable.update(semantic=semantic, meaning="Certified identifier of the business role " + semantic, alternatives=[])
    body = {"action": "edit", "stage": "variables", "revision": run["revision"],
            "definition_digest": run["optimization"]["definition_digest"], "reason": "Approved organization role definition.",
            "changes": {"variables": variables}}
    return client.post(f"{ROOT}/{run['id']}/interventions", headers=REVIEWER, json=body).raise_for_status().json()


def approval(client, run, **changes):
    version = run["version"]
    return client.post(f"/v1/runs/{run['id']}/decisions", headers=APPROVER, json={
        "kind": "release", "decision": "approve", "purpose_ref": PURPOSE, "version": version["id"],
        "content_digest": version["content_digest"], "note": "Approved the synthetic delivery.", **changes})


def verify_release(client, run, expected):
    version = run["version"]
    path = f"/v1/datasets/{version['dataset']}/versions/{version['id']}/artifacts/data"
    endpoint = path + "?purpose_ref=" + PURPOSE
    before = client.get(endpoint, headers=OWNER).status_code
    wrong = approval(client, run, content_digest="0" * 64).status_code
    succeeded = approval(client, run).status_code
    after = client.get(endpoint, headers=OWNER).json()
    wrong_purpose = client.get(path + "?purpose_ref=other_purpose", headers=OWNER).status_code
    replay = client.post(f"/v1/runs/{run['id']}/replay", headers=OWNER).raise_for_status().json()
    return {"prior_read": before, "incorrect_fingerprint": wrong, "approval": succeeded,
            "incorrect_purpose": wrong_purpose, "exact": after == expected, "rows": len(after), "replay": replay}


def test_new_source_transfer_and_scope_execute_with_expert_provenance(tmp_path):
    lanes = create_lanes(tmp_path)
    model = ModelFromFixture(lanes)
    settings = deployment(tmp_path, lanes, model)
    with TestClient(create_app(settings)) as client:
        seed = certify(client, start(client, "legacy"), "factory_code", ROLE)
    with TestClient(create_app(replace(settings, autonomy=settings.autonomy.model_copy(update={"proof_based_autonomy": False})))) as client:
        control = start(client, "renamed")
        assert control["state"] == "needs_definition_review"
    with TestClient(create_app(settings)) as client:
        adopted = start(client, "renamed")
        work = adopted["optimization"]
        assert adopted["state"] == "awaiting_release", adopted["pending"]
        transfer, = work["knowledge_transferred"]
        assert transfer["node"].endswith(".supplier_site_id")
        assert transfer["origin"] in seed["optimization"]["knowledge"].values()
        assert work["scoped_delivery"]["deferred"][0]["id"].endswith(".local_memo")
        catalog = Catalog(settings.state, settings.autonomy.organization)
        assert catalog.history(transfer["asset"]["key"])[0]["upstream"] == [transfer["origin"]]
        result = verify_release(client, adopted, lanes["renamed"][0].expected(tmp_path / "renamed.sqlite"))
        assert result["exact"] and result["prior_read"] == result["incorrect_purpose"] == 403
        assert result["approval"] == 200 and result["incorrect_fingerprint"] == 409
        assert result["replay"]["matches"] and result["replay"]["model_calls"] == 0
        lane = lanes["renamed"][0]
        with closing(sqlite3.connect(tmp_path / "renamed.sqlite")) as db, db:
            db.execute(f"UPDATE {lane.events} SET {lane.key}='UNKNOWN' WHERE entry_id='N01'")
        drifted = start(client, "renamed")
        assert drifted["state"] == "needs_definition_review"
        assert any(item["reason"] == "transferred_role_requires_current_evidence" for item in drifted["pending"])
        with closing(sqlite3.connect(tmp_path / "renamed.sqlite")) as db, db:
            db.execute(f"UPDATE {lane.events} SET {lane.key}=? WHERE entry_id='N01'", (lane.values[0],))
        next_run = start(client, "renamed")
        catalog.invalidate(transfer["origin"]["key"], "test_certification_revoked")
        assert approval(client, next_run).status_code == 409


def test_transfer_refuses_conflicting_scope_fk_and_purpose_and_local_scope_works(tmp_path):
    lanes = create_lanes(tmp_path)
    model = ModelFromFixture(lanes)
    settings = deployment(tmp_path, lanes, model)
    with TestClient(create_app(settings)) as client:
        certify(client, start(client, "legacy"), "factory_code", ROLE)
        for name, status in (("conflict", "semantic_or_type_conflict"), ("broken", "current_foreign_key_not_verified")):
            run = start(client, name)
            work = run["optimization"]
            assert run["state"] == "needs_definition_review" and "version" not in run
            assert status in {row["status"] for row in work["knowledge_transfer"]}
            assert not work["knowledge_transferred"]
        other = start(client, "renamed", "other_purpose")
        assert other["state"] == "needs_definition_review" and not other["optimization"].get("knowledge_transferred")
        separate = start(client, "standalone")
        assert separate["state"] == "awaiting_release"
        assert not separate["optimization"].get("knowledge_transferred")


def test_declared_labels_without_model_confidence_are_verified_on_the_new_opt_in_path(tmp_path):
    lanes = create_lanes(tmp_path)

    class NoConfidence(ModelFromFixture):
        def define_semantics(self, context, phase):
            proposed, receipt = super().define_semantics(context, phase)
            return proposed.model_copy(update={"variables": tuple(item.model_copy(update={"confidence": None})
                                                                  for item in proposed.variables)}), receipt

    model = NoConfidence(lanes)
    with TestClient(create_app(deployment(tmp_path, lanes, model, enabled=False))) as client:
        original = start(client, "standalone")
        assert original["state"] == "needs_definition_review"
    with TestClient(create_app(deployment(tmp_path, lanes, model))) as client:
        updated = start(client, "standalone")
        assert updated["state"] == "awaiting_release"
        assert updated["optimization"]["scoped_delivery"]["deferred"][0]["id"].endswith(".local_memo")
