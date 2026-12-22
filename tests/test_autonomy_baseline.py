from nexus.autonomy_baseline import BaselinePlanner
from nexus.autonomy_contracts import AutonomyPlan
from nexus.autonomy_planning import mapping_key


def observations():
    return {
        "requirement": "Prepare shipment record and provider details.",
        "targets": [
            {"name": "shipment_id", "kind": "integer", "description": "Shipment identifier"},
            {"name": "measured_length", "kind": "decimal", "unit": "m", "description": "Measured package length"},
            {"name": "provider_name", "kind": "text", "description": "Provider registered legal name"},
        ],
        "primary_key": "shipment_id",
        "semantic_vocabulary": {"shipment_id": "Shipment record identifier",
                                "measured_length": "Measured package length",
                                "provider_name": "Provider registered legal name"},
        "source_profiles": [
            {"source": "received", "record_count": 20, "fields": {
                "shipment_id": {"type": "integer"},
                "reading": {"type": "integer", "semantic": "measured_length", "unit": "mm"},
                "acct_ref": {"type": "integer"},
            }},
            {"source": "provider_codes", "record_count": 4, "fields": {
                "pk": {"type": "integer"}, "name_spelling": {"type": "text",
                                                           "comment": "Provider registered legal name"},
            }},
        ],
        "constraints": {
            "received": {"primary_key": ["shipment_id"]},
            "provider_codes": {"primary_key": ["pk"]},
        },
        "candidate_relationships": [{
            "id": "same_scope", "definition": {"left": {"source": "received", "field": "acct_ref"},
                                                "right": {"source": "provider_codes", "field": "pk"},
                                                "cardinality": "many_to_one"},
            "matched": 20, "left_records": 20, "right_unique": True, "declared_support": ["scope"],
        }],
        "candidate_quality": [
            {"kind": "unique", "source": "received", "fields": ["shipment_id"], "params": {}, "review_only": False},
            {"kind": "outlier", "source": "received", "fields": ["reading"], "params": {}, "review_only": True},
        ],
    }


def test_offline_planners_use_their_own_inputs_and_record_zero_model_usage():
    context = observations()
    fixed, names = BaselinePlanner("names").autonomy(context, "initial")
    inferred, evidence = BaselinePlanner("evidence").autonomy(context, "initial")
    assert names["mode"] == evidence["mode"] == "local_rule_baseline"
    assert names["usage"] == evidence["usage"] == {}
    assert [item.target for item in fixed.mappings] == ["shipment_id"]
    assert list(fixed.associations) == []
    assert set(item.kind for item in fixed.quality) == {"unique"}
    assert [item.target for item in inferred.mappings] == ["shipment_id", "measured_length", "provider_name"]
    assert inferred.mappings[1].op == "unit"
    assert inferred.mappings[1].params == {"from_unit": "mm", "to_unit": "m"}
    assert inferred.root == "received" and inferred.associations[0].right.source == "provider_codes"
    assert {item.kind for item in inferred.quality} == {"outlier", "unique"}
    assert {item.semantic for item in inferred.understanding} == set(context["semantic_vocabulary"])


def test_evidence_review_uses_only_a_corroborated_alternative_in_the_same_source():
    plan = AutonomyPlan.model_validate({"mappings": [{"target": "label", "op": "copy",
                    "inputs": [{"source": "rows", "field": "decoy"}]}]})
    alternate = {"target": "label", "op": "copy", "inputs": [{"source": "rows", "field": "observed"}]}
    inputs = {"previous_plan": plan.model_dump(mode="json", by_alias=True),
              "assessment": {"mappings": {mapping_key(plan.mappings[0]): {"supported": False}}},
              "probe_results": [{"type": "mapping", "hypothesis": alternate,
                                 "result": {"supported": True, "evidence": {"semantic_declared": True}}}]}
    result, receipt = BaselinePlanner("evidence").autonomy(inputs, "review")
    assert result.mappings[0].inputs[0].field == "observed"
    assert receipt["baseline"] == "evidence" and receipt["phase"] == "review"
    inputs["probe_results"][0]["result"]["evidence"]["semantic_declared"] = False
    result, _ = BaselinePlanner("evidence").autonomy(inputs, "review")
    assert result.mappings[0].inputs[0].field == "decoy"
