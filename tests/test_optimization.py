import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, create_app
from nexus.autonomy_contracts import AutonomyConfig, AutonomyPlan, Database, FieldObservation
from nexus.autonomy_planning import quality_key
from nexus.contracts import FieldRef, Source
from nexus.model import ChatModel
from nexus.optimization_contracts import Definition


ROOT = "/v1/optimization/workflows"
OWNER = {"Authorization": "Bearer owner-key"}
EXPERT = {"Authorization": "Bearer expert-key"}
APPROVER = {"Authorization": "Bearer approver-key"}
OTHER = {"Authorization": "Bearer other-key"}


def ref(source, field):
    return {"source": source, "field": field}


def variable(source, field, semantic, kind="text", **extra):
    return {"field": ref(source, field), "name": field, "semantic": semantic, "kind": kind,
            "meaning": semantic.replace("_", " "), "confidence": 0.96,
            "evidence": [f"{source}.{field} profile and source description"], **extra}


def group(field="corporate_code", semantic="supplier_group"):
    return {"id": "supplier_segment", "label": "供应商分组", "basis": "按经确认的供货主体分组",
            "fields": [ref("receipts", field)], "selected": True, "confidence": 0.96,
            "output": {"name": "supplier_segment", "description": "分组标识", "kind": "text", "semantic": semantic}}


class SyntheticModel:
    def __init__(self, *, ambiguous=False):
        self.ambiguous = ambiguous
        self.calls = []

    def define_semantics(self, context, phase):
        self.calls.append(("definition", phase, deepcopy(context)))
        assert "private-receipt-canary" not in str(context)
        variables = [variable("receipts", "id", "receipt_identifier", key=True),
                     variable("receipts", "supplier_code", "factory_id", usage="analysis"),
                     variable("receipts", "corporate_code", "supplier_group"),
                     variable("receipts", "amount", "net_paid", "integer", unit="usd"),
                     variable("receipts", "status", "receipt_status", "enum", codes={"OK": "accepted", "HOLD": "held"}),
                     variable("plant", "factory_code", "factory_id"),
                     variable("plant", "label", "factory_label")]
        if self.ambiguous:
            variables[3].update(semantic=None, meaning="可能是含税总额或退款后实付。",
                                alternatives=["含税总额", "退款后实付"], confidence=0.99)
        groups = [group(), {**group("supplier_code", "factory_id"), "id": "factory_option", "selected": False}]
        if phase == "expert":
            prior = context["previous_definition"]
            assert context["stage"] == "groups"
            if context["expert_instruction"] == "取消交付分组":
                groups[0]["selected"] = False
            else:
                assert "实际供货工厂" in context["expert_instruction"]
                groups[0] = group("supplier_code", "factory_id")
                groups[0]["basis"] = "按实际供货工厂的编码归类"
            # A changed variable outside the requested stage must be ignored.
            variables = deepcopy(prior["variables"])
            variables[3]["meaning"] = "不得影响的跨阶段伪修改"
        return Definition.model_validate({"variables": variables, "groups": groups}), {"mode": "fixture"}

    def autonomy(self, context, phase):
        self.calls.append(("plan", phase, deepcopy(context)))
        assert "private-receipt-canary" not in str(context)
        requested = context.get("requested_standard")
        targets = context["targets"] or next((item["fields"] for item in context["standards"] if item["ref"] == requested), [])
        if not targets:
            return AutonomyPlan(), {"mode": "fixture"}
        group_field = context["governance"]["definition"]["groups"][0]["fields"][0]["field"]
        assert group_field in {"supplier_code", "corporate_code"}
        plan = {"root": "receipts", "standard_ref": requested, "mappings": [
                    {"target": "receipt_id", "op": "copy", "inputs": [ref("receipts", "id")]},
                    {"target": "supplier_segment", "op": "copy", "inputs": [ref("receipts", group_field)]},
                    {"target": "net_amount", "op": "copy", "inputs": [ref("receipts", "amount")]},
                    {"target": "factory_label", "op": "copy", "inputs": [ref("plant", "label")]}],
                "associations": [{"left": ref("receipts", "supplier_code"), "right": ref("plant", "factory_code")}],
                "quality": [{"kind": "unique", "source": "receipts", "fields": ["id"]}]}
        if context["governance"].get("expert_instruction") == "检查净额上限 30 美元":
            plan["quality"] = [{"kind": "range", "source": "receipts", "fields": ["amount"],
                                "params": {"maximum": 30}}]
        return AutonomyPlan.model_validate(plan), {"mode": "fixture"}


def sample(tmp_path, model, *, label_amount=True):
    left, right = tmp_path / "receipt.sqlite", tmp_path / "plant.sqlite"
    with closing(sqlite3.connect(left)) as db, db:
        db.execute("CREATE TABLE incoming (id TEXT PRIMARY KEY, supplier_code TEXT, corporate_code TEXT, amount INTEGER, status TEXT)")
        db.executemany("INSERT INTO incoming VALUES (?,?,?,?,?)", [
            ("r-01", "a-01", "g-01", 12, "OK"), ("r-02", "a-02", "g-01", 42, "HOLD"),
            ("r-03", "a-02", "g-01", 24, "OK"),
        ])
    with closing(sqlite3.connect(right)) as db, db:
        db.execute("CREATE TABLE sites (factory_code TEXT PRIMARY KEY, label TEXT)")
        db.executemany("INSERT INTO sites VALUES (?,?)", [("a-01", "private-receipt-canary"), ("a-02", "other plant")])
    notes = {"receipts": {"id": FieldObservation(semantic="receipt_identifier"),
                          "supplier_code": FieldObservation(semantic="factory_id", namespace="plant_id"),
                          "corporate_code": FieldObservation(semantic="supplier_group"),
                          "status": FieldObservation(semantic="receipt_status", codes={"OK": "accepted", "HOLD": "held"})},
             "plant": {"factory_code": FieldObservation(semantic="factory_id", namespace="plant_id"),
                       "label": FieldObservation(semantic="factory_label")}}
    if label_amount:
        notes["receipts"]["amount"] = FieldObservation(semantic="net_paid", unit="usd")
    sources = (Source(id="receipts", connector="sqlite", table="incoming", location=str(left)),
               Source(id="plant", connector="sqlite", table="sites", location=str(right)))
    actors = {"owner-key": Actor("owner", "requester", ("governance",)), "expert-key": Actor("specialist", "reviewer"),
              "approver-key": Actor("release", "approver"), "other-key": Actor("other", "requester", ("governance",))}
    refs = ("receipts", "plant")
    config = AutonomyConfig(organization="purchasing", notes=notes)
    return Settings(tmp_path / "state.sqlite", sources, (), actors, refs, "governance", model, autonomy=config)


REQUEST = {"requirement": "给每个收货记录提供供货主体分组、净额和工厂名称。", "dataset": "receipts_governed",
           "primary_key": "receipt_id", "automation": "fully_ai",
           "targets": [
               {"name": "receipt_id", "kind": "text", "description": "收货凭证", "semantic": "receipt_identifier"},
               {"name": "supplier_segment", "kind": "text", "description": "按已选口径归类"},
               {"name": "net_amount", "kind": "integer", "description": "美元净额", "unit": "usd", "semantic": "net_paid"},
               {"name": "factory_label", "kind": "text", "description": "工厂名称", "semantic": "factory_label"},
           ]}


def submit(client, **changes):
    result = client.post(ROOT, headers=OWNER, json={**REQUEST, **changes})
    assert result.status_code == 201, result.text
    return result.json()


def act(client, run, action, stage, *, reason="根据已核对的源系统字典修改。", headers=EXPERT, **changes):
    return client.post(f'{ROOT}/{run["id"]}/interventions', headers=headers, json={
        "action": action, "stage": stage, "revision": run["revision"],
        "definition_digest": run["optimization"]["definition_digest"], "reason": reason, **changes})


def approve(client, run, headers=APPROVER):
    return client.post(f'/v1/runs/{run["id"]}/decisions', headers=headers, json={
        "kind": "release", "decision": "approve", "version": run["version"]["id"],
        "content_digest": run["version"]["content_digest"], "purpose_ref": "governance", "note": "批准演练交付。"})


def read_rows(client, run):
    dataset, version = run["version"]["dataset"], run["version"]["id"]
    return client.get(f"/v1/datasets/{dataset}/versions/{version}/artifacts/data?purpose_ref=governance", headers=OWNER)


def test_evidence_first_compares_competing_assignments_without_unlocking_release(tmp_path):
    class InvestigatingModel(SyntheticModel):
        def autonomy(self, context, phase):
            self.calls.append(("plan", phase, context))
            assert "private-receipt-canary" not in str(context)
            assert context["governance"]["investigate_unverified_definitions"]
            correct = {"left": ref("receipts", "supplier_code"), "right": ref("plant", "factory_code")}
            decoy = {"left": ref("receipts", "billing_plant"), "right": ref("plant", "factory_code")}
            if phase == "review":
                assert any(item["different_entity_rows"] == item["both_matched_rows"] == 3
                           for item in context["competing_assignments"])
            return AutonomyPlan.model_validate({"root": "receipts", "associations": [correct if phase == "review" else decoy],
                                                "probes": [{"association": correct}]}), {"mode": "fixture"}

    model = InvestigatingModel(ambiguous=True)
    original = sample(tmp_path, model, label_amount=False)
    with closing(sqlite3.connect(original.sources[0].location)) as db, db:
        db.execute("ALTER TABLE incoming ADD COLUMN billing_plant TEXT")
        db.execute("UPDATE incoming SET billing_plant=CASE WHEN supplier_code='a-01' THEN 'a-02' ELSE 'a-01' END")
    settings = replace(original, autonomy=original.autonomy.model_copy(update={"evidence_first": True}))
    with TestClient(create_app(settings)) as client:
        run = submit(client)
        work = run["optimization"]
        assert [step[:2] for step in model.calls] == [("definition", "initial"), ("plan", "initial"), ("plan", "review")]
        assert work["investigation"]["decision"] == "ask_expert" and run["state"] == "needs_definition_review"
        assert work["plan_proposal"]["proposal"]["associations"][0]["left"]["field"] == "billing_plant"
        assert work["plan_proposal"]["reviewed"]["associations"][0]["left"]["field"] == "supplier_code"
        assert "active_plan" not in run and "version" not in run


def test_expert_direct_definition_unblocks_real_delivery_and_reuses_knowledge(tmp_path):
    model = SyntheticModel(ambiguous=True)
    client = TestClient(create_app(sample(tmp_path, model, label_amount=False)))
    first = submit(client)
    assert first["state"] == "needs_definition_review" and "version" not in first
    work = first["optimization"]
    assert len(work["definition"]["groups"]) == 2
    assert [issue["id"] for issue in first["pending"]] == ["variable:receipts.amount"]
    assert work["definition_checks"]["variable:receipts.amount"]["reported_confidence"] == 0.99
    assert all(call[0] != "plan" for call in model.calls)
    bypass = client.post(f'/v1/autonomy/runs/{first["id"]}/review', headers=EXPERT,
                         json={"revision": 1, "plan_digest": "0" * 64, "note": "历史入口不能确认新版本。"})
    assert bypass.status_code == 404
    assert act(client, first, "confirm", "semantics", confirmed=["variable:receipts.amount"]).status_code == 422

    variables = deepcopy(work["definition"]["variables"])
    amount = next(item for item in variables if item["name"] == "amount")
    amount.update(semantic="net_paid", meaning="退款后实际收到的美元净额", alternatives=[])
    denied = act(client, first, "edit", "semantics", changes={"variables": variables}, headers=OWNER)
    assert denied.status_code == 403
    revised = act(client, first, "edit", "semantics", changes={"variables": variables}).raise_for_status().json()
    assert revised["state"] == "awaiting_release", revised
    assert model.calls[-1][0] == "plan"
    assert model.calls[-1][2]["governance"]["definition"]["variables"][3]["meaning"] == "退款后实际收到的美元净额"
    assert read_rows(client, revised).status_code == 403
    assert approve(client, revised, EXPERT).status_code == 403
    released = approve(client, revised).raise_for_status().json()
    assert [row["net_amount"] for row in read_rows(client, released).raise_for_status().json()] == [12, 42, 24]
    assert client.post(f'/v1/runs/{released["id"]}/replay', headers=OWNER).raise_for_status().json()["matches"]
    assert client.get(f'{ROOT}/{released["id"]}', headers=OTHER).status_code == 404

    later = submit(client, requirement="按收货凭证输出已定义的供货信息和金额。")
    assert any(item["node"] == "variable:receipts.amount" and item["definition"]["meaning"] == amount["meaning"]
               for item in model.calls[-1][-1]["known_definitions"])
    checkpoint = client.get(f'{ROOT}/{first["id"]}/history', headers=EXPERT).raise_for_status().json()
    assert len(checkpoint["versions"]) == 2 and checkpoint["versions"][1]["change"]["attestation"]["actor"] == "specialist"
    assert checkpoint["versions"][1]["change"]["before_digest"] == work["definition_digest"]
    model.ambiguous = False
    reused = submit(client, requirement="复用采购领域已经定义的收货金额和分组。")
    assert reused["state"] == "awaiting_release"
    assert {item["key"] for item in reused["optimization"]["knowledge_reused"]} >= {
        released["optimization"]["knowledge"]["variable:receipts.amount"]["key"]}


def test_plain_language_group_revision_changes_approved_dataset_and_preserves_original(tmp_path):
    model = SyntheticModel()
    client = TestClient(create_app(sample(tmp_path, model)))
    first = submit(client)
    assert first["state"] == "awaiting_release", first
    first = approve(client, first).raise_for_status().json()
    assert [row["supplier_segment"] for row in read_rows(client, first).raise_for_status().json()] == ["g-01"] * 3
    revised = act(client, first, "instruct", "groups", reason="分组按实际供货工厂重新定义。").raise_for_status().json()
    assert revised["state"] == "needs_definition_review"
    assert revised["optimization"]["definition"]["variables"][3]["meaning"] == "net paid"
    assert revised["optimization"]["definition_proposal"]["proposal"]["variables"][3]["meaning"] == "不得影响的跨阶段伪修改"
    assert act(client, first, "instruct", "groups", reason="分组按实际供货工厂重新定义。").status_code == 409

    ready = act(client, revised, "confirm", "groups", confirmed=["group:supplier_segment"]).raise_for_status().json()
    assert ready["state"] == "awaiting_release", ready
    assert model.calls[-1][2]["governance"]["constraints"]["groups"] == "分组按实际供货工厂重新定义。"
    assert "supplier_segment" in ready["optimization"]["change"]["affected"]["mapping"]
    assert len(ready["optimization"]["catalog_impact"]["impacted_datasets"]) == 1
    assert first["id"] in ready["optimization"]["catalog_impact"]["affected_runs"]
    final = approve(client, ready).raise_for_status().json()
    assert [row["supplier_segment"] for row in read_rows(client, final).raise_for_status().json()] == ["a-01", "a-02", "a-02"]
    assert final["version"]["content_digest"] != first["version"]["content_digest"]
    assert client.post(f'/v1/runs/{first["id"]}/replay', headers=OWNER).raise_for_status().json()["matches"]


@pytest.mark.parametrize("mode,reason", [("confirmation", "automation_mode_requests_confirmation"),
                                         ("expert_led", "expert_definition_required"),
                                         ("hybrid", "key_variable_needs_review")])
def test_modes_stop_at_their_own_checkpoint(tmp_path, mode, reason):
    model = SyntheticModel()
    client = TestClient(create_app(sample(tmp_path, model)))
    first = submit(client, automation=mode)
    assert first["state"] == "needs_definition_review" and any(item["reason"] == reason for item in first["pending"])
    assert not any(call[0] == "plan" for call in model.calls)
    if mode == "expert_led":
        assert act(client, first, "confirm", "variables", confirmed=["definition:expert"]).status_code == 422
        edited = deepcopy(first["optimization"]["definition"]["variables"])
        edited[0]["meaning"] = "由仓储专业人员定义的收货事件唯一标识"
        ready = act(client, first, "edit", "variables", changes={"variables": edited}).raise_for_status().json()
    else:
        ids = [item["id"] for item in first["pending"] if item["stage"] == "variables"]
        ready = act(client, first, "confirm", "variables", confirmed=ids).raise_for_status().json()
    assert ready["state"] == "awaiting_release", ready


def test_plan_stage_edit_and_instruction_revalidate_then_clean_affected_rows(tmp_path):
    client = TestClient(create_app(sample(tmp_path, SyntheticModel())))
    draft = submit(client)
    association = deepcopy(draft["active_plan"]["associations"][0])
    association["right"]["field"] = "absent"
    broken = act(client, draft, "edit", "associations", changes={"associations": [association]}).raise_for_status().json()
    assert broken["state"] == "needs_mapping_review" and any(item["hard"] for item in broken["pending"])
    association["right"]["field"] = "factory_code"
    repaired = act(client, broken, "edit", "associations", changes={"associations": [association]}).raise_for_status().json()
    assert repaired["state"] == "awaiting_release"
    assert approve(client, draft).status_code == 409
    with_quality = act(client, repaired, "instruct", "quality", reason="检查净额上限 30 美元").raise_for_status().json()
    assert with_quality["state"] == "awaiting_release", with_quality
    assert with_quality["quality"]["accepted"] == 3
    rule = AutonomyPlan.model_validate(with_quality["active_plan"]).quality[0]
    assert with_quality["assessment"]["quality"][quality_key(rule)]["violations"] == 1
    cleaned = act(client, with_quality, "edit", "cleaning", changes={"enforce": [quality_key(rule)]}).raise_for_status().json()
    assert cleaned["quality"]["quarantined"] == 1
    final = approve(client, cleaned).raise_for_status().json()
    assert [row["receipt_id"] for row in read_rows(client, final).raise_for_status().json()] == ["r-01", "r-03"]


def test_governance_changes_invalidate_other_unapproved_runs(tmp_path):
    settings = sample(tmp_path, SyntheticModel())
    client = TestClient(create_app(settings))
    pending = submit(client)
    other = submit(client, requirement="核对收货行的美元净额和供货信息。")
    assert pending["state"] == other["state"] == "awaiting_release"
    definitions = deepcopy(other["optimization"]["definition"]["variables"])
    definitions[3]["meaning"] = "净额是扣除退款和贷项后的实收美元。"
    updated = act(client, other, "edit", "semantics", changes={"variables": definitions}).raise_for_status().json()
    assert pending["id"] in updated["optimization"]["catalog_impact"]["affected_runs"]
    assert approve(client, pending).status_code == 409
    assert approve(client, updated).status_code == 200
    stale = act(client, pending, "edit", "cleaning", changes={"enforce": []}).raise_for_status().json()
    assert stale["state"] == "needs_definition_review"
    assert any(issue["reason"] == "contradicts_verified_definition" for issue in stale["pending"])
    another_org = replace(settings, autonomy=settings.autonomy.model_copy(update={"organization": "other_org"}))
    assert TestClient(create_app(another_org)).get(f'{ROOT}/{updated["id"]}', headers=EXPERT).status_code == 404


def test_sensitive_field_policy_and_external_expert_text_remain_independent(tmp_path, monkeypatch):
    seeded = sample(tmp_path, SyntheticModel())
    config = seeded.autonomy.model_copy(update={"restricted_fields": (FieldRef(source="receipts", field="amount"),)})
    client = TestClient(create_app(replace(seeded, autonomy=config)))
    first = submit(client)
    assert first["state"] == "needs_definition_review" and first["pending"][0]["stage"] == "sensitivity"
    checked = act(client, first, "confirm", "sensitivity", confirmed=["variable:receipts.amount"]).raise_for_status().json()
    assert checked["state"] == "needs_mapping_review"
    assert any(item["hard"] and item["reason"] == "mapping_uses_restricted_field" for item in checked["pending"])
    assert "version" not in checked

    remote = ChatModel("https://nexus.example/v1", "dummy", "unused")
    permitted_sources = seeded.autonomy.model_copy(update={"external_model": True, "model_sources": seeded.default_sources})
    mocked = SyntheticModel()
    monkeypatch.setattr(remote, "define_semantics", mocked.define_semantics)
    monkeypatch.setattr(remote, "autonomy", mocked.autonomy)
    client = TestClient(create_app(replace(seeded, model=remote, autonomy=permitted_sources)))
    draft = submit(client)
    count = len(mocked.calls)
    forbidden = act(client, draft, "instruct", "groups", reason="分组按实际供货工厂重新定义。")
    assert forbidden.status_code == 403 and len(mocked.calls) == count
    assert not client.get(f'{ROOT}/{draft["id"]}', headers=EXPERT).json().get("successor_id")


def test_updated_deployment_policy_is_checked_at_approval_and_read(tmp_path):
    settings = sample(tmp_path, SyntheticModel())
    client = TestClient(create_app(settings))
    released = approve(client, submit(client)).raise_for_status().json()
    pending = submit(client)
    updated = settings.autonomy.model_copy(update={"restricted_fields": (FieldRef(source="receipts", field="amount"),)})
    client = TestClient(create_app(replace(settings, autonomy=updated)))
    assert approve(client, pending).status_code == 403
    assert read_rows(client, released).status_code == 403
    assert client.post(f'/v1/runs/{released["id"]}/replay', headers=OWNER).raise_for_status().json()["matches"]


def test_mapping_edit_respects_explicit_grouping_and_dataset_revalidation(tmp_path):
    client = TestClient(create_app(sample(tmp_path, SyntheticModel())))
    first = submit(client)
    mappings = deepcopy(first["active_plan"]["mappings"])
    group_mapping = next(item for item in mappings if item["target"] == "supplier_segment")
    group_mapping["inputs"] = [ref("receipts", "supplier_code")]
    response = act(client, first, "edit", "mappings", changes={"mappings": mappings})
    assert response.status_code == 422 and "分组" in response.json()["detail"]
    group_mapping["inputs"] = [ref("receipts", "corporate_code")]
    money = next(item for item in mappings if item["target"] == "net_amount")
    money["op"] = "cast"
    revised = act(client, first, "edit", "mappings", changes={"mappings": mappings}).raise_for_status().json()
    assert revised["state"] == "awaiting_release"
    assert revised["optimization"]["change"]["affected"]["mapping"] == ["net_amount"]
    broken = act(client, revised, "edit", "dataset", changes={"root": "plant"}).raise_for_status().json()
    assert broken["state"] == "needs_mapping_review" and "version" not in broken
    assert any(issue["hard"] for issue in broken["pending"])


def test_unregistered_database_uses_physical_profiles_and_stops_unknown_proposals(tmp_path):
    settings = sample(tmp_path, None, label_amount=False)

    class DatabaseModel:
        def define_semantics(self, context, phase):
            assert phase == "initial"
            fields = context["source_profiles"][0]
            assert fields["fields"]["id"]["primary_key"]
            source = fields["source"]
            return Definition.model_validate({"variables": [
                variable(source, "amount", "net_paid", "integer", unit="usd"),
                variable(source, "status", "receipt_status", "enum", codes={"OK": "accepted"})],
                "groups": [{"id": "stage", "label": "收货阶段", "basis": "状态代码可作为候选分组",
                            "fields": [ref(source, "status")]}]}), {"mode": "fixture"}

        def autonomy(self, *args):
            pytest.fail("An unresolved business interpretation must stop before mapping.")

    database = Database(id="incoming_db", connector="sqlite", location=settings.sources[0].location)
    client = TestClient(create_app(replace(settings, sources=(), default_sources=(), model=DatabaseModel(),
                                           autonomy=AutonomyConfig(organization="first_use", databases=(database,)))))
    run = submit(client, database_refs=["incoming_db"], source_refs=[])
    assert run["state"] == "needs_definition_review"
    assert run["request"]["source_refs"][0] != "receipts"
    assert len(run["optimization"]["definition_checks"]) == 3
    assert {item["reason"] for item in run["pending"]} == {"business_definition_unverified"}


def test_model_removing_existing_group_requires_attested_revision(tmp_path):
    client = TestClient(create_app(sample(tmp_path, SyntheticModel())))
    initial = approve(client, submit(client)).raise_for_status().json()
    draft = act(client, initial, "instruct", "groups", reason="取消交付分组").raise_for_status().json()
    assert draft["state"] == "needs_definition_review"
    assert any(item["id"] == "definition:removal" for item in draft["pending"])
    revised = act(client, draft, "confirm", "groups", confirmed=["definition:removal"]).raise_for_status().json()
    assert revised["state"] == "needs_mapping_review"
    assert "definition:removal" not in [item["id"] for item in revised["pending"]]
    assert initial["id"] in revised["optimization"]["catalog_impact"]["affected_runs"]


def test_intervention_compare_and_swap(tmp_path):
    settings = sample(tmp_path, SyntheticModel())
    app = create_app(settings)
    first = submit(TestClient(app))

    def update(reason):
        with TestClient(app) as client:
            return act(client, first, "edit", "cleaning", reason=reason, changes={"enforce": []}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(update, ["操作一", "操作二"]))
    assert sorted(codes) == [200, 409]


def test_grouping_operators_handle_boundaries_and_calendar():
    from nexus.autonomy_transform import transform_value

    base = {"target": "group", "inputs": [ref("receipts", "amount")], "op": "bucket",
            "params": {"boundaries": [10, 20], "labels": ["low", "medium", "high"]}}
    assert transform_value(base, [10], {"name": "group", "kind": "text"}) == "medium"
    assert transform_value(base, [20], {"name": "group", "kind": "text"}) == "high"
    period = {**base, "op": "period", "params": {"grain": "month"}}
    assert transform_value(period, ["2026-11-01T00:15:00+08:00"], {"name": "group", "kind": "text"}) == "2026-11"
