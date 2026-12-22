"""Read-only investigation for a definition that still needs business confirmation."""

from collections import Counter

from .autonomy_contracts import Association
from .autonomy_planning import document, shareable
from .autonomy_relationship import relation_key
from .relationships import relationship_id


PROBE_LIMIT = 6
PROFILE_FACTS = {"type", "count", "null_count", "distinct_count", "shapes", "shape_counts", "comment", "description",
                 "semantic", "namespace", "unit", "primary_key", "declared_type"}
RELATION_FACTS = {"matches", "left_records", "valid", "supported", "reason", "coverage", "key_preparation"}
OPERATION_FACTS = {"checked", "converted", "invalid", "violations", "valid", "supported", "issues"}


def compact_context(session, definition, pending):
    context = session.context()
    profiles = [{**profile, "fields": {field: {key: value for key, value in shape.items() if key in PROFILE_FACTS}
                                        for field, shape in profile["fields"].items()}} for profile in context["source_profiles"]]
    return {**context, "source_profiles": profiles, "candidate_relationships": context["candidate_relationships"][:10],
            "candidate_quality": context["candidate_quality"][:5], "governance": {
                "investigate_unverified_definitions": True, "accepted_business_claims": False,
                "unverified_variables": [{"field": document(item.field), "semantic": item.semantic, "kind": item.kind}
                                         for item in definition.variables][:40],
                "pending_reason_counts": dict(Counter(item["reason"] for item in pending))}}


def association_candidates(session, plan):
    proposed = [probe.association for probe in plan.probes if probe.association is not None]
    proposed += [item for item in plan.associations if not item.use_for_delivery]
    for candidate in session.relationships.suggestions()[:12]:
        proposed.append(Association.model_validate({**candidate["definition"], "use_for_delivery": False}))
    return proposed


def preserve_format(association):
    steps = []
    for step in association.key_preparation:
        sides = {side: item if item is None or item.op in {"trim", "split"} else None
                 for side, item in (("left", step.left), ("right", step.right))}
        if sides["left"] is not None or sides["right"] is not None:
            steps.append(step.model_copy(update=sides))
    return association.model_copy(update={"key_preparation": tuple(steps), "use_for_delivery": False})


def compare(session, plan):
    verifier = session.relationships
    alternatives = association_candidates(session, plan)
    comparisons = []
    for selected in plan.associations:
        if not selected.use_for_delivery:
            continue
        try:
            baseline = selected.execution_link()
            chosen = relation_key(selected)
        except ValueError:
            continue
        if not verifier.compatible(baseline):
            continue
        before = verifier.outcome(baseline)
        seen = set()
        options = alternatives
        if selected.key_preparation and all(value is None for value in before.targets):
            options = [preserve_format(selected), *alternatives]
        for alternative in options:
            try:
                link = alternative.execution_link()
                other = relation_key(alternative)
            except ValueError:
                continue
            identifier = relationship_id(link)
            if (identifier == relationship_id(baseline) or identifier in seen or baseline.left.source != link.left.source
                    or baseline.right.source != link.right.source or not verifier.compatible(link)):
                continue
            seen.add(identifier)
            after = verifier.outcome(link)
            both = disagreement = only_selected = only_alternative = 0
            for left, right in zip(before.targets, after.targets, strict=True):
                if left is not None and right is not None:
                    both += 1
                    disagreement += left != right
                only_selected += left is not None and right is None
                only_alternative += right is not None and left is None
            if not (disagreement or only_alternative or only_selected):
                continue
            comparisons.append({"selected_id": chosen, "alternative_id": other,
                                "alternative": alternative.model_dump(mode="json", exclude_defaults=True),
                                "both_matched_rows": both, "different_entity_rows": disagreement,
                                "only_selected_rows": only_selected, "only_alternative_rows": only_alternative})
            if len(comparisons) == PROBE_LIMIT:
                return comparisons
    return comparisons


def investigation_evidence(session, plan):
    assessment = shareable(session.assess(plan))
    probes = session.probe(plan.model_copy(update={"probes": plan.probes[:PROBE_LIMIT]}))
    contrasts = compare(session, plan)
    return {"assessment": assessment, "probes": probes, "contrasts": contrasts}


def review_payload(plan, evidence, context):
    assessment = evidence["assessment"]
    brief = {"root": assessment["root"], "blockers": [{**item, "reason": item["reason"][:160]} for item in assessment["blockers"][:6]],
             "associations": {key: facts(item, RELATION_FACTS) for key, item in list(assessment["associations"].items())[:4]},
             "mappings": {key: facts(item, OPERATION_FACTS) for key, item in list(assessment["mappings"].items())[:4]}}
    compact_nodes = {"__all__": {"evidence", "confidence"}}
    previous = plan.model_dump(mode="json", by_alias=True, exclude_defaults=True,
                               exclude={"understanding": True, "probes": True, "mappings": compact_nodes,
                                        "associations": compact_nodes, "quality": compact_nodes})
    if "uncertainties" in previous:
        previous["uncertainties"] = [text[:160] for text in previous["uncertainties"][:4]]
    governance = {key: value for key, value in context["governance"].items() if key != "unverified_variables"}
    probes = []
    for item in evidence["probes"][:3]:
        result = item["result"]
        summary = ({key: facts(value, RELATION_FACTS) for key, value in result.items()}
                   if item["type"] == "association" else facts(result, OPERATION_FACTS))
        hypothesis = {key: value for key, value in item.get("hypothesis", {}).items()
                      if key not in {"confidence", "evidence"} and value is not None and value != []}
        probes.append({"type": item["type"], "hypothesis": hypothesis, "result": summary})
    contrasts = sorted(evidence["contrasts"], key=lambda item: (-item["different_entity_rows"], -item["only_alternative_rows"]))[:3]
    return {"requirement": context["requirement"], "constraints": context["constraints"],
            "governance": governance, "previous_plan": previous, "assessment": brief,
            "probe_results": probes, "competing_assignments": contrasts}


def facts(item, allowed):
    return {key: value for key, value in item.items() if key in allowed}
