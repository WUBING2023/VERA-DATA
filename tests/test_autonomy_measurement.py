import json

import pytest

from nexus.autonomy_measurement import (
    compile_mapping,
    discover_quality,
    inspect_snapshot,
    measure_mapping,
    measure_quality,
    transform_value,
)
from nexus.contracts import Snapshot, SourceField


def make_snapshot(source, fields, rows, *, connector="sqlite"):
    definitions = {
        name: (SourceField(path=(name,), type=kind) if isinstance(kind, str) else kind)
        for name, kind in fields.items()
    }
    return Snapshot(source=source, connector=connector, resource=source, fields=definitions,
                    records=[{"ref": f"rowid:{i}", "data": item} for i, item in enumerate(rows, start=1)])


def ref(source, name):
    return {"source": source, "field": name}


def mapping(name, op, paths, **params):
    return {"target": name, "op": op, "inputs": paths, "params": params}


def target(name, kind, **kwargs):
    return {"name": name, "kind": kind, **kwargs}


def rule(rule_type, fields, *, where="events", **params):
    return {"kind": rule_type, "source": where, "fields": fields, "params": params}


def test_profile_reports_lexical_and_numeric_evidence_without_row_content():
    snapshot = make_snapshot(
        "inventory",
        {"opaque": "text", "when": "text", "volume": "number", "label": "text"},
        [{"opaque": "007529", "when": "2025-01-01", "volume": 812345.125, "label": "NEVER-EXPORT-THIS"},
         {"opaque": "008235", "when": "2025-01-01T12:00:00+08:00", "volume": None, "label": None},
         {"opaque": "", "when": None, "volume": -36, "label": ""}],
    )
    profile = inspect_snapshot(snapshot, {"fields": {
        "opaque": {"declared_type": "TEXT", "primary_key": 1, "nullable": False},
        "volume": {"declared_type": "REAL", "unit": "ml", "description": "Container volume"},
    }, "primary_key": ["opaque"]})
    serialized = json.dumps(profile)
    assert all(raw not in serialized for raw in ("NEVER-EXPORT-THIS", "007529", "008235", "812345.125", "2025-01-01"))
    assert all(key not in serialized for key in ('"examples"', '"minimum"', '"maximum"'))
    assert profile["record_count"] == 3
    assert profile["primary_key"] == ["opaque"]
    assert profile["fields"]["opaque"]["shapes"]["leading_zero"] == 2
    assert profile["fields"]["opaque"]["blank_count"] == 1
    assert profile["fields"]["opaque"]["distinct_count"] == 2
    assert profile["fields"]["volume"]["numeric_signs"] == {"positive": 1, "negative": 1}
    assert profile["fields"]["volume"]["type_counts"] == {"integer": 1, "number": 1}
    assert profile["fields"]["volume"]["unit"] == "ml"
    assert profile["fields"]["when"]["shapes"]["iso_date"] == profile["fields"]["when"]["shapes"]["timezone_aware"] == 1


def test_copy_and_cast_preserve_long_integers_and_types():
    description = target("entity", "integer")
    location = [ref("events", "id")]
    copy = compile_mapping(mapping("entity", "copy", location), description)
    cast = compile_mapping(mapping("entity", "cast", location), description)
    low, high = -(2 ** 63), 2 ** 63 - 1
    assert [copy([low]), copy([high]), cast([str(high)])] == [low, high, high]
    assert transform_value(mapping("entity", "cast", location), ["false"], target("entity", "boolean")) is False
    assert transform_value(mapping("entity", "copy", location), [None], {**description, "nullable": True}) is None
    for value in ("9", True, 2**63):
        with pytest.raises(ValueError, match="target_type_mismatch"):
            copy([value])
    with pytest.raises(ValueError, match="target_type_mismatch"):
        cast(["18.1"])
    with pytest.raises(ValueError, match="target_type_mismatch"):
        transform_value(mapping("entity", "cast", location), ["maybe"], target("entity", "boolean"))
    with pytest.raises(ValueError, match="missing_input"):
        cast([None])


def test_unit_verification_reports_source_declaration_separately():
    snapshot = make_snapshot("events", {"mm": "integer"}, [{"mm": 1250}, {"mm": 250}])
    plan = mapping("distance", "unit", [ref("events", "mm")], from_unit="mm", to_unit="m")
    description = target("distance", "decimal", unit="m")
    assert transform_value(plan, [1250], description) == "1.25"
    measured = measure_mapping(plan, description, {"events": snapshot})
    assert measured["valid"] and not measured["supported"]
    assert measured["evidence"]["operation_verified"]
    assert measured["issues"] == ["source_unit_unverified"]
    metadata = {"events": {"fields": {"mm": {"unit": "millimeters", "semantic": "distance"}}}}
    measured = measure_mapping(plan, description, {"events": snapshot}, metadata)
    assert measured["supported"] and measured["converted"] == 2
    assert measured["evidence"]["semantic_declared"] and measured["evidence"]["unit_declared"]
    metadata["events"]["fields"]["mm"]["unit"] = "kg"
    assert measure_mapping(plan, description, {"events": snapshot}, metadata)["issues"] == ["source_unit_conflict"]
    assert not measure_mapping(plan, {**description, "unit": "cm"}, {"events": snapshot})["valid"]


def test_unchanged_scalar_cannot_bypass_declared_target_unit():
    snapshot = make_snapshot("events", {"weight": "integer"}, [{"weight": 1000}])
    plan = mapping("weight", "copy", [ref("events", "weight")])
    output = target("weight", "number", unit="kg")
    sources = {"events": snapshot}
    measured = measure_mapping(plan, output, sources)
    assert measured["valid"] and not measured["supported"]
    assert measured["issues"] == ["source_unit_unverified"]
    metadata = {"events": {"fields": {"weight": {"unit": "g"}}}}
    contradiction = measure_mapping(plan, output, sources, metadata)
    assert not contradiction["valid"] and contradiction["issues"] == ["source_unit_conflict"]
    metadata["events"]["fields"]["weight"]["unit"] = "kilograms"
    assert measure_mapping(plan, output, sources, metadata)["supported"]


def test_units_affine_currency_and_fraction_are_deterministic():
    source = [ref("events", "raw")]
    temp = mapping("completed", "unit", source, from_unit="fahrenheit", to_unit="°C")
    assert transform_value(temp, [212], target("completed", "integer", unit="c")) == 100
    assert transform_value(temp, [32], target("completed", "number", unit="c")) == 0
    with pytest.raises(ValueError, match="non_integral_conversion"):
        transform_value(temp, [33], target("completed", "integer", unit="c"))
    money = mapping("amount", "unit", source, from_unit="USD_cents", to_unit="USD")
    assert transform_value(money, [2**63 - 1], target("amount", "decimal", unit="USD")) == "92233720368547758.07"
    with pytest.raises(ValueError, match="incompatible_unit_conversion"):
        transform_value({**money, "params": {"from_unit": "usd_minor", "to_unit": "eur"}},
                        [400], target("amount", "decimal", unit="eur"))
    with pytest.raises(ValueError, match="unknown_unit"):
        transform_value({**money, "params": {"from_unit": "cents", "to_unit": "usd"}},
                        [400], target("amount", "decimal", unit="usd"))


def test_enum_codebook_claims_need_local_support_and_codes_stay_type_sensitive():
    snapshots = {"events": make_snapshot("events", {"status": "text"}, [{"status": "1"}, {"status": "2"}])}
    plan = mapping("status", "enum", [ref("events", "status")], codes={"1": "ok", "2": "late"})
    description = target("status", "enum", enum=["ok", "late"])
    assert transform_value(plan, ["2"], description) == "late"
    assert measure_mapping(plan, description, snapshots)["issues"] == ["codebook_unverified"]
    metadata = {"events": {"fields": {"status": {"codes": {"1": "ok", "2": "late"}}}}}
    assert measure_mapping(plan, description, snapshots, metadata)["supported"]
    metadata["events"]["fields"]["status"]["codes"]["2"] = "ok"
    assert "declared_codebook_conflict" in measure_mapping(plan, description, snapshots, metadata)["issues"]
    measured = measure_mapping(plan, description, snapshots, rows=[["1"], [1]])
    assert not measured["supported"] and "scalar_code_collision" in measured["issues"]
    assert not measure_mapping(plan, {**description, "enum": ["ok"]}, snapshots)["valid"]


def test_split_and_combine_use_explicit_shapes_and_alignment():
    observations = make_snapshot("events", {"tag": "text"}, [{"tag": "west|7"}, {"tag": "east|9"}])
    sites = make_snapshot("sites", {"name": "text"}, [{"name": "a"}, {"name": "b"}])
    snapshots = {"events": observations, "sites": sites}
    inputs = [ref("events", "tag")]
    site_rule = mapping("region", "split", inputs, separator="|", index=0, parts=2)
    batch_rule = mapping("batch", "split", inputs, separator="|", index=1, parts=2)
    assert transform_value(site_rule, ["west|7"], target("region", "text")) == "west"
    assert transform_value(batch_rule, ["west|7"], target("batch", "integer")) == 7
    assert measure_mapping(batch_rule, target("batch", "integer"), snapshots)["converted"] == 2
    with pytest.raises(ValueError, match="split_shape_mismatch"):
        transform_value(batch_rule, ["west|7|8"], target("batch", "integer"))
    combine = mapping("joined", "concat", [ref("sites", "name"), ref("events", "tag")], separator=".")
    result = measure_mapping(combine, target("joined", "text"), snapshots)
    assert not result["valid"] and result["issues"] == ["alignment_required"]
    result = measure_mapping(combine, target("joined", "text"), snapshots, rows=[["a", "west|7"]])
    assert result["supported"] and result["evidence"]["alignment"] == "provided"
    assert transform_value(combine, ["b", "east|9"], target("joined", "text")) == "b.east|9"


def test_padding_ambiguity_is_visible_even_when_every_cast_succeeds():
    events = make_snapshot("events", {"id": "text"}, [{"id": "0004"}, {"id": "1198"}])
    plan = mapping("code", "cast", [ref("events", "id")])
    result = measure_mapping(plan, target("code", "integer"), {"events": events})
    assert result["converted"] == 2 and result["invalid"] == 0
    assert not result["supported"] and result["issues"] == ["leading_zero_identifier_risk"]


def test_quality_rules_measure_exact_violations_without_editing_snapshots():
    event_rows = [{"site": "W", "code": 10, "value": 20, "status": "ok", "active": 1,
                   "start": "2025-01-01T00:00:00.000000004Z", "end": "2025-01-01T08:00:00.000000005+08:00"},
                  {"site": "W", "code": 10, "value": "unknown", "status": "bad", "active": 2,
                   "start": "2025-01-01T00:00:00.000000006Z", "end": "2025-01-01T00:00:00.000000005Z"},
                  {"site": "E", "code": 30, "value": -1, "status": None, "active": 0,
                   "start": "2025-01-01T00:00:00Z", "end": "2025-01-02T00:00:00Z"},
                  {"site": None, "code": 40, "value": None, "status": "late", "active": None,
                   "start": None, "end": None}]
    events = make_snapshot("events", {"site": "text", "code": "integer", "value": "number", "status": "text",
                                       "active": "integer", "start": "text", "end": "text"}, event_rows)
    directory = make_snapshot("directory", {"region": "text", "number": "integer"},
                              [{"region": "W", "number": 10}, {"region": "E", "number": 20}])
    snapshots = {"events": events, "directory": directory}
    metadata = {"events": {"fields": {"site": {"nullable": False},
                                       "value": {"declared_type": "REAL", "minimum": 0, "maximum": 30},
                                       "active": {"declared_type": "BOOLEAN"},
                                       "status": {"enum": ["ok", "late"]}},
                            "unique_keys": [["site", "code"]],
                            "foreign_keys": [{"fields": ["site", "code"], "target_source": "directory",
                                              "target_fields": ["region", "number"]}],
                            "quality_rules": [rule("compare", ["start", "end"], operator="le", kind="datetime")]}}
    scenarios = [
        (rule("not_null", ["site"]), [4]),
        (rule("unique", ["site", "code"]), [1, 2]),
        (rule("type", ["value"], kind="number"), [2]),
        (rule("type", ["active"], kind="boolean"), [2]),
        (rule("range", ["value"], minimum=0, maximum=30), [2, 3]),
        (rule("enum", ["status"], values=["ok", "late"]), [2]),
        (rule("compare", ["start", "end"], operator="le", kind="datetime"), [2]),
        (rule("reference", ["site", "code"], target_source="directory", target_fields=["region", "number"]), [3]),
    ]
    for proposal, expected in scenarios:
        result = measure_quality(proposal, snapshots, metadata)
        assert result["valid"] and result["supported"]
        assert result["checked"] == 4 and result["violations"] == len(expected)
        assert result["violation_refs"] == [f"rowid:{i}" for i in expected]
        assert result["suggestion"] and "unknown" not in json.dumps(result)
    assert [item["data"] for item in events.records] == event_rows
    assert not measure_quality(rule("range", ["value"], minimum=-1), snapshots, metadata)["supported"]


def test_rule_discovery_labels_anomalies_as_observed_not_declared():
    events = make_snapshot("events", {"volume": "integer", "type_name": "text"},
                           [{"volume": i, "type_name": "short"} for i in [*range(20), 1000]])
    snapshots = {"events": events}
    metadata = {"events": {"fields": {"volume": {"declared_type": "INT", "nullable": False},
                                       "type_name": {"declared_type": "interval"}}}}
    candidates = discover_quality(snapshots, metadata)
    assert {item["kind"]: item["review_only"] for item in candidates} == {
        "not_null": False, "type": False, "outlier": True,
    }
    assert all(item["fields"] == ["volume"] for item in candidates)
    outlier = next(item for item in candidates if item["kind"] == "outlier")
    observed = measure_quality(outlier, snapshots, metadata)
    assert observed["violations"] == 1 and observed["violation_refs"] == ["rowid:21"]
    assert not observed["supported"] and observed["issues"] == ["rule_requires_policy_confirmation"]
    assert "1000" not in json.dumps(candidates) + json.dumps(observed)


def test_cross_source_conflict_requires_a_unique_key_and_counts_only_matched_values():
    fields = {"site": "text", "event": "integer", "reading": "integer"}
    events = make_snapshot("events", fields, [
        {"site": "A", "event": 1, "reading": 10},
        {"site": "A", "event": 2, "reading": 30},
        {"site": "A", "event": 3, "reading": 64},
        {"site": "B", "event": 1, "reading": 2},
    ])
    target_rows = [{"site": "A", "event": 1, "reading": 10},
                   {"site": "A", "event": 2, "reading": 31},
                   {"site": "B", "event": 1, "reading": None}]
    counterpart = make_snapshot("mirror", fields, target_rows)
    proposal = rule("cross_source_compare", ["site", "event", "reading"],
                    target_source="mirror", target_fields=["site", "event", "reading"])
    snapshots = {"events": events, "mirror": counterpart}
    result = measure_quality(proposal, snapshots)
    assert result["valid"] and not result["supported"]
    assert result["eligible"] == 2 and result["violation_refs"] == ["rowid:2"]
    assert result["evidence"]["reference_not_comparable"] == 2
    policy = {"events": {"fields": {}, "quality_rules": [proposal]}}
    def verified(snapshot):
        return measure_quality(proposal, {"events": events, "mirror": snapshot}, policy)

    assert verified(counterpart)["supported"]
    assert discover_quality(snapshots, policy) == [{**proposal, "review_only": False}]
    doubled = make_snapshot("mirror", fields, [*target_rows, {**target_rows[0], "reading": 11}])
    invalid = verified(doubled)
    assert not invalid["valid"] and invalid["issues"] == ["cross_source_target_key_not_unique"]
    self_reference = {**proposal, "params": {**proposal["params"], "target_source": "events"}}
    assert measure_quality(self_reference, snapshots)["issues"] == ["cross_source_target_required"]


def test_malformed_proposals_fail_closed():
    events = make_snapshot("events", {"id": "integer"}, [{"id": 1}])
    snapshots = {"events": events}
    for proposal in (None, {"kind": "run_sql"}, rule("range", ["id"], minimum=80, maximum=10),
                     rule("type", ["id"], kind={"unknown": "format"}), rule("unique", ["missing"]),
                     rule("reference", ["id"], target_source="missing", target_fields=["id"])):
        assert not measure_quality(proposal, snapshots)["valid"]
    for proposal in (None, {"op": "exec"}, mapping("id", "copy", [ref("events", "missing")]),
                     mapping("id", "copy", [ref("events", "id")], unexpected="query"),
                     mapping("id", "concat", [ref("events", "id")], separator=".")):
        assert not measure_mapping(proposal, target("id", "integer"), snapshots)["valid"]
