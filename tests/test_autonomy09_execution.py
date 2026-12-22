import pytest

from nexus.autonomy_contracts import Association, AutonomyPlan, AutonomyRequest
from nexus.autonomy_delivery import materialize
from nexus.autonomy_planning import UnderstandingSession
from nexus.autonomy_relationship import RelationshipVerifier, relation_key
from nexus.autonomy_transform import transform_value
from nexus.contracts import Snapshot, SourceField


def table(name, rows):
    fields = {key: SourceField(path=(key,), type="integer" if type(value) is int else "text")
              for key, value in rows[0].items()}
    return Snapshot(source=name, connector="sqlite", resource=name, fields=fields,
                    records=[{"ref": f"{name}-{i}", "data": row} for i, row in enumerate(rows)])


def ref(source, field):
    return {"source": source, "field": field}


def test_composite_key_can_split_both_parts_and_preserves_rows():
    snapshots = {"events": table("events", [{"packed": "PX / 021"}, {"packed": "QX / 021"}]),
                 "clock": table("clock", [{"site": "QX", "local": "021"}, {"site": "PX", "local": "021"}])}
    association = Association.model_validate({"left": ref("events", "packed"), "right": ref("clock", "site"),
                 "pairs": [{"left": "packed", "right": "local"}], "key_preparation": [
                     {"pair": index, "left": {"op": "split", "separator": "/", "parts": 2, "index": index}}
                     for index in range(2)]})
    verifier = RelationshipVerifier(snapshots, {})
    proof = verifier.verify((association,), [association.execution_link()], set())[relation_key(association)]
    assert proof["valid"] and not proof["supported"] and proof["matches"] == 2
    assert verifier.record_pairs(association) == [["events-0", "clock-1"], ["events-1", "clock-0"]]
    assert snapshots["events"].records[0]["data"] == {"packed": "PX / 021"}


def test_padding_collision_blocks_the_normalized_association():
    snapshots = {"events": table("events", [{"org": "A", "id": "0012"}, {"org": "A", "id": "12"}]),
                 "ref": table("ref", [{"org": "A", "id": "12"}])}
    association = Association.model_validate({"left": ref("events", "id"), "right": ref("ref", "id"),
                 "pairs": [{"left": "org", "right": "org"}],
                 "key_preparation": [{"pair": 0, "left": {"op": "decimal_text"}}]})
    verifier = RelationshipVerifier(snapshots, {})
    proof = verifier.verify((association,), [association.execution_link()], set())[relation_key(association)]
    assert not proof["valid"] and proof["reason"] == "unsafe_key_preparation"
    assert proof["key_preparation"]["left_colliding_rows"] == 1 and verifier.record_pairs(association) == []


def test_effective_prepared_group_with_explicit_unit_product():
    events = table("events", [{"id": "first", "ccy": " xq ", "day": "2026-03-31", "cents": 1000},
                              {"id": "cutoff", "ccy": " xq ", "day": "2026-04-01", "cents": 700}])
    rates = table("rates", [{"ccy": "XQ", "start": "2026-03-01", "end": "2026-04-01", "rate": 2},
                            {"ccy": "XQ", "start": "2026-04-01", "end": None, "rate": 3}])
    amount = {"target": "amount", "op": "scaled_product", "inputs": [ref("events", "cents"), ref("rates", "rate")],
              "params": {"input_units": ["local_minor", "cny/local"], "output_unit": "cny", "scale_power": -2}}
    request = AutonomyRequest.model_validate({"requirement": "Calculate the value using the effective rate.",
              "dataset": "valuations", "primary_key": "id", "targets": [
                  {"name": "id", "kind": "text", "description": "entry identifier"},
                  {"name": "amount", "kind": "integer", "description": "value in CNY", "unit": "cny"}]})
    plan = AutonomyPlan.model_validate({"root": "events", "mappings": [
                 {"target": "id", "op": "copy", "inputs": [ref("events", "id")]}, amount],
             "associations": [{"left": ref("events", "day"), "right": ref("rates", "start"), "method": "effective",
                  "valid_to": "end", "pairs": [{"left": "ccy", "right": "ccy"}], "key_preparation": [
                      {"pair": 1, "left": {"op": "casefold"}, "right": {"op": "casefold"}}]}]})
    schemas = {"events": {"fields": {"cents": {"unit": "local_minor"}}}, "rates": {"fields": {"rate": {"unit": "cny/local"}}}}
    session = UnderstandingSession({"events": events, "rates": rates}, schemas, request, {})
    measured = session.assess(plan)
    assert measured["blockers"] and all(not item["hard"] for item in measured["blockers"])
    approved = [item["id"] for item in measured["blockers"]]
    release = materialize(session, plan, measured, {"events": "input-one", "rates": "input-two"}, approved)
    assert release["data"] == [{"id": "first", "amount": 20}, {"id": "cutoff", "amount": 21}]
    assert release["quality"]["passed"]


def test_fixed_scale_requires_exact_integer_with_localized_unit_labels():
    mapping = {"op": "scaled_product", "target": "total", "inputs": [ref("orders", "cents"), ref("rates", "rate")],
               "params": {"input_units": ["当地货币最小单位", "CNY per local unit"], "output_unit": "CNY", "scale_power": -2}}
    target = {"name": "total", "kind": "integer", "unit": "CNY"}
    assert transform_value(mapping, [600, 3], target) == 18
    with pytest.raises(ValueError):
        transform_value(mapping, [625, 3], target)
    with pytest.raises(ValueError, match="invalid_mapping_parameters"):
        transform_value({**mapping, "params": {**mapping["params"], "rounding": "nearest"}}, [600, 3], target)


def test_elapsed_requires_comparable_timestamps_and_exact_integer_precision():
    mapping = {"op": "elapsed", "target": "duration", "params": {"unit": "min"},
               "inputs": [ref("start", "time"), ref("end", "time")]}
    target = {"name": "duration", "kind": "integer", "unit": "min"}
    assert transform_value(mapping, ["2026-04-01T09:00:00+08:00", "2026-04-01T01:44:00Z"], target) == 44
    with pytest.raises(ValueError, match="duration_requires_comparable"):
        transform_value(mapping, ["2026-04-01T09:00:00", "2026-04-01T09:44:00"], target)
    with pytest.raises(ValueError, match="invalid_duration_range_or_precision"):
        transform_value(mapping, ["2026-04-01T01:00:00Z", "2026-04-01T01:44:30Z"], target)
