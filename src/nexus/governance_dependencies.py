"""Bind typed pending questions to the executable plan and the frozen inputs."""

from typing import Literal

from pydantic import Field, TypeAdapter, ValidationError

from .autonomy_contracts import Association, AutonomyPlan
from .autonomy_planning import document
from .autonomy_relationship import relation_key
from .contracts import Contract, FieldRef, Name, Note
from .knowledge_transfer import current_fk
from .optimization_contracts import Definition, Variable
from .optimization_definitions import field_key, plan_nodes
from .store import digest


class GovernanceQuestion(Contract):
    kind: Literal["business", "field_meaning", "not_null", "unique", "foreign_key_complete"]
    question: Note
    fields: tuple[FieldRef, ...] = Field(default=(), max_length=4)
    targets: tuple[Name, ...] = Field(default=(), max_length=8)


class TrackedDefinition(Definition):
    questions: tuple[GovernanceQuestion, ...] = Field(default=(), max_length=12)
    notes: tuple[Note, ...] = Field(default=(), max_length=8)


class TrackedPlan(AutonomyPlan):
    questions: tuple[GovernanceQuestion, ...] = Field(default=(), max_length=12)
    notes: tuple[Note, ...] = Field(default=(), max_length=8)


QUESTION_GUIDANCE = """
Use notes for observations, irrelevant fields, and hypothetical future failures. Use questions only for unresolved
conditions that could change this task. Use kind business for real scope, meaning, grain, policy, unit or reporting
decisions; cite the exact affected fields or output names wherever known. Field_meaning is only about one physical
field, not a wider business choice. For a current technical check use not_null or unique with one physical field, or
foreign_key_complete with the active join's left and right fields in order. Keep actual ambiguity in a question.
Leave the legacy uncertainties array empty when questions and notes suffice. Do not add properties to the contract.
"""

GROUNDED_DEFINITION_GUIDANCE = """
List physical variables for every output, active relationship (including additional keys and validity bounds),
selected grouping, and required transform. Keep such a variable even when its business meaning is unknown; use
semantic: null and the observed physical kind. Do not use an empty variables object to express uncertainty.
For a known_role_candidate that genuinely fits, retain its exact role identifier and sensitivity. Keep an actual
ambiguity if the role does not fit. Direct output copies require mappings, not group definitions.
"""

GROUNDED_PLAN_GUIDANCE = """
Map every requested output and include all relationship conditions and input operands. For required inputs absent
from the definition, understanding can name their preliminary semantics; omit it for fields already defined.
Use foreign_key_complete only under questions, never in quality or probes. Use an association probe for joins,
and the exact schema enum values for quality. Do not ask for confirmation of an explicit task condition or a
hypothetical future exception. Keep any genuine business ambiguity. A useful default test is root key uniqueness.
"""


def compact_model_context(context):
    """Keep physical fields, constraints and distinguishing observations; omit repeated hints."""
    profiles = []
    for profile in context.get("source_profiles", ()):
        fields = {}
        for name, raw in profile["fields"].items():
            facts = {key: value for key, value in raw.items() if key not in {
                "path", "text_length_bins", "numeric_signs", "numeric_magnitude_bins", "shape_counts"}
                     and value not in ({}, [], None)}
            if len(facts.get("type_counts", {})) == 1 and facts["type_counts"].get(facts.get("type")) == facts.get("count"):
                del facts["type_counts"]
            if facts.get("comment") and facts.get("description") == facts["comment"]:
                del facts["description"]
            fields[name] = facts
        profiles.append({"source": profile["source"], "record_count": profile["record_count"], "fields": fields})
    candidates = [{key: row[key] for key in ("matched", "left_records", "declared_support") if key in row} | {
        "definition": Association.model_validate(row["definition"]).model_dump(mode="json", exclude_defaults=True,
                                                                                exclude={"evidence", "confidence"})}
        for row in context.get("candidate_relationships", ())[:6]]
    result = {**context, "source_profiles": profiles, "candidate_relationships": candidates,
              "candidate_quality": list(context.get("candidate_quality", ()))[:3]}
    if "governance" in context:
        governance = dict(context["governance"])
        if "group_candidates" in governance:
            governance["group_candidates"] = [{key: value for key, value in group.items() if key != "evidence"}
                                              for group in governance["group_candidates"]]
        if "unverified_variables" in governance:
            governance["unverified_variables"] = {field_key(FieldRef.model_validate(item["field"])): item["semantic"]
                                                  for item in governance["unverified_variables"]}
        result["governance"] = governance
    return result


def complete_required_variables(session, definition, plan, restricted):
    """Expose missing physical dependencies without certifying inferred business meaning."""
    needed = {(source, field) for kind, _, item, refs, _ in plan_nodes(plan)
              if kind != "relationship" or item.use_for_delivery for source, fields in refs.items() for field in fields}
    needed.update((ref.source, ref.field) for group in definition.groups if group.selected for ref in group.fields)
    missing = needed.difference((item.field.source, item.field.field) for item in definition.variables)
    hints = {(item.source, item.field): item for item in plan.understanding}
    variables = list(definition.variables)
    added, unresolved = [], []
    names = TypeAdapter(Name)
    for source_name, field_name in sorted(missing):
        source = session.snapshots.get(source_name)
        field = source.fields.get(field_name) if source else None
        ref = {"source": source_name, "field": field_name}
        if not field or f"{source_name}.{field_name}" in restricted or len(variables) == 128:
            unresolved.append(ref)
            continue
        shape = session.schemas.get(source_name, {}).get("fields", {}).get(field_name, {})
        declared = (shape.get("semantic") or field.semantic) if field.type in {"text", "integer"} and not (
            shape.get("unit") or shape.get("codes") or field.codes) else None
        hint = hints.get((source_name, field_name))
        semantic = declared if declared and (hint is None or hint.semantic == declared) else None
        if semantic is not None:
            try:
                names.validate_python(semantic)
            except ValidationError:
                semantic = None
        reason = "declared_source_semantic" if semantic else "requires_business_definition"
        meaning = f"Declared source field {field_name}." if semantic else f"Business definition required for {field_name}."
        variable = Variable.model_validate({"field": ref, "name": field_name, "kind": field.type, "semantic": semantic,
                                             "meaning": str(shape.get("comment") or "").strip()[:600] or meaning})
        variables.append(variable)
        added.append({"field": ref, "basis": reason, "proposed_semantic": hint.semantic if hint else None})
    return Definition.model_validate({**document(definition), "variables": variables}), {
        "required_fields": [{"source": source, "field": field} for source, field in sorted(needed)],
        "added_variables": added, "unresolved_references": unresolved}


def capture(work, proposal, prefix, contract):
    value = document(proposal)
    work[prefix + "_questions"] = value.pop("questions", [])
    work[prefix + "_notes"] = value.pop("notes", [])
    return contract.model_validate(value)


def pending_definitions(work, inputs):
    return [{"id": question_id("definition", question, inputs), "reason": "dependency_question_pending",
             "stage": "semantics", "hard": False}
            for question in work.get("definition_questions", ())
            if question_id("definition", question, inputs) not in work["answered"]]


def question_id(origin, question, inputs, plan=None):
    return "dependency-question:" + digest([origin, question, inputs, document(plan) if plan is not None else None])[:24]


def referenced_nodes(plan, definition, fields, targets, outputs):
    impacts = {"mapping": [], "relationship": [], "quality": [], "group": []}
    affected = set(targets)
    for kind, key, item, sources, label in plan_nodes(plan):
        if kind == "relationship" and not item.use_for_delivery:
            continue
        referenced = {f"{source}.{column}" for source, names in sources.items() for column in names}
        if fields.isdisjoint(referenced) and (kind != "mapping" or label not in targets):
            continue
        impacts[kind].append(label if kind == "mapping" else key)
        affected.update({label} if kind == "mapping" else outputs)
    for group in definition.groups:
        if group.selected and (group.output.name in targets or
                               not fields.isdisjoint(field_key(ref) for ref in group.fields)):
            impacts["group"].append(group.id)
            affected.add(group.output.name)
    impacts["output_fields"] = sorted(affected)
    impacts["dataset"] = bool(affected)
    return impacts


def checked_fact(session, plan, assessment, item):
    if item.kind in {"not_null", "unique"} and len(item.fields) == 1:
        ref = item.fields[0]
        profile = next((row for row in session.profiles if row["source"] == ref.source), None)
        if profile and (stats := profile["fields"].get(ref.field)):
            count, nonempty, distinct = profile["record_count"], stats["count"], stats["distinct_count"]
            result = count > 0 and (nonempty == count if item.kind == "not_null" else distinct == nonempty == count)
            return result, {"rows": count, "non_null": nonempty, "distinct": distinct}
    if item.kind == "foreign_key_complete" and len(item.fields) == 2:
        checks = []
        for link in plan.associations:
            if not link.use_for_delivery or (link.left, link.right) != item.fields:
                continue
            try:
                checks.append(assessment["associations"].get(relation_key(link), {}))
            except ValueError:
                continue
        if len(checks) == 1:
            proof = checks[0]
            count = proof.get("matches", 0)
            result = (count > 0 and count == proof.get("left_records") and proof.get("supported")
                      and "declared_foreign_key" in proof.get("admin_evidence", ())
                      and not proof.get("comparison_limited") and not proof.get("exceptions"))
            return bool(result), {"rows": proof.get("left_records"), "matched": count,
                                  "identity": proof.get("admin_evidence", []), "assessment_reason": proof.get("reason")}
    return False, {}


def assess_questions(session, plan, definition, assessment, work, inputs, protected=()):
    outputs = {item["name"] for item in assessment["targets"]}
    explicit = bool(session.request.targets or session.request.standard_ref)
    questions, pending = [], []
    for origin in ("definition", "plan"):
        for raw in work.get(origin + "_questions", ()):
            item = GovernanceQuestion.model_validate(raw)
            fields = {field_key(ref) for ref in item.fields}
            targets = set(item.targets)
            known = all(ref.source in session.snapshots and ref.field in session.snapshots[ref.source].fields
                        for ref in item.fields) and targets <= outputs
            affected = referenced_nodes(plan, definition, fields, targets, outputs)
            key = question_id(origin, raw, inputs, plan if origin == "plan" else None)
            stage = "semantics" if origin == "definition" else "dataset"
            status, hard, evidence = "business_review", False, {}
            if not known or fields.intersection(protected):
                status, hard = "unknown_or_restricted_dependency", True
            elif item.kind in {"unique", "not_null", "foreign_key_complete"}:
                passed, evidence = checked_fact(session, plan, assessment, item)
                status, hard = ("verified_on_snapshot", False) if passed else ("physical_fact_unproven", True)
            elif key in work["answered"]:
                status = "confirmed_by_expert"
            elif (explicit and item.kind == "field_meaning" and len(fields) == 1 and not targets
                  and not affected["dataset"] and not affected["relationship"] and not affected["quality"]):
                status = "deferred_outside_output"
            elif not affected["dataset"]:
                affected["dataset"] = True
                affected["output_fields"] = sorted(outputs)
            questions.append({"id": key, "origin": origin, **raw, "status": status, "dependencies": affected, "evidence": evidence})
            if status in {"business_review", "unknown_or_restricted_dependency", "physical_fact_unproven"}:
                pending.append({"id": key, "stage": stage, "reason": status, "hard": hard, "text": item.question})
    return questions, pending


def plan_requirements(plan, definition, assessment, accepted, required, pending):
    outputs = {item["name"] for item in assessment["targets"]}
    return {"required_definitions_present": not (required - accepted.keys()),
            "selected_groups_defined": all(not group.selected or "group:" + group.id in accepted for group in definition.groups),
            "output_fields": sorted(outputs),
            "has_executable_mappings": bool(outputs) and all(sum(item.target == target for item in plan.mappings) == 1
                                                               for target in outputs),
            "active_relationships": sum(item.use_for_delivery for item in plan.associations),
            "verified_quality_rules": sum(bool(item["supported"]) for item in assessment["quality"].values()),
            "primary_key": assessment["primary_key"], "unresolved_checks": len(pending)}


def bind_declared_foreign_key_labels(session, definition, allowed, restricted):
    """Distinguish the declared source role from an equally named registry identifier."""
    protected = restricted | {field_key(item.field) for item in definition.variables
                              if item.sensitivity == "restricted" or item.usage == "exclude"}
    bindings, variables = [], []
    for item in definition.variables:
        ref = item.field
        shape = session.schemas.get(ref.source, {}).get("fields", {}).get(ref.field, {})
        declared, scope = shape.get("semantic"), shape.get("namespace")
        if (declared and item.semantic and item.semantic != declared and scope in allowed and field_key(ref) not in protected
                and item.kind in {"text", "integer"} and ref.source in session.snapshots
                and ref.field in session.snapshots[ref.source].fields
                and session.snapshots[ref.source].fields[ref.field].type == item.kind
                and not (item.alternatives or item.unit or item.codes or item.time_role or shape.get("unit") or shape.get("codes"))):
            proof = current_fk(session, ref, scope, protected)
            if proof:
                right = proof["target"]
                target = session.schemas[right["source"]]["fields"][right["field"]]
                if target.get("semantic") == item.semantic:
                    bindings.append({"field": document(ref), "model_semantic": item.semantic, "declared_semantic": declared,
                                     "namespace": scope, "current_foreign_key": proof})
                    item = item.model_copy(update={"semantic": declared,
                        "meaning": shape.get("comment") or "Declared role: " + declared})
        variables.append(item)
    return definition.model_copy(update={"variables": tuple(variables)}), bindings
