"""Exercise measured link repair through the normal workflow and approval routes."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from nexus.api import create_app
from nexus.autonomy_contracts import Association
from nexus.business_planning import identity_proves, recorded_minor_unit_factor, relationship_time_scope, role_applicable_to_task
from nexus.business_projection_repair import SCHEMA_KEY, resolve_field_addresses
from nexus.store import Store
from test_business_review import (CandidateFixture, NOTES, WITNESS, approve, business_url, deployment,
                                  draft_replies, start)


class RepairFixture(CandidateFixture):
    def __init__(self, *, initial_link, response_field="scan_ticket", unavailable=False, unknown=False):
        super().__init__()
        self.initial_link = initial_link
        self.response_field = response_field
        self.unavailable = unavailable
        self.unknown = unknown
        self.repair_calls = []

    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        result, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        document = result.model_dump(mode="json", by_alias=True)
        link = document["plan"]["associations"][0]
        link["left"]["field"], link["right"]["field"] = self.initial_link
        if self.unavailable:
            document["unresolved"] = ["missing_source"]
        return contract.model_validate(document), receipt

    def complete_tool(self, context, prompt, schema_key, contract, *, max_tokens):
        assert schema_key == SCHEMA_KEY
        self.repair_calls.append(context)
        assert not any(value in str(context) for value in ("A1", "S2", "东仓"))
        options = context["relationship_candidates"]
        assert len(options) == 2
        choices = [(key, item) for key, item in options.items() if item["left"][1] == self.response_field]
        key, choice = choices[0]
        assert choice["covered_records"] == 2 and set(choice["different_assignments"].values()) == {2}
        fields = {}
        if context.get("source_replies"):
            field_meanings = {
                "receipts.receipt_ref": ("receipt_identity", "登记的验收原始凭证", None),
                "receipts.scan_ticket": ("dispatch_ticket", "现场扫描的发货单据票号", "dispatch_ticket"),
                "dispatches.ticket": ("dispatch_ticket", "货物的发货单据票号", "dispatch_ticket"),
                "receipts.payer_code": ("payer", "本单财务结算挂账代号", "payer"),
                "dispatches.payer": ("payer", "本单财务结算挂账代号", "payer"),
                "dispatches.site": ("dispatch_site", "仓库实际发货地点", None),
            }
            alias = {"receipts.receipt_ref": "record_id", "receipts.scan_ticket": "scan_ticket",
                     "dispatches.site": "result"}
            fields = {alias.get(name, name): {"semantic": semantic, "meaning": quote, "quote": quote, "role": role}
                      for name, (semantic, quote, role) in field_meanings.items()}
        return contract(relationship_candidate="outside_offer" if self.unknown else key, fields=fields), {
            "mode": "controlled_tool_fixture"}


def answer_cards(client, first, *, notes=None):
    route = business_url(first)
    view = client.get(route, headers=WITNESS).raise_for_status().json()
    answers = draft_replies(view["cards"])
    for item, card in zip(answers, view["cards"], strict=True):
        item["related_fields"] = (["receipt_ref", "scan_ticket", "payer_code"] if card["source"] == "receipts"
                                  else ["ticket", "site", "payer"])
        if notes and card["source"] in notes:
            item["text"] = notes[card["source"]]
    return client.post(route + "/answers", headers=WITNESS,
                       json={"revision": view["revision"], "answers": answers}).raise_for_status().json()


@pytest.mark.parametrize("before", [("receipt_ref", "ticket"), ("payer_code", "payer")])
def test_link_repair_keeps_projection_and_independent_approval(tmp_path, monkeypatch, before):
    monkeypatch.setenv("NEXUS_PI_RUNTIME", "1")
    model = RepairFixture(initial_link=before)
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        first = start(client)
        assert first["state"] == "needs_definition_review" and "version" not in first
        assert any(hint[2] == [["scan_ticket", "ticket"]] for hint in model.calls[0]["exact_candidates"]["measurements"])
        assert any(hint["definition"]["left"] == {"source": "receipts", "field": "scan_ticket"}
                   for hint in model.calls[0]["measured_relationships"].values())
        assert len(model.calls[0]["exact_candidates"]["measurements"]) == len({
            repr(item[:3]) for item in model.calls[0]["exact_candidates"]["measurements"]})
        store = Store(settings.state)
        previous = store.get(first["id"])["active_plan"]
        answered = answer_cards(client, first)
        assert answered["state"] == "awaiting_release", answered
        run = store.get(first["id"])
        fixed = run["active_plan"]
        for key in ("root", "primary_key", "mappings", "proposed_targets", "quality"):
            assert fixed[key] == previous[key]
        assert fixed["associations"][0]["left"]["field"] == "scan_ticket"
        binding = run["optimization"]["business_review"]["rounds"][-1]["attempts"][0]["repair"]["field_rebindings"]
        assert binding["record_id"] == "receipts.receipt_ref" and binding["scan_ticket"] == "receipts.scan_ticket"
        assert len(model.calls) == 1
        assert len(model.repair_calls) == (2 if before[0] == "receipt_ref" else 1)
        assert approve(client, run) == [{"record_id": "A1", "result": "西仓"}, {"record_id": "A2", "result": "东仓"}]


def test_competing_wrong_key_stays_blocked_despite_full_coverage(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_PI_RUNTIME", "1")
    model = RepairFixture(initial_link=("payer_code", "payer"), response_field="payer_code")
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        first = start(client)
        result = answer_cards(client, first)
        assert result["state"] == "needs_mapping_review" and "version" not in result
        assert len(model.repair_calls) == 1
        saved = Store(settings.state).get(first["id"])
        assert any(item["reason"] == "competing_row_assignments" for item in saved["pending"])


@pytest.mark.parametrize("missing", [False, True])
def test_unoffered_link_and_missing_source_have_no_repaired_release(tmp_path, monkeypatch, missing):
    monkeypatch.setenv("NEXUS_PI_RUNTIME", "1")
    model = RepairFixture(initial_link=("receipt_ref", "ticket"), unavailable=missing, unknown=not missing)
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        result = start(client)
        assert result["state"] == "needs_mapping_review" and "version" not in result
        assert len(model.repair_calls) == (0 if missing else 1)


def test_field_names_and_output_aliases_never_guess_a_source():
    addresses = {"left.ticket", "right.ticket", "right.place"}
    copies = {"result": "right.place"}
    fields, rebound, issues = resolve_field_addresses({"result": "meaning"}, addresses, copies)
    assert fields == {"right.place": "meaning"} and rebound == copies and not issues
    assert resolve_field_addresses({"ticket": "meaning"}, addresses, copies)[2][0]["code"] == "ambiguous_or_unknown_repair_field"
    assert resolve_field_addresses({"result": "one", "right.place": "two"}, addresses, copies)[2][0]["code"] == "duplicate_repair_field_address"


def test_signed_previous_role_does_not_certify_current_or_unqualified_pairing():
    link = Association.model_validate({"left": {"source": "events", "field": "q_lane"},
                                      "right": {"source": "directory", "field": "lookup"}})
    roles = {"events.q_lane": {"semantic": "registration", "role": "registration", "quote": "登记凭证上的唯一编号",
                               "full_statement": "q_lane 是上一次使用的历史登记凭证上的唯一编号"},
             "directory.lookup": {"semantic": "registration", "role": "registration", "quote": "登记凭证上的唯一编号"}}
    assert identity_proves(link, roles)
    assert not role_applicable_to_task(link, SimpleNamespace(requirement="输出每次记录，按登记凭证上的唯一编号关联"), roles)
    assert role_applicable_to_task(link, SimpleNamespace(requirement="按历史登记凭证上的唯一编号关联"), roles)
    assert relationship_time_scope("使用本次登记凭证，不使用历史登记凭证") == {"current"}


class WrongCopyFixture(CandidateFixture):
    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        result, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        draft = result.model_dump(mode="json", by_alias=True)
        draft["plan"]["mappings"][1]["inputs"][0]["field"] = "ticket"
        draft["plan"]["proposed_targets"][1]["semantic"] = "dispatch_ticket"
        return contract.model_validate(draft), receipt


@pytest.mark.parametrize("competing", [False, True])
def test_exact_relationship_does_not_certify_a_wrong_copied_column(tmp_path, competing):
    model = WrongCopyFixture()
    settings = deployment(tmp_path, model, csv=False)
    notes = {"dispatches": ("ticket 是货物的发货单据票号。site 是仓库实际发货地点。"
                            "payer 是财务凭证登记的实际发货地点。")} if competing else None
    with TestClient(create_app(settings)) as client:
        first = start(client)
        assert "version" not in first
        answered = answer_cards(client, first, notes=notes)
        run = Store(settings.state).get(first["id"])
        if competing:
            assert answered["state"] == "needs_mapping_review" and "version" not in answered
            assert [item["reason"] for item in run["pending"]] == ["requested_copy_has_competing_definitions"]
        else:
            assert answered["state"] == "awaiting_release"
            assert run["active_plan"]["associations"] == first["active_plan"]["associations"]
            audit = run["optimization"]["business_review"]["rounds"][-1]["witnessed_output_repairs"]
            assert [(item["prior"]["field"], item["bound"]["field"]) for item in audit] == [("ticket", "site")]
            assert approve(client, run) == [{"record_id": "A1", "result": "西仓"}, {"record_id": "A2", "result": "东仓"}]
        assert len(model.calls) == 2


def test_an_explicitly_requested_key_can_still_be_the_output(tmp_path):
    model = WrongCopyFixture()
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        first = start(client, "逐条输出原始凭证 record_id 和发货单据票号 result，按现场扫描的发货单据票号核对。")
        answered = answer_cards(client, first)
        run = Store(settings.state).get(first["id"])
        assert answered["state"] == "awaiting_release"
        assert "witnessed_output_repairs" not in run["optimization"]["business_review"]["rounds"][-1]
        assert approve(client, run) == [{"record_id": "A1", "result": "S2"}, {"record_id": "A2", "result": "S1"}]


class MissingKeyQuoteFixture(CandidateFixture):
    def __init__(self, invalid_quote):
        super().__init__()
        self.invalid_quote = invalid_quote

    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        result, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        if not context.get("source_replies"):
            return result, receipt
        substitutions = {"scan_ticket": NOTES["receipts"], "ticket": self.invalid_quote}
        fields = tuple(item.model_copy(update={"quote": substitutions[item.field]}) if item.field in substitutions
                       else item for item in result.fields)
        return result.model_copy(update={"fields": fields}), receipt


@pytest.mark.parametrize("invalid", [None, "另一张未在回复出现的票面说明"])
def test_bind_explicit_source_clause_for_missing_but_not_invented_key_quote(tmp_path, invalid):
    model = MissingKeyQuoteFixture(invalid)
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        first = start(client)
        answered = answer_cards(client, first)
        run = Store(settings.state).get(first["id"])
        bindings = run["optimization"]["business_review"]["direct_key_replies"]
        assert bindings["receipts.scan_ticket"]["quote"] == "scan_ticket 是现场扫描的发货单据票号"
        if invalid:
            assert answered["state"] == "needs_definition_review" and "dispatches.ticket" not in bindings
        else:
            assert answered["state"] == "awaiting_release"
            assert bindings["dispatches.ticket"]["quote"] == "ticket 是货物的发货单据票号"
            assert approve(client, run) == [{"record_id": "A1", "result": "西仓"}, {"record_id": "A2", "result": "东仓"}]


def test_minor_unit_scope_does_not_certify_negated_or_approximate_conventions():
    assert recorded_minor_unit_factor("每张单一百个最小单位等于一个当地货币元") == 100
    assert recorded_minor_unit_factor("这里不是一百个最小单位等于一个当地货币元") is None
    assert recorded_minor_unit_factor("一百个最小单位约等于一个当地货币元，某时段例外") is None


def test_prior_batch_identifier_scope_survives_catalog_reuse(tmp_path):
    model = CandidateFixture()
    settings = deployment(tmp_path, model, csv=False)
    notes = {"receipts": NOTES["receipts"].replace(
        "scan_ticket 是现场扫描的发货单据票号", "scan_ticket 是上一次现场扫描的发货单据票号")}
    past = "逐条输出原始凭证 record_id 和实际发货地点 result，按上一次现场扫描的发货单据票号核对。"
    today = past.replace("上一次", "本次")
    with TestClient(create_app(settings)) as client:
        initial = start(client, past, "historical_dispatch")
        answered = answer_cards(client, initial, notes=notes)
        store = Store(settings.state)
        prior = store.get(initial["id"])
        assert answered["state"] == "awaiting_release"
        certified = prior["optimization"]["attestations"]["variable:receipts.scan_ticket"]["business"]
        assert "上一次" not in certified["quote"] and "上一次" in certified["statement"]
        assert approve(client, prior) == [{"record_id": "A1", "result": "西仓"}, {"record_id": "A2", "result": "东仓"}]
        followup = start(client, today, "current_dispatch")
        current = store.get(followup["id"])
        assert current["state"] == "needs_mapping_review" and "version" not in current
        assert any(item["reason"] == "relationship_scope_contradicts_request" for item in current["pending"])
        assert model.calls[-1]["applicable_catalog_facts"]


def test_historical_output_definition_cannot_replace_a_current_field(tmp_path):
    model = WrongCopyFixture()
    settings = deployment(tmp_path, model, csv=False)
    notes = {"dispatches": NOTES["dispatches"].replace(
        "site 是仓库实际发货地点", "site 是上一次发货登记的实际发货地点")}
    with TestClient(create_app(settings)) as client:
        first = start(client, "逐条验收记录交付原始凭证 record_id 和本次实际发货地点 result，按现场扫描的发货单据票号核对。")
        outcome = answer_cards(client, first, notes=notes)
        run = Store(settings.state).get(first["id"])
        assert outcome["state"] == "needs_mapping_review" and "version" not in outcome
        assert [item["reason"] for item in run["pending"]] == ["requested_copy_evidence_scope_conflict"]


class LookupAsEventsFixture(CandidateFixture):
    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        result, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        if not context.get("source_replies"):
            return result, receipt
        draft = result.model_dump(mode="json", by_alias=True)
        draft["plan"].update(root="dispatches", associations=[])
        draft["plan"]["mappings"][0]["inputs"] = [{"source": "dispatches", "field": "ticket"}]
        draft["plan"]["proposed_targets"][0]["semantic"] = "dispatch_ticket"
        return contract.model_validate(draft), receipt


def test_scoped_record_source_blocks_lookup_rows_pretending_to_be_events(tmp_path):
    model = LookupAsEventsFixture()
    settings = deployment(tmp_path, model, csv=False)
    request = "输出每次验收登记凭证 record_id 和实际发货地点 result，按现场扫描的发货单据票号核对。"
    notes = {"receipts": NOTES["receipts"].replace("登记的验收原始凭证", "本次验收登记原始凭证")}
    with TestClient(create_app(settings)) as client:
        first = start(client, request)
        answered = answer_cards(client, first, notes=notes)
        run = Store(settings.state).get(first["id"])
        assert answered["state"] == "needs_mapping_review" and "version" not in answered
        assert [item["reason"] for item in run["pending"]] == ["requested_record_source_not_used"]
        assert run["active_plan"]["root"] == "receipts"


class OutputAliasFixture(CandidateFixture):
    def __init__(self, ambiguous):
        super().__init__()
        self.ambiguous = ambiguous

    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        result, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        draft = result.model_dump(mode="json", by_alias=True)
        draft["grain"] = "business_entity"
        draft["plan"]["primary_key"] = "receipt_ref"
        for target, copy in zip(draft["plan"]["proposed_targets"], draft["plan"]["mappings"], strict=True):
            alias, physical = target["name"], copy["inputs"][0]["field"]
            if physical in {"receipt_ref", "site"}:
                label = "actual_site" if physical == "site" else physical
                target.update(name=label, description=target["description"] + " " + alias)
                copy["target"] = label
        if self.ambiguous:
            draft["plan"]["proposed_targets"][1]["description"] += " 或 record_id"
        return contract.model_validate(draft), receipt


@pytest.mark.parametrize("ambiguous", [False, True])
def test_output_alias_binding_preserves_physical_copy_and_does_not_guess(tmp_path, ambiguous):
    model = OutputAliasFixture(ambiguous)
    settings = deployment(tmp_path, model, csv=False)
    with TestClient(create_app(settings)) as client:
        first = start(client)
        if ambiguous:
            assert first["state"] == "needs_mapping_review" and "version" not in first
            assert any(item["reason"] == "explicit_requested_output_missing" for item in first["pending"])
            return
        assert first["state"] == "needs_definition_review"
        assert first["active_plan"]["primary_key"] == "record_id"
        assert [item["target"] for item in first["active_plan"]["mappings"]] == ["record_id", "result"]
        run = Store(settings.state).get(first["id"])
        revision = run["optimization"]["business_review"]["rounds"][0]
        assert revision["explicit_output_alias_repairs"] == [{"receipt_ref": "record_id", "actual_site": "result"}]
        assert revision["record_grain_binding"]["primary_key"] == "receipt_ref"
        assert len(model.calls) == 1


@pytest.mark.parametrize("occurrence, allowed", [("本次", False), ("上一次", True)])
def test_wrong_scope_is_blocked_even_without_a_measured_competitor(tmp_path, occurrence, allowed):
    model = CandidateFixture()
    settings = deployment(tmp_path, model, csv=False)
    with closing(sqlite3.connect(tmp_path / "receipts.sqlite")) as db, db:
        db.execute("UPDATE receipts SET payer_code = NULL")
    notes = {"receipts": NOTES["receipts"].replace(
        "scan_ticket 是现场扫描的发货单据票号", "scan_ticket 是上一次现场扫描的发货单据票号")}
    request = f"逐条输出原始凭证 record_id 和实际发货地点 result，按{occurrence}现场扫描的发货单据票号核对。"
    with TestClient(create_app(settings)) as client:
        first = start(client, request)
        answered = answer_cards(client, first, notes=notes)
        run = Store(settings.state).get(first["id"])
        relation = next(iter(run["assessment"]["associations"].values()))
        assert relation["coverage"] == 1 and not relation["alternatives"]
        if allowed:
            assert answered["state"] == "awaiting_release"
            assert approve(client, run) == [{"record_id": "A1", "result": "西仓"}, {"record_id": "A2", "result": "东仓"}]
        else:
            assert answered["state"] == "needs_mapping_review" and "version" not in answered
            assert [item["reason"] for item in run["pending"]] == ["relationship_scope_contradicts_request"]
