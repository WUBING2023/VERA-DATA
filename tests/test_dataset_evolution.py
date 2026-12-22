import sqlite3
from contextlib import closing
from dataclasses import replace

from fastapi.testclient import TestClient

from nexus.api import create_app
from nexus.autonomy_contracts import AutonomyPlan, FieldObservation
from nexus.dataset_builder import DatasetBuilderConfig
from nexus.intelligence import Catalog
from nexus.optimization_contracts import Definition
from nexus.store import Store
from test_dataset_builder import environment, launch
from test_proof_based_autonomy import (APPROVER, OWNER, PURPOSE, REVIEWER, ModelFromFixture, approval,
                                       create_lanes, deployment, field, request, start, verify_release)


class DurationFixture(ModelFromFixture):
    def define_semantics(self, context, phase):
        definition, receipt = super().define_semantics(context, phase)
        _, root, _ = self.find_lane(context)
        unit = {"field": field(root, "duration_min"), "semantic": "duration", "name": "duration_min",
                "kind": "integer", "unit": "minute", "meaning": "运行时长", "confidence": 1}
        fields = {item["source"] for item in context["source_profiles"]}
        variables = [item for item in definition.variables if item.field.source in fields and item.semantic]
        return Definition.model_validate({"variables": [*variables, unit]}), receipt

    def autonomy(self, context, phase):
        if "recorded runtime" not in context["requirement"]:
            return super().autonomy(context, phase)
        _, root, _ = self.find_lane(context)
        return AutonomyPlan.model_validate({"root": root, "mappings": [
            {"target": "record_id", "op": "copy", "inputs": [field(root, "entry_id")]},
            {"target": "runtime", "op": "copy", "inputs": [field(root, "duration_min")]}]}), {"mode": "local_tool_fixture"}

    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        if schema_key == "dataset_correction_schema":
            assert context["instruction"] and all("value" not in field for field in context["fields"])
            return contract(change={"kind": "unit", "field": "runtime", "to_unit": "second"}), {"mode": "local_tool_fixture"}
        version = context["catalog"][0]["version"]
        if "release certified runtime detail" in context["requirement"]:
            return contract(candidates=[{"base_version": version, "fields": ["record_id", "runtime"],
                                        "reason": "certified runtime detail"}]), {"mode": "local_tool_fixture"}
        a = next(item["version"] for item in context["catalog"] if item["dataset"] == "standalone_report")
        b = next(item["version"] for item in context["catalog"] if item["dataset"] == "runtime_report")
        assert [a, b] in context["compatible_bases"] or [b, a] in context["compatible_bases"]
        return contract(candidates=[{"base_version": a, "compose_with": b, "fields": ["result", "count", "total_minutes"],
                                    "aggregate": {"group_by": ["result"],
                                                  "measures": [{"name": "count", "op": "count"},
                                                               {"name": "total_minutes", "op": "sum", "field": "runtime"}]},
                                    "reason": "join independently published time and location by the same frozen record."}]), {
                                        "mode": "local_tool_fixture"}


def prepare_duration(path, factory=DurationFixture):
    lanes = create_lanes(path)
    lane, root, _ = lanes["standalone"]
    source = path / "standalone.sqlite"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute(f"ALTER TABLE {lane.events} ADD COLUMN duration_min INTEGER NOT NULL DEFAULT 0")
        db.executemany(f"UPDATE {lane.events} SET duration_min = ? WHERE entry_id = ?",
                       ((2, "S01"), (5, "S02"), (7, "S03")))
    model = factory(lanes)
    settings = deployment(path, lanes, model)
    settings.autonomy.notes[root]["duration_min"] = FieldObservation(semantic="duration", unit="minute")
    return replace(settings, dataset_builder=DatasetBuilderConfig()), lane, root, source


def duration_base(client, root):
    body = request("standalone")
    body.update(requirement="Report recorded runtime one row per record, with original record_id and runtime in minutes.",
                source_refs=[root], dataset="runtime_report")
    body["targets"][1] = {"name": "runtime", "description": "Recorded runtime", "kind": "integer",
                          "semantic": "duration", "unit": "minute", "nullable": False}
    run = client.post("/v1/optimization/workflows", headers=OWNER, json=body).raise_for_status().json()
    assert run["state"] == "awaiting_release", run.get("pending")
    approval(client, run).raise_for_status()
    return run


def publish_correction(client, previous, change, **checks):
    current = client.get(f"/v1/dataset-builder/{previous['id']}", headers=OWNER).raise_for_status().json()
    route = f"/v1/dataset-builder/{current['id']}/corrections"
    body = {"revision": current["revision"], "content_digest": current["version"]["content_digest"],
            "change": change, "reason": "业务责任人确认本版需要修正。"}
    preview = client.post(route + "/preview", headers=OWNER, json=body).raise_for_status().json()
    assert all(preview["impact"][key] == value for key, value in checks.items()), preview["impact"]
    body["preview_digest"] = preview["preview_digest"]
    run = client.post(route, headers=OWNER, json=body).raise_for_status().json()
    assert client.post(route, headers=OWNER, json=body).raise_for_status().json()["id"] == run["id"]
    assert run["state"] == "awaiting_release" and run["version"]["dataset"] == previous["version"]["dataset"]
    return run


def test_trace_correct_unit_filter_and_single_record_from_delivery(tmp_path):
    settings, lane, root, source = prepare_duration(tmp_path)
    with TestClient(create_app(settings)) as client:
        base = duration_base(client, root)
        previous = client.post("/v1/dataset-builder", headers=OWNER, json={"purpose_ref": PURPOSE,
            "semantic_scope": base["id"], "requirement": "release certified runtime detail"}).raise_for_status().json()
        approval(client, previous).raise_for_status()
        prefix = f"/v1/dataset-builder/{previous['id']}"
        trace = client.get(prefix + "/trace?key=S01&field=runtime", headers=OWNER).raise_for_status().json()
        assert trace["delivered"] and trace["row"]["runtime"] == 2 and trace["column"]["operator"] == "copy"
        assert trace["sources"][0]["fields"][-1]["path"] == ["entry_id"]
        assert any(item["path"] == ["duration_min"] for item in trace["sources"][0]["fields"])
        assert all("value" not in item for item in trace["sources"][0]["fields"])
        assert client.get(prefix + "/trace?key=S01", headers=APPROVER).status_code == 403
        released = client.get(prefix, headers=OWNER).raise_for_status().json()
        interpreted = client.post(prefix + "/corrections/interpret", headers=OWNER, json={
            "revision": released["revision"], "content_digest": released["version"]["content_digest"],
            "instruction": "这份报表请按秒表示运行时间。"}).raise_for_status().json()
        assert interpreted["change"] == {"kind": "unit", "field": "runtime", "to_unit": "second"}
        units = publish_correction(client, previous, interpreted["change"], changed_rows=3)
        with closing(sqlite3.connect(source)) as db:
            expected = lambda expr, where="1": [{"record_id": key, "runtime": time} for key, time in db.execute(
                f"SELECT entry_id, {expr} FROM {lane.events} WHERE {where} ORDER BY entry_id")]
            assert verify_release(client, units, expected("duration_min*60"))["exact"]
            filter_spec = {"kind": "filters", "filters": [{"field": "runtime", "op": "gte", "value": 5}]}
            filtered = publish_correction(client, units, filter_spec, removed_rows=1, changed_rows=0)
            assert verify_release(client, filtered, expected("duration_min*60", "duration_min>=5"))["exact"]
            missing = client.get(f"/v1/dataset-builder/{filtered['id']}/trace?key=S01&field=runtime", headers=OWNER)
            assert missing.json()["status"] == "excluded_by_dataset_filter" and missing.json()["sources"]
            record = publish_correction(client, filtered, {"kind": "record", "field": "runtime", "key": "S03",
                                        "expected": 420, "value": 480}, changed_rows=1)
            assert verify_release(client, record, expected("CASE entry_id WHEN 'S03' THEN 480 ELSE duration_min*60 END",
                                                           "duration_min>=5"))["exact"]
        assert client.post(f"/v1/runs/{previous['id']}/replay", headers=OWNER).json()["matches"]
        assert approval(client, units).status_code == 409


def test_two_authorized_bases_and_grouped_measure_have_independent_reference(tmp_path):
    settings, lane, root, source = prepare_duration(tmp_path)
    with TestClient(create_app(settings)) as client:
        a = start(client, "standalone")
        approval(client, a).raise_for_status()
        b = duration_base(client, root)
        combined = launch(client, mode="autonomous")
        assert combined["state"] == "awaiting_release", combined["builder"]
        store = Store(settings.state)
        pending = store.get(combined["id"])
        actual = [(row["result"], row["count"], row["total_minutes"]) for row in pending["bundle"]["data"]]
        with closing(sqlite3.connect(source)) as db:
            expected = db.execute(f"SELECT d.display_value, count(*), sum(e.duration_min) FROM {lane.events} e "
                                  f"JOIN {lane.directory} d ON e.{lane.key}=d.registry_id GROUP BY d.display_value").fetchall()
        assert sorted(actual) == sorted(expected)
        assert pending["bundle"]["lineage"]["builder"]["composition"]["base_versions"] == [a["id"], b["id"]]
        assert verify_release(client, combined, pending["bundle"]["data"])["exact"]
        next_version = launch(client, mode="autonomous")
        asset = store.get(b["id"])["optimization"]["release_asset"]["key"]
        Catalog(settings.state, settings.autonomy.organization).invalidate(asset, "invalidated_test")
        assert approval(client, next_version).status_code == 409


def source_change_journey(tmp_path):
    settings, _, lanes = environment(tmp_path)
    lane, root, _ = lanes["standalone"]
    source = tmp_path / "standalone.sqlite"
    with TestClient(create_app(settings)) as client:
        base = start(client, "standalone")
        approval(client, base).raise_for_status()
        draft = launch(client)
        previous = approval(client, draft).raise_for_status().json()
        route = f"/v1/dataset-builder/{draft['id']}/continuity"
        client.post(route, headers=OWNER, json={"revision": previous["revision"],
            "content_digest": draft["version"]["content_digest"]}).raise_for_status()
        event = {"source_ref": root, "event_ref": "batch_2"}
        assert client.post(route + "/source-change", headers=OWNER, json=event).status_code == 403
        assert client.post(route + "/source-change", headers=REVIEWER, json=event).json()["status"] == "unchanged"
        with closing(sqlite3.connect(source)) as db, db:
            db.execute(f"UPDATE {lane.directory} SET display_value='New North' WHERE registry_id='G4'")
            db.execute(f"INSERT INTO {lane.events} VALUES ('S04','L6','private')")
            db.execute(f"DELETE FROM {lane.events} WHERE entry_id='S03'")
        waiting = client.post(route + "/source-change", headers=REVIEWER, json=event).raise_for_status().json()
        assert waiting["status"] == "awaiting_authorized_foundation" and waiting["snapshots"] != Store(settings.state).get(base["id"])["inputs"]
        fresh = start(client, "standalone")
        approval(client, fresh).raise_for_status()
    with TestClient(create_app(settings)) as client:
        checked = client.post(f"/v1/platform/semantic-recheck/{base['id']}?purpose_ref={PURPOSE}",
                              headers=REVIEWER).raise_for_status().json()
        result, = checked["watched_datasets"]
        assert result["status"] == "awaiting_release" and result["model_calls"] == 0
        again = client.post(route + "/source-change", headers=REVIEWER, json=event).raise_for_status().json()
        assert again["successor"] == result["successor"]
        rebuilt = client.get(f"/v1/dataset-builder/{result['successor']}", headers=OWNER).raise_for_status().json()
        delta = rebuilt["builder"]["impact"]["revision"]
        assert (delta["added_rows"], delta["removed_rows"], delta["changed_rows"]) == (1, 1, 1)
        delivery = verify_release(client, rebuilt, lane.expected(source))
        assert delivery["exact"]
        replayed = client.post(f"/v1/runs/{draft['id']}/replay", headers=OWNER).raise_for_status().json()
        assert replayed["matches"]
        return {"kind": "controlled_source_change", "waiting": waiting, "checked": checked, "repeat": again,
                "old": draft["id"], "new": rebuilt["id"], "delta": delta, "delivery": delivery, "history_replay": replayed}


def test_source_event_resumes_from_persistent_state_and_deduplicates(tmp_path):
    source_change_journey(tmp_path)


def test_verified_batch_prepares_one_distinct_approval_with_retained_plan(tmp_path):
    settings, lane, root, source = prepare_duration(tmp_path)
    with TestClient(create_app(settings)) as client:
        prior = duration_base(client, root)
        store = Store(settings.state)
        original = store.get(prior["id"])
        with closing(sqlite3.connect(source)) as db, db:
            db.execute(f"UPDATE {lane.events} SET duration_min=6 WHERE entry_id='S02'")
        endpoint = f"/v1/platform/semantic-recheck/{prior['id']}?purpose_ref={PURPOSE}&prepare_refresh=true"
        assert client.post(endpoint, headers=OWNER).status_code == 403
        prepared = client.post(endpoint, headers=REVIEWER).raise_for_status().json()["foundation_refresh"]
        assert prepared["status"] == "awaiting_release" and prepared["model_calls"] == 0
        repeated = client.post(endpoint, headers=REVIEWER).raise_for_status().json()["foundation_refresh"]
        assert repeated == prepared
        fresh = client.get(f"/v1/runs/{prepared['run']}", headers=OWNER).raise_for_status().json()
        revised = store.get(fresh["id"])
        assert revised["approved_plan"] == original["approved_plan"] and revised["inputs"] != original["inputs"]
        assert revised["optimization"]["knowledge_reused"]
        rows = [{"record_id": key, "runtime": value} for key, value in (("S01", 2), ("S02", 6), ("S03", 7))]
        assert verify_release(client, fresh, rows)["exact"]
        assert client.post(f"/v1/runs/{prior['id']}/replay", headers=OWNER).raise_for_status().json()["matches"]
