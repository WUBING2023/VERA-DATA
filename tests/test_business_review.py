"""Exercise the real workflow/routes with controlled model and business replies."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, create_app
from nexus.autonomy_contracts import AutonomyConfig
from nexus.business_contracts import BusinessReviewConfig, SourceConversationGrant
from nexus.autonomy_contracts import Association
from nexus.business_planning import (BusinessPlan, bounded_context, context_bytes, identity_proves,
                                     INPUT_ENVELOPE, recorded_minor_unit_factor, valid_quote)
from nexus.contracts import Source, SourceField
from nexus.model import ChatModel, ModelError
from nexus.store import Store


WORKFLOWS = "/v1/optimization/workflows"
PURPOSE = "operations"
OWNER = {"Authorization": "Bearer owner"}
WITNESS = {"Authorization": "Bearer witness"}
APPROVER = {"Authorization": "Bearer approver"}
REQUIREMENT = "逐条验收记录交付原始凭证 record_id 和实际发货地点 result，按现场扫描的发货单据票号核对。"
FOLLOW_UP = "复用现场扫描的发货单据票号，逐条给出验收凭证 record_id 及地点 warehouse_site。"
NOTES = {
    "receipts": "receipt_ref 是登记的验收原始凭证。scan_ticket 是现场扫描的发货单据票号。payer_code 是本单财务结算挂账代号。",
    "dispatches": "ticket 是货物的发货单据票号。site 是仓库实际发货地点。payer 是本单财务结算挂账代号。",
}
ORIGINAL = "receipt_ref,scan_ticket,payer_code\r\nA1,S2,P1\r\nA2,S1,P2\r\n".encode()


class CandidateFixture:
    """An explicit regression fixture. No model correctness is inferred from its outputs."""

    def __init__(self, faults=()):
        self.calls = []
        self.faults = faults

    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        self.calls.append(context)
        fault = self.faults[len(self.calls) - 1] if len(self.calls) <= len(self.faults) else None
        if fault == "json":
            raise ModelError("Injected broken JSON", code="model_json_syntax")
        assert "A1" not in str(context) and "S2" not in str(context)
        out = "warehouse_site" if "warehouse_site" in context["requirement"] else "result"
        noted = {item["source"]: item["text"] for item in context.get("source_replies", ())}
        variable_fields = (
            ("receipts", "receipt_ref", "receipt_identity", "receipt_identity", "登记的验收原始凭证"),
            ("receipts", "scan_ticket", "dispatch_ticket", "dispatch_ticket", "现场扫描的发货单据票号"),
            ("dispatches", "ticket", "dispatch_ticket", "dispatch_ticket", "货物的发货单据票号"),
            ("dispatches", "site", "dispatch_site", None, "仓库实际发货地点"),
        )
        fields = [{"source": source, "field": field, "semantic": semantic, "meaning": quote, "role": role,
                   "quote": quote if quote in noted.get(source, "") else None}
                  for source, field, semantic, role, quote in variable_fields]
        plan = {"root": "receipts", "primary_key": "record_id", "proposed_targets": [
            {"name": "record_id", "kind": "text", "description": "原始验收凭证", "semantic": "receipt_identity"},
            {"name": out, "kind": "text", "description": "实际发货地点", "semantic": "dispatch_site"}],
            "mappings": [{"target": "record_id", "op": "copy", "inputs": [
                {"source": "receipts", "field": "receipt_ref"}]},
                {"target": out, "op": "copy", "inputs": [
                    {"source": "dispatches", "field": "nonexistent" if fault == "field" else "site"}]}],
            "associations": [{"left": {"source": "receipts", "field": "scan_ticket"},
                              "right": {"source": "dispatches", "field": "ticket"}}]}
        if fault == "projection":
            plan["mappings"][0]["inputs"][0]["field"] = "scan_ticket"
        questions = [{"source": source, "audience": "fact", "fields": columns,
                      "question": question, "impact": "影响每笔验收要交付的实际发货地点。"}
                     for source, columns, question in (
                        ("receipts", ["receipt_ref", "scan_ticket"], "验收时会扫描哪种单据？原始验收凭证从哪里来？"),
                        ("dispatches", ["ticket", "site"], "如何在发货单上找到票号和实际发货地点？"))]
        return contract(plan=plan, fields=fields, questions=questions), {"mode": "controlled_model_fixture"}


class WrongBusinessRoleFixture(CandidateFixture):
    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        result, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        if not context.get("source_replies"):
            return result, receipt
        doc = result.model_dump(mode="json", by_alias=True)
        link = doc["plan"]["associations"][0]
        link["left"]["field"] = "payer_code"
        link["right"]["field"] = "payer"
        for source, field in (("receipts", "payer_code"), ("dispatches", "payer")):
            doc["fields"].append({"source": source, "field": field, "semantic": "payer", "role": "payer",
                                  "quote": "本单财务结算挂账代号", "meaning": "本单财务结算挂账代号"})
        return contract.model_validate(doc), receipt


class ReportedConflictFixture(CandidateFixture):
    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        result, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        if not context.get("source_replies"):
            result = result.model_copy(update={"unresolved": ("business_conflict",)})
        return result, receipt


class InvalidPlanWithBusinessConflict(CandidateFixture):
    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        result, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        return result.model_copy(update={"unresolved": ("business_conflict",)}), receipt


def deployment(path, model, *, csv=True):
    location = path / ("验收原始记录.csv" if csv else "receipts.sqlite")
    path.mkdir(parents=True, exist_ok=True)
    if csv:
        location.write_bytes(ORIGINAL)
        source = Source(id="receipts", connector="csv", location=str(location), fields={
            key: SourceField(path=(key,), type="text") for key in ("receipt_ref", "scan_ticket", "payer_code")})
    else:
        with closing(sqlite3.connect(location)) as db, db:
            db.execute("CREATE TABLE receipts(receipt_ref TEXT PRIMARY KEY, scan_ticket TEXT, payer_code TEXT)")
            db.executemany("INSERT INTO receipts VALUES(?,?,?)", (("A1", "S2", "P1"), ("A2", "S1", "P2")))
        source = Source(id="receipts", connector="sqlite", location=str(location), table="receipts")
    reference = path / "dispatches.sqlite"
    with closing(sqlite3.connect(reference)) as db, db:
        db.execute("CREATE TABLE dispatches(ticket TEXT PRIMARY KEY, site TEXT, payer TEXT UNIQUE)")
        db.executemany("INSERT INTO dispatches VALUES(?,?,?)", (("S1", "东仓", "P1"), ("S2", "西仓", "P2")))
    sources = (source, Source(id="dispatches", connector="sqlite", location=str(reference), table="dispatches"))
    grants = tuple(SourceConversationGrant(actor=actor, source=source_id, purpose=PURPOSE, authority=authority,
                                           original_file=original, fields=fields)
                   for actor, source_id, authority, original, fields in (
                       ("operator", "receipts", "steward", csv, ("receipt_ref", "scan_ticket", "payer_code")),
                       ("operator", "dispatches", "steward", False, ("ticket", "site", "payer")),
                       ("colleague", "receipts", "contributor", False, ("receipt_ref", "scan_ticket"))))
    actors = {"owner": Actor("owner", "requester", (PURPOSE,)),
              "witness": Actor("operator", "requester", (PURPOSE,)),
              "colleague": Actor("colleague", "requester", (PURPOSE,)),
              "approver": Actor("approver", "approver", (PURPOSE,)),
              "witness_approver": Actor("operator", "approver", (PURPOSE,))}
    config = AutonomyConfig(business_review=BusinessReviewConfig(grants=grants),
                            sql_plan_validation=True, proof_based_autonomy=True, bind_output_keys=True)
    return Settings(path / "state.sqlite", sources, (), actors, ("receipts", "dispatches"), PURPOSE, model,
                    autonomy=config)


def start(client, requirement=REQUIREMENT, name="shipment_output"):
    return client.post(WORKFLOWS, headers=OWNER, json={"requirement": requirement, "dataset": name,
                       "governance_mode": "expert", "source_refs": ["receipts", "dispatches"]}).raise_for_status().json()

def test_primary_projection_normalizes_only_lossless_casts_and_exact_duplicates():
    from types import SimpleNamespace

    from nexus.autonomy_contracts import AutonomyPlan, AutonomyRequest
    from nexus.business_planning import normalized_mappings
    from nexus.contracts import Snapshot

    def session(value):
        snapshot = Snapshot(source="registered", connector="sqlite", resource="audit",
            fields={"identity": SourceField(path=("identity",), type="integer")},
            records=[{"ref": "row:0", "data": {"identity": value}}])
        return SimpleNamespace(snapshots={"registered": snapshot}, standards={},
            request=AutonomyRequest(requirement="Project each record", targets=[
                {"name": "record_id", "kind": "integer", "description": "Original identity"}]))

    cast = {"target": "record_id", "op": "cast", "params": {"to": "integer"},
            "inputs": [{"source": "registered", "field": "identity"}]}
    plan = AutonomyPlan.model_validate({"mappings": [cast, {**cast, "confidence": 0.8}]})
    normalized, = normalized_mappings(plan, session(10)).mappings
    assert normalized.op == "copy" and not normalized.params
    requires_coercion, = normalized_mappings(plan, session("10")).mappings
    assert requires_coercion.op == "cast"


def test_authorized_facts_can_be_collected_before_the_first_model_request(tmp_path):
    model = CandidateFixture()
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        initial = client.post(WORKFLOWS, headers=OWNER, json={"requirement": REQUIREMENT,
            "dataset": "shipment_output", "governance_mode": "expert",
            "source_refs": ["receipts", "dispatches"], "business_facts_first": True}).raise_for_status().json()
        assert initial["state"] == "needs_definition_review" and not model.calls
        route = f"{WORKFLOWS}/{initial['id']}/business"
        assert client.post(route + "/resume", headers=OWNER, json={"revision": initial["revision"]}).status_code == 409
        cards = client.get(route, headers=WITNESS).raise_for_status().json()["cards"]
        assert {card["source"] for card in cards} == set(NOTES)
        assert client.get(route + f"/questions/{cards[0]['id']}/source", headers=APPROVER).status_code == 404
        for card in cards:
            current = client.get(route, headers=WITNESS).raise_for_status().json()
            answer = {"question": card["id"], "snapshot": card["snapshot"], "disposition": "answer",
                      "text": NOTES[card["source"]], "applicability": "this_source", "for_model": True}
            result = client.post(route + "/answers", headers=WITNESS,
                                 json={"revision": current["revision"], "answers": [answer]}).raise_for_status().json()
            assert result["collecting_facts"] and not model.calls
        collected = client.get(route, headers=OWNER).raise_for_status().json()
        assert collected["can_resume"] and collected["continuation"] == "paused"
        released = client.post(route + "/resume", headers=OWNER,
                               json={"revision": collected["revision"]}).raise_for_status().json()
        assert released["state"] == "awaiting_release", released["pending"]
        assert len(model.calls) == 1
        assert {item["source"] for item in model.calls[0]["source_replies"]} == set(NOTES)


def business_url(run):
    return f"{WORKFLOWS}/{run['id']}/business"


def draft_replies(cards):
    return [{"question": card["id"], "snapshot": card["snapshot"], "disposition": "answer",
             "text": NOTES[card["source"]], "applicability": "this_source", "for_model": True}
            for card in cards]


def approve(client, run, *, has_replies=True):
    version = run["version"]
    release = f"/v1/runs/{run['id']}/decisions"
    data = {"kind": "release", "decision": "approve", "version": version["id"],
            "purpose_ref": PURPOSE, "content_digest": version["content_digest"], "note": "独立核对合成记录。"}
    artifacts = f"/v1/datasets/{version['dataset']}/versions/{version['id']}/artifacts"
    assert client.get(artifacts + "/data", params={"purpose_ref": PURPOSE}, headers=OWNER).status_code == 403
    if has_replies:
        assert client.post(release, json=data, headers={"Authorization": "Bearer witness_approver"}).status_code == 403
    client.post(release, json=data, headers=APPROVER).raise_for_status()
    response = client.get(artifacts + "/data", params={"purpose_ref": PURPOSE}, headers=OWNER)
    replay = client.post(f"/v1/runs/{run['id']}/replay", headers=OWNER).raise_for_status().json()
    assert replay["matches"] and replay["model_calls"] == 0
    return response.raise_for_status().json()


def test_source_reply_continuation_and_next_dataset(tmp_path):
    model = CandidateFixture()
    settings = deployment(tmp_path, model)
    app = create_app(settings)
    with TestClient(app) as client:
        first = start(client)
        assert first["state"] == "needs_definition_review" and "version" not in first
        base = business_url(first)
        view = client.get(base, headers=WITNESS).raise_for_status().json()
        receipt = next(item for item in view["cards"] if item["source"] == "receipts")
        path = base + "/questions/" + receipt["id"]
        assert client.get(path + "/source", headers=APPROVER).status_code == 404
        assert client.get(path + "/original", headers={"Authorization": "Bearer colleague"}).status_code == 403
        original = client.get(path + "/source", params={"original": True}, headers=WITNESS).raise_for_status().json()
        assert original["rows"][0] == {"line": 2, "cells": ["A1", "S2", "P1"], "record": "row:0"}
        assert original["focus"] == ["receipt_ref", "scan_ticket"]
        assert original["original"]["sha256"] == sha256(ORIGINAL).hexdigest()
        receipt_source = tmp_path / "验收原始记录.csv"
        receipt_source.write_bytes(ORIGINAL.replace(b"A1", b"B1"))
        assert client.get(path + "/original", headers=WITNESS).raise_for_status().content == ORIGINAL
        position = client.get(path + "/source", params={"record": "row:0"}, headers=WITNESS).raise_for_status().json()
        assert position["selected"] == "row:0" and position["snapshot"] == receipt["snapshot"]
        assert position["rows"][0]["cells"][1] == "A1"  # columns are sorted in the frozen snapshot
        replies = draft_replies(view["cards"])
        replies[0]["record"] = "row:0" if view["cards"][0]["source"] == "receipts" else "rowid:1"
        updated = client.post(base + "/answers", headers=WITNESS,
                              json={"revision": view["revision"], "answers": replies}).raise_for_status().json()
        assert updated["state"] == "awaiting_release"
        run = client.get(f"{WORKFLOWS}/{first['id']}", headers=OWNER).raise_for_status().json()
        assert run["optimization"]["sql_validation"]["shadow"]["status"] == "matched"
        assert approve(client, run) == [{"record_id": "A1", "result": "西仓"}, {"record_id": "A2", "result": "东仓"}]
        saved = Store(settings.state).get(first["id"])
        assert saved["optimization"]["business_review"]["answers"][0]["positions"]
    # A new client and task, using the new file contents under the same catalog definitions.
    with TestClient(create_app(settings)) as client:
        result = start(client, FOLLOW_UP, "new_shipment_output")
        assert result["state"] == "awaiting_release"
        assert len(result["optimization"]["knowledge_reused"]) == 4
        next_rows = approve(client, result, has_replies=False)
        assert next_rows == [{"record_id": "B1", "warehouse_site": "西仓"},
                             {"record_id": "A2", "warehouse_site": "东仓"}]
        with closing(sqlite3.connect(tmp_path / "dispatches.sqlite")) as db, db:
            db.execute("ALTER TABLE dispatches RENAME COLUMN site TO revised_site")
        changed = start(client, FOLLOW_UP, "after_schema_change")
        assert changed["state"] == "needs_mapping_review" and "version" not in changed
        event = Store(settings.state).get(changed["id"])["observations"]["dispatches"]
        assert event["schema_changed"] and len(event["impacted_datasets"]) == 2


@pytest.mark.parametrize("fault, expected", [("json", "model_json_syntax"), ("field", "unknown_column"),
                                              ("projection", "source_record_projection_conflict")])
def test_bounded_technical_repair_before_business_questions(tmp_path, fault, expected):
    model = CandidateFixture((fault,))
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        current = start(client)
    stored = Store(settings.state).get(current["id"])
    attempts = stored["optimization"]["business_review"]["rounds"][0]["attempts"]
    assert len(attempts) == len(model.calls) == 2
    assert expected in [item["code"] for item in attempts[0]["issues"]]
    assert attempts[1]["issues"] == []
    assert model.calls[1]["repair_errors"]
    assert not model.calls[1].get("source_replies")
    assert current["state"] == "needs_definition_review"


def test_unsolved_technical_error_creates_no_field_question_and_does_not_release(tmp_path):
    model = CandidateFixture(("projection", "projection"))
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        current = start(client)
        view = client.get(business_url(current), headers=OWNER).raise_for_status().json()
    assert current["state"] == "needs_mapping_review" and "version" not in current
    assert view["cards"] == [] and len(model.calls) == 2
    assert {"code": "source_record_projection_conflict"} in view["issues"]


def test_nontransferable_reply_is_saved_and_stays_pending(tmp_path):
    model = CandidateFixture()
    config = deployment(tmp_path, model)
    with TestClient(create_app(config)) as client:
        run = start(client)
        endpoint = business_url(run)
        card = client.get(endpoint, headers=WITNESS).raise_for_status().json()["cards"][0]
        reply = {"question": card["id"], "snapshot": card["snapshot"], "disposition": "varies",
                 "text": "夜班从更换扫描仪以后用不同单据。", "applicability": "limited",
                 "scope": "仅适用于仓库夜班", "exceptions": "安装期间还有旧单据。", "for_model": True}
        response = client.post(endpoint + "/answers", headers=WITNESS,
                               json={"revision": run["revision"], "answers": [reply]}).raise_for_status().json()
        assert response["state"] == "needs_definition_review" and len(model.calls) == 1
        dr = response["answers"][0]
        assert dr["disposition"] == "varies" and dr["scope"] == reply["scope"]
        assert client.post(endpoint + "/answers", headers=WITNESS,
                           json={"revision": run["revision"], "answers": [reply]}).status_code == 409


def test_full_coverage_finance_match_cannot_replace_requested_warehouse_match(tmp_path):
    model = WrongBusinessRoleFixture()
    settings = deployment(tmp_path, model)
    with TestClient(create_app(settings)) as client:
        first = start(client)
        base = business_url(first)
        view = client.get(base, headers=WITNESS).raise_for_status().json()
        replies = draft_replies(view["cards"])
        for item, card in zip(replies, view["cards"], strict=True):
            item["related_fields"] = ["payer_code" if card["source"] == "receipts" else "payer"]
        updated = client.post(base + "/answers", headers=WITNESS,
                              json={"revision": view["revision"], "answers": replies}).raise_for_status().json()
        assert updated["state"] in {"needs_definition_review", "needs_mapping_review"}
    saved = Store(settings.state).get(first["id"])
    relation, = saved["assessment"]["associations"].values()
    assert relation["matches"] == relation["left_records"] == 2 and relation["alternatives"]
    assert "variable:receipts.payer_code" in saved["optimization"]["attestations"]
    assert not saved.get("approved_plan") and not saved.get("release")


def test_model_reported_business_conflict_keeps_source_cards_and_continues(tmp_path):
    settings = deployment(tmp_path, ReportedConflictFixture())
    with TestClient(create_app(settings)) as client:
        first = start(client)
        view = client.get(business_url(first), headers=WITNESS).raise_for_status().json()
        assert first["state"] == "needs_definition_review" and first["active_plan"] and len(view["cards"]) == 2
        updated = client.post(business_url(first) + "/answers", headers=WITNESS, json={
            "revision": first["revision"], "answers": draft_replies(view["cards"])}).raise_for_status().json()
        assert updated["state"] == "awaiting_release"


def test_invalid_plan_remains_technical_even_when_reported_as_business_conflict(tmp_path):
    settings = deployment(tmp_path, InvalidPlanWithBusinessConflict(("field", "field")), csv=False)
    with TestClient(create_app(settings)) as client:
        run = start(client)
        assert run["state"] == "needs_mapping_review" and "version" not in run
        assert any(item["reason"] == "unknown_column" for item in run["pending"])
        view = client.get(business_url(run), headers=WITNESS).raise_for_status().json()
        assert view["cards"] and any(item["open"] for item in view["cards"])


@pytest.mark.parametrize("fields_only", [False, True])
def test_saved_replies_resume_after_service_restart_without_resubmission(tmp_path, fields_only):
    settings = deployment(tmp_path, CandidateFixture((None, "json", "json")))
    with TestClient(create_app(settings)) as client:
        run = start(client)
        route = business_url(run)
        view = client.get(route, headers=WITNESS).raise_for_status().json()
        paused = client.post(route + "/answers", headers=WITNESS, json={
            "revision": run["revision"], "answers": draft_replies(view["cards"])}).raise_for_status().json()
        assert paused["continuation"] == "paused" and len(paused["answers"]) == 2
        assert "version" not in client.get(f"{WORKFLOWS}/{run['id']}", headers=OWNER).raise_for_status().json()
    class FixedFieldFixture(CandidateFixture):
        def complete(self, context, prompt, schema_key, contract, *, max_tokens):
            assert schema_key == "field_interpretation_schema"
            assert context["previous_plan"] and context["required_fields"]
            complete, receipt = super().complete(context, prompt, schema_key, BusinessPlan, max_tokens=max_tokens)
            return contract(fields=complete.fields), receipt

    after_restart = FixedFieldFixture() if fields_only else CandidateFixture()
    with TestClient(create_app(replace(settings, model=after_restart))) as client:
        released_draft = client.post(route + "/resume", headers=OWNER, json={
            "revision": paused["revision"], "interpret_existing": fields_only}).raise_for_status().json()
        assert released_draft["state"] == "awaiting_release" and len(after_restart.calls) == 1
        assert len(after_restart.calls[0]["source_replies"]) == 2
        if fields_only:
            assert released_draft["plan_digest"] == run["plan_digest"]
        assert approve(client, released_draft) == [{"record_id": "A1", "result": "西仓"},
                                                  {"record_id": "A2", "result": "东仓"}]


@pytest.mark.parametrize("checkpoint", ["during_model", "after_model"])
def test_bounded_restart_uses_saved_answers_and_resumes_the_same_task(tmp_path, monkeypatch, checkpoint):
    import nexus.business_planning as planning

    class Interrupted(CandidateFixture):
        def complete(self, *args, **kwargs):
            if checkpoint == "during_model" and len(self.calls) == 1:
                raise RuntimeError("interrupt after reserving an authorized model request")
            return super().complete(*args, **kwargs)

    model = Interrupted()
    settings = deployment(tmp_path, model)
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        first = start(client)
        route = business_url(first)
        # Reading the questions after reopening relies on the existing persisted answer state.
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        view = client.get(route, headers=WITNESS).raise_for_status().json()
        bind = planning.bind_candidate
        if checkpoint == "after_model":
            def interrupted(*args):
                raise RuntimeError("interrupt while applying the saved candidate")
            monkeypatch.setattr(planning, "bind_candidate", interrupted)
        response = client.post(route + "/answers", headers=WITNESS, json={
            "revision": view["revision"], "answers": draft_replies(view["cards"])})
        assert response.status_code == 500
        monkeypatch.setattr(planning, "bind_candidate", bind)
    store = Store(settings.state)
    record = store.get(first["id"])
    review = record["optimization"]["business_review"]
    saved_answers = review["answers"]
    assert len(saved_answers) == 2 and "version" not in record
    details = review["rounds"][-1]["attempts"][-1]
    assert details["status"] == ("response_saved" if checkpoint == "after_model" else "reserved")
    review["started"] = datetime(2020, 1, 1, tzinfo=timezone.utc).isoformat()
    expired = store.save(record)
    recovered = CandidateFixture()
    with TestClient(create_app(replace(settings, model=recovered))) as client:
        visible = client.get(route, headers=OWNER).raise_for_status().json()
        assert visible["continuation"] == "paused" and visible["can_resume"]
        draft = client.post(route + "/resume", headers=OWNER,
                            json={"revision": expired["revision"]}).raise_for_status().json()
        assert draft["state"] == "awaiting_release" and draft["id"] == first["id"]
        assert len(recovered.calls) == (0 if checkpoint == "after_model" else 1)
        assert store.get(first["id"])["optimization"]["business_review"]["answers"] == saved_answers
        assert len(approve(client, draft)) == 2
        assert client.post(route + "/resume", headers=OWNER, json={"revision": draft["revision"]}).status_code == 409
        assert len(store.versions()) == 1


def test_revoked_contributor_cannot_block_or_supply_a_pending_continuation(tmp_path):
    colleague = {"Authorization": "Bearer colleague"}
    pending = CandidateFixture((None, "json", "json"))
    settings = deployment(tmp_path, pending)
    with TestClient(create_app(settings)) as client:
        opened = start(client)
        route = business_url(opened)
        view = client.get(route, headers=WITNESS).raise_for_status().json()
        submitted = client.post(route + "/answers", headers=WITNESS, json={
            "revision": view["revision"], "answers": draft_replies(view["cards"])},
        ).raise_for_status().json()
        assert submitted["continuation"] == "paused"
        conflicting = client.get(route, headers=colleague).raise_for_status().json()
        card, = conflicting["cards"]
        answer = {"question": card["id"], "snapshot": card["snapshot"], "disposition": "answer",
                  "text": "现场扫描其实记录的是完全不同的历史单据。", "for_model": True}
        blocked = client.post(route + "/answers", headers=colleague,
                              json={"revision": conflicting["revision"], "answers": [answer]}).raise_for_status().json()
        assert blocked["state"] == "needs_definition_review" and len(pending.calls) == 3

    grants = tuple(item for item in settings.autonomy.business_review.grants if item.actor != "colleague")
    config = settings.autonomy.model_copy(update={"business_review":
        settings.autonomy.business_review.model_copy(update={"grants": grants})})
    recovered = CandidateFixture()
    with TestClient(create_app(replace(settings, model=recovered, autonomy=config))) as client:
        visible = client.get(route, headers=OWNER).raise_for_status().json()
        draft = client.post(route + "/resume", headers=OWNER,
                            json={"revision": visible["revision"]}).raise_for_status().json()
        assert draft["state"] == "awaiting_release"
        assert len(recovered.calls[0]["source_replies"]) == 2
        assert all("完全不同" not in item["text"] for item in recovered.calls[0]["source_replies"])
        assert len(approve(client, draft)) == 2


def test_budget_cannot_be_reset_by_retrying_a_paused_workflow(tmp_path):
    model = CandidateFixture(("json",) * 3)
    settings = deployment(tmp_path, model)
    config = settings.autonomy.business_review.model_copy(update={"max_model_calls": 2})
    with TestClient(create_app(replace(settings, autonomy=settings.autonomy.model_copy(update={"business_review": config})))) as client:
        first = start(client)
        assert len(model.calls) == 2
        final = client.post(business_url(first) + "/resume", headers=OWNER,
                           json={"revision": first["revision"]}).raise_for_status().json()
        assert final["pending"][0]["reason"] == "workflow_model_budget_exhausted" and len(model.calls) == 2


def test_compatibility_only_lifts_recognized_metadata_and_matches_whole_quote():
    recovered = BusinessPlan.model_validate({"plan": {"grain": "source_record", "schema": [
        {"source": "s1", "field": "scan_ref", "semantic": "receipt", "meaning": "测量凭证", "confidence": 0.98}]}})
    assert recovered.grain == "source_record" and recovered.fields[0].field == "scan_ref"
    assert not recovered.plan.understanding and "schema" not in BusinessPlan.model_json_schema()["$defs"]["AutonomyPlan"]["properties"]
    assert valid_quote("scan_ref", "scan_ref 是每次测量的原始凭证。", {
        "fields": ["scan_ref", "other_ref"], "text": "scan_ref 是每次测量的原始凭证。other_ref 是稍后复印的号码。"})
    assert not valid_quote("other_ref", "scan_ref 是每次测量的原始凭证。", {
        "fields": ["scan_ref", "other_ref"], "text": "scan_ref 是每次测量的原始凭证。other_ref 是稍后复印的号码。"})


def test_multi_source_plan_requires_each_valid_measured_link():
    from nexus.business_planning import bind_measured_choices, competing_lookup_plan

    def relation(other):
        return Association.model_validate({"left": {"source": "receipts", "field": other + "_id"},
                                           "right": {"source": other, "field": "key"}})

    site, checks = relation("site"), relation("checks")
    options = {"r1": (site, 4, 4), "r2": (checks, 4, 4)}
    plan = BusinessPlan.model_validate({"plan": {"root": "receipts"}, "relationship_candidates": ["r1", "r2"]})
    bound, issues = bind_measured_choices(plan, options, {})
    assert not issues and bound.plan.associations == (site, checks)
    assert competing_lookup_plan(plan, options) is None
    alternate = site.model_copy(update={"left": site.left.model_copy(update={"field": "older_label"})})
    choices = competing_lookup_plan(bound, {"r1": options["r1"], "r2": (alternate, 4, 4)})
    assert choices is not None and not choices.plan.associations and choices.plan.mappings == bound.plan.mappings
    assert bind_measured_choices(plan, {"r1": options["r1"]}, {})[1]
    conflicting = plan.model_copy(update={"plan": plan.plan.model_copy(update={"associations": (site,)})})
    assert bind_measured_choices(conflicting, options, {})[1]


def test_verified_composite_selection_folds_only_identical_split_edges():
    from nexus.business_planning import bind_measured_choices

    left = {"source": "shipments", "field": "packed"}
    right = {"source": "directory", "field": "facility"}
    parts = tuple({"op": "split", "separator": "/", "index": index, "parts": 2} for index in range(2))
    composite = Association.model_validate({"left": left, "right": right, "pairs": [{"left": "packed", "right": "dock"}],
        "key_preparation": [{"pair": index, "left": value} for index, value in enumerate(parts)]})
    inputs = {"relationship_candidate": "r1", "plan": {"root": "shipments", "associations": [
        {"left": left, "right": {**right, "field": field}, "key_preparation": [{"pair": 0, "left": transform}]}
        for field, transform in zip(("facility", "dock"), parts, strict=True)]}}
    options = {"r1": (composite, 4, 4)}
    audit = {}
    bound, issues = bind_measured_choices(BusinessPlan.model_validate(inputs), options, audit)
    assert not issues and bound.plan.associations == (composite,)
    assert audit["composite_representation_repair"]["components"] == 2
    inputs["plan"]["associations"][1]["key_preparation"][0]["left"] = parts[0]
    assert bind_measured_choices(BusinessPlan.model_validate(inputs), options, {})[1]


def test_split_key_binds_independent_quoted_component_meanings_in_order():
    from nexus.business_planning import witnessed_split_statement

    plan = Association.model_validate({"left": {"source": "scans", "field": "packed"},
        "right": {"source": "registry", "field": "site"}, "pairs": [{"left": "packed", "right": "ticket"}],
        "key_preparation": [{"pair": index, "left": {"op": "split", "parts": 2, "separator": "/", "index": index}}
                            for index in (0, 1)]})
    facts = {"scans.packed": {"parts": ["site_code", "work_order"], "separator": "/",
                             "quote": "斜杠 / 左边是现场真实厂区代码，右边是该厂区内的工单号"},
             "registry.site": {"role": "packed_relation", "quote": "现场真实厂区代码"},
             "registry.ticket": {"role": "packed_relation", "quote": "该厂区内的工单号"}}
    assert identity_proves(plan, facts)
    assert not identity_proves(plan, {**facts, "registry.site": facts["registry.ticket"], "registry.ticket": facts["registry.site"]})
    assert not identity_proves(plan, {**facts, "registry.site": {
        "role": "packed_relation", "quote": "包含现场真实厂区代码和该厂区内的工单号"}})
    draft = plan.model_dump()
    for item in draft["key_preparation"]:
        item["right"] = {"op": "trim"}
    padded = Association.model_validate(draft)
    assert identity_proves(padded, facts)
    assert not identity_proves(padded, {**facts, "registry.ticket": facts["registry.site"]})
    text = "packed 来自两段式记录，斜杠 / 左边是现场真实厂区代码，右边是该厂区内的工单号"
    reply = {"text": text, "fields": ["packed"], "audience": "fact", "applicability": "this_source", "authority": "steward"}
    recovered = witnessed_split_statement("packed", reply, "/")
    assert recovered == text and not witnessed_split_statement("packed", {**reply, "authority": "contributor"}, "/")
    partial = {**facts, "scans.packed": {"quote": "packed 来自两段式记录", "split_statement": recovered}}
    assert identity_proves(padded, partial)
    assert not identity_proves(padded, {**partial, "registry.ticket": facts["registry.site"]})


def test_signed_current_document_identifier_requires_matching_document_class():
    from types import SimpleNamespace

    from nexus.business_planning import same_stated_identifier

    plan = Association.model_validate({"left": {"source": "events", "field": "shown"},
        "right": {"source": "registry", "field": "directory_id"}})
    request = SimpleNamespace(requirement="查找本次提交工单对应的作业区域。")
    witness = {"authority": "steward", "applicability": "this_source", "audience": "fact"}
    left = "shown 是本次提交工单上的编号"
    right = "directory_id 是每张工单签发时登记的工单编号"
    roles = {"events.shown": {"full_statement": left}}

    def proofs(registry, **authority):
        return {"variable:events.shown": {"business": {**witness, "statement": left}},
                "variable:registry.directory_id": {"business": {**witness, "statement": registry, **authority}}}

    assert same_stated_identifier(plan, request, roles, proofs(right))
    assert not same_stated_identifier(plan, request, roles, proofs(right.replace("工单", "收据")))
    assert not same_stated_identifier(plan, request, roles, proofs(right, authority="contributor"))
    assert not same_stated_identifier(plan, SimpleNamespace(requirement="查找上次提交工单对应的作业区域。"),
                                      roles, proofs(right))


def test_paid_units_need_an_explicit_unambiguous_minor_unit_ratio():
    assert recorded_minor_unit_factor("以当地最小单位记账，一百个最小单位等于一个当地货币元。") == 100
    assert recorded_minor_unit_factor("The valid ledger uses 100 cents per one local currency unit") == 100
    assert recorded_minor_unit_factor("有 100 条记录，最小单位待登记。") is None
    assert recorded_minor_unit_factor("一百个最小单位等于一个当地货币元。十个最小单位等于一个当地货币元。") is None


def test_model_response_diagnostics_redact_input_and_classify_truncation(monkeypatch):
    url = "http://127.0.0.1/v1/chat/completions"
    request = httpx.Request("POST", url)
    model = ChatModel("http://127.0.0.1/v1", "fixture", "local-fixture")
    for code, stop, content in [
        ("model_output_truncated", "length", "{"),
        ("model_json_syntax", "stop", "{"),
        ("model_contract_invalid", "stop", '{"plan":"do-not-log-this"}'),
    ]:
        monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(200, request=request,
            json={"choices": [{"finish_reason": stop, "message": {"content": content}}]}))
        with pytest.raises(ModelError) as error:
            model.complete({}, "check", "schema", BusinessPlan)
        assert error.value.code == code
        assert "do-not-log-this" not in str(error.value.details)


def test_context_size_preserves_requirement_and_physical_field_names():
    fields = {f"column_{index}": {"type": "text", "description": "x" * 180, "distinct_count": 5}
              for index in range(45)}
    context = {"requirement": REQUIREMENT, "sources": {"inventory": {"fields": fields, "primary_key": ["column_0"]}}}
    assert context_bytes(context) > INPUT_ENVELOPE
    trimmed = bounded_context(context)
    assert trimmed["requirement"] == REQUIREMENT and context_bytes(trimmed) <= INPUT_ENVELOPE
    assert trimmed["sources"]["inventory"]["fields"].keys() == fields.keys()
