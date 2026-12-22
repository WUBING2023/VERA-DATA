from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from nexus.api import create_app
from test_proof_based_autonomy import ModelFromFixture, OWNER, ROOT, create_lanes, deployment, request, start, verify_release


pytest.importorskip("sqlglot")
pytest.importorskip("duckdb")


class WrongKeyModel(ModelFromFixture):
    def __init__(self, lanes, option="bind_primary_projection"):
        super().__init__(lanes)
        self.option = option
        self.repairs = []

    def autonomy(self, context, phase):
        plan, receipt = super().autonomy(context, phase)
        lane, _, _ = self.find_lane(context)
        first = plan.mappings[0]
        wrong = first.model_copy(update={"inputs": (first.inputs[0].model_copy(update={"field": lane.key}),)})
        return plan.model_copy(update={"primary_key": "entry_id", "mappings": (wrong, *plan.mappings[1:])}), receipt

    def complete(self, context, prompt, schema_name, contract, *, max_tokens):
        assert schema_name == "plan_repair_json_schema" and max_tokens == 600
        assert set(context) == {"schema", "errors", "requirement", "options"}
        self.repairs.append(context)
        return contract(option_id=self.option), {"mode": "local_unit_fixture"}


def enabled(path, lanes, model, **updates):
    settings = deployment(path, lanes, model)
    autonomy = settings.autonomy.model_copy(update={"dependency_governance": True, "grounded_planning": True,
                                                   "sql_plan_validation": True, **updates})
    return replace(settings, autonomy=autonomy)


def test_one_scoped_repair_is_revalidated_and_existing_release_controls_apply(tmp_path):
    lanes = create_lanes(tmp_path)
    model = WrongKeyModel(lanes)
    with TestClient(create_app(enabled(tmp_path, lanes, model))) as client:
        run = start(client, "standalone")
        assert run["state"] == "awaiting_release"
        audit = run["optimization"]["sql_validation"]
        assert audit["before_repair"]["issues"][0]["code"] == "primary_key_projection_conflict"
        assert audit["current"]["status"] == "passed" and audit["shadow"]["status"] == "matched"
        assert audit["shadow"]["association_pairs_match"] and audit["shadow"]["primary_key_unique"]
        assert audit["shadow"]["different_cells_by_field"] == {"record_id": 0, "result": 0}
        assert run["optimization"]["sql_repair"]["attempts"] == len(model.repairs) == 1
        assert run["optimization"]["plan_proposal"]["proposal"]["mappings"][0]["inputs"][0]["field"] == "plant_reference"
        expected = lanes["standalone"][0].expected(tmp_path / "standalone.sqlite")
        result = verify_release(client, run, expected)
        assert result["exact"] and result["prior_read"] == result["incorrect_purpose"] == 403
        assert result["incorrect_fingerprint"] == 409 and result["replay"]["matches"] and result["replay"]["model_calls"] == 0


def test_unoffered_repair_stays_pending_and_idempotent(tmp_path):
    lanes = create_lanes(tmp_path)
    model = WrongKeyModel(lanes, option="unoffered_replacement")
    headers = {**OWNER, "Idempotency-Key": "repeat-rejected-plan"}
    with TestClient(create_app(enabled(tmp_path, lanes, model))) as client:
        first = client.post(ROOT, headers=headers, json=request("standalone")).raise_for_status().json()
        second = client.post(ROOT, headers=headers, json=request("standalone")).raise_for_status().json()
    assert first["id"] == second["id"] and len(model.repairs) == 1
    assert first["optimization"]["sql_repair"]["status"] == "rejected_option"
    assert first["optimization"]["sql_validation"]["shadow"]["status"] == "not_run"
    assert "version" not in first


def test_shadow_mismatch_blocks_release_even_with_certified_definition(tmp_path, monkeypatch):
    from nexus import plan_validation

    lanes = create_lanes(tmp_path)
    monkeypatch.setattr(plan_validation, "compare_shadow", lambda *args: {"status": "mismatch"})
    with TestClient(create_app(enabled(tmp_path, lanes, ModelFromFixture(lanes)))) as client:
        run = start(client, "standalone")
    assert "version" not in run
    assert run["optimization"]["sql_validation"]["shadow"]["status"] == "mismatch"


def test_restricted_physical_dependency_is_neither_repaired_nor_executed(tmp_path):
    from nexus.autonomy_contracts import FieldRef

    lanes = create_lanes(tmp_path)
    model = WrongKeyModel(lanes)
    root = lanes["standalone"][1]
    config = enabled(tmp_path, lanes, model, restricted_fields=(FieldRef(source=root, field="plant_reference"),))
    with TestClient(create_app(config)) as client:
        run = start(client, "standalone")
    validation = run["optimization"]["sql_validation"]
    assert any(item["code"] == "restricted_dependency" for item in validation["current"]["issues"])
    assert validation["shadow"]["status"] == "not_run" and model.repairs == [] and "version" not in run


def shadow_snapshot(source, data):
    from nexus.contracts import Snapshot

    return Snapshot(source=source, resource=source, connector="sqlite", fields={
        name: {"path": [name], "type": "integer" if isinstance(value, int) else "text"}
        for name, value in data[0].items()}, records=[
            {"ref": f"rowid:{i}", "data": fields} for i, fields in enumerate(data, 1)])


def test_shadow_preserves_declared_split_slot_order_and_leading_zeros():
    from nexus.autonomy_contracts import AutonomyPlan, AutonomyRequest
    from nexus.autonomy_planning import UnderstandingSession
    from nexus.plan_validation import check_plan, compare_shadow, shadow_rows

    events = shadow_snapshot("events", [{"scan": "r01", "token": "N / 021"}, {"scan": "r02", "token": "S / 021"}])
    registry = shadow_snapshot("registry", [{"z_site": "N", "job": "021", "minutes": 57},
                                            {"z_site": "S", "job": "021", "minutes": 12},
                                            {"z_site": "N", "job": "21", "minutes": 99}])
    request = AutonomyRequest(requirement="Return record_id and minutes.", dataset="factory")
    session = UnderstandingSession({"events": events, "registry": registry}, {}, request, {})
    for columns in (("z_site", "job"), ("job", "z_site")):
        plan = AutonomyPlan.model_validate({
            "root": "events", "primary_key": "record_id", "proposed_targets": [
                {"name": "record_id", "kind": "text", "description": "Scan receipt."},
                {"name": "minutes", "kind": "integer", "description": "Recorded duration."}],
            "mappings": [{"target": "record_id", "op": "copy", "inputs": [{"source": "events", "field": "scan"}]},
                         {"target": "minutes", "op": "copy", "inputs": [{"source": "registry", "field": "minutes"}]}],
            "associations": [{"left": {"source": "events", "field": "token"},
                              "right": {"source": "registry", "field": columns[0]},
                              "pairs": [{"left": "token", "right": columns[1]}],
                              "key_preparation": [{"pair": i, "left": {"op": "split", "separator": "/", "parts": 2,
                                                   "index": ("z_site", "job").index(column)}}
                                                  for i, column in enumerate(columns)]}]})
        report, projection = check_plan(session, plan)
        assert report["status"] == "passed"
        assert compare_shadow(session, projection)["status"] == "matched"
        assert sorted(shadow_rows(session, projection)) == [
            ("rowid:1", "rowid:1", "r01", 57), ("rowid:2", "rowid:2", "r02", 12)]


def test_effective_shadow_enforces_half_open_boundary_and_exact_whole_units():
    from nexus.autonomy_contracts import AutonomyPlan, AutonomyRequest
    from nexus.autonomy_planning import UnderstandingSession
    from nexus.plan_validation import check_plan, compare_shadow, shadow_rows

    events = [{"ref": "a", "day": "2026-01-01", "currency": "X", "minor": 700},
              {"ref": "b", "day": "2026-01-02", "currency": "X", "minor": 200}]
    rates = [{"first": "2026-01-01", "until": "2026-01-02", "currency": "X", "rate": 3},
             {"first": "2026-01-02", "until": None, "currency": "X", "rate": 4}]
    plan = AutonomyPlan.model_validate({
        "root": "events", "primary_key": "record_id", "proposed_targets": [
            {"name": "record_id", "kind": "text", "description": "Entry receipt."},
            {"name": "result", "kind": "integer", "description": "Whole currency units.", "unit": "cny"}],
        "mappings": [{"target": "record_id", "op": "copy", "inputs": [{"source": "events", "field": "ref"}]},
                     {"target": "result", "op": "scaled_product", "inputs": [
                         {"source": "events", "field": "minor"}, {"source": "rates", "field": "rate"}],
                      "params": {"input_units": ["local_minor", "cny_per_local"], "output_unit": "cny", "scale_power": -2}}],
        "associations": [{"left": {"source": "events", "field": "day"}, "right": {"source": "rates", "field": "first"},
                          "method": "effective", "valid_to": "until",
                          "pairs": [{"left": "currency", "right": "currency"}]}]})
    request = AutonomyRequest(requirement="Return the effective conversion.", dataset="finance")

    def check(postings, intervals):
        session = UnderstandingSession({"events": shadow_snapshot("events", postings),
                                        "rates": shadow_snapshot("rates", intervals)}, {}, request, {})
        report, projection = check_plan(session, plan)
        assert report["status"] == "passed" and projection is not None
        return sorted(shadow_rows(session, projection)), compare_shadow(session, projection)["status"]

    rows, status = check(events, rates)
    assert status == "matched" and rows == [("rowid:1", "rowid:1", "a", 21), ("rowid:2", "rowid:2", "b", 8)]
    assert check(events, [{**rates[0], "until": "2026-01-03"}, rates[1]])[1] == "mismatch"
    fraction, status = check([{**events[0], "minor": 701}, events[1]], rates)
    assert fraction[0][-1] is None and status == "failed"
