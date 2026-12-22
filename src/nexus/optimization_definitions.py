"""Measure semantic proposals and compile approved governance decisions."""

from collections import defaultdict

from .autonomy_contracts import AutonomyPlan
from .autonomy_measurement import measure_mapping
from .autonomy_planning import declared_targets, document, mapping_key, quality_key
from .autonomy_relationship import relation_key
from .autonomy_transform import canonical_kind, compile_mapping, unit_id
from .optimization_contracts import Definition, VARIABLE_ATTRIBUTES
from .store import digest


def field_key(ref):
    return f"{ref.source}.{ref.field}"


def variable_key(ref):
    return "variable:" + field_key(ref)


def group_key(group):
    return "group:" + group.id


def definition_value(item):
    return item.model_dump(mode="json", exclude={"confidence", "evidence", "alternatives"})


def identity(variable):
    return {key: value for key, value in definition_value(variable).items()
            if key not in {"name", "meaning", "usage"}}


def children(definition):
    return {**{variable_key(item.field): item for item in definition.variables},
            **{group_key(item): item for item in definition.groups}}


def binding(item):
    return digest(document(item))


def compact_refs(fields):
    sources = defaultdict(set)
    for field in fields:
        sources[field.source].add(field.field)
    return {name: sorted(columns) for name, columns in sources.items()}


def same_unit(left, right):
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        return unit_id(left) == unit_id(right)
    except ValueError:
        return left.strip().casefold() == right.strip().casefold()


def blocker(items, key, stage, reason, *, hard=False, text=None):
    items.append({"id": key, "stage": stage, "reason": reason, "hard": hard,
                  **({"text": text} if text else {})})


def annotations(session, variable):
    source = variable.field.source
    field = variable.field.field
    profile = next((item["fields"].get(field) for item in session.profiles if item["source"] == source), None)
    physical = session.schemas.get(source, {}).get("fields", {}).get(field, {})
    return profile or {}, physical


def assess_definition(session, definition, work, restricted, known, *, authoritative_labels=False, stale_transfers=()):
    accepted, checks, pending = {}, {}, []
    trusted = work.get("attestations", {})
    variables = {field_key(item.field): item for item in definition.variables}
    if not variables:
        blocker(pending, "definition:variables", "variables", "no_variable_definitions", hard=True)
    for item in definition.variables:
        key = variable_key(item.field)
        mark = trusted.get(key)
        certified = bool(mark and mark["digest"] == binding(item))
        transfer = work.get("transfer_proofs", {}).get(key)
        transferred = bool(transfer and transfer["binding"] == binding(item))
        profile, physical = annotations(session, item)
        prior = known.get(key)
        previous = prior["payload"]["definition"] if prior else None
        matches_prior = previous == definition_value(item)
        system_restricted = field_key(item.field) in restricted
        stage, reason, hard = "variables", None, False
        checked = 0
        if not profile:
            stage, reason, hard = "schema", "unknown_source_field", True
        else:
            target = {"name": item.name, "kind": item.kind if item.kind != "enum" else "text",
                      "enum": [], "nullable": True}
            measured = measure_mapping({"target": item.name, "op": "cast", "inputs": [document(item.field)]},
                                       target, session.snapshots, session.schemas)
            checked = measured["converted"]
            if profile["count"] and not checked:
                stage, reason, hard = "schema", "variable_type_incompatible", True
            elif item.semantic is None or item.alternatives:
                stage, reason = "semantics", "ambiguous_variable"
            elif key in stale_transfers and not certified:
                stage, reason = "semantics", "transferred_role_requires_current_evidence"
            elif previous and not matches_prior and not certified:
                stage, reason = "semantics", "contradicts_verified_definition"
            elif not (certified or matches_prior or transferred):
                label_ok = profile.get("semantic") == item.semantic
                unit_ok = not (item.unit or profile.get("unit")) or same_unit(item.unit, profile.get("unit"))
                codebook = physical.get("codes") or session.snapshots[item.field.source].fields[item.field.field].codes
                codes_ok = not item.codes or bool(codebook and all(codebook.get(k) == v for k, v in item.codes.items()))
                declared_text_or_integer = (authoritative_labels and item.kind in {"text", "integer"}
                                            and canonical_kind(profile["type"]) == item.kind
                                            and not (item.unit or profile.get("unit") or item.codes or codebook or item.time_role)
                                            and checked == profile["count"] and checked > 0)
                enough_confidence = declared_text_or_integer or (item.confidence is not None and item.confidence >= 0.85)
                if (not label_ok or not unit_ok or not codes_ok or item.time_role or measured["invalid"]
                        or not enough_confidence):
                    stage, reason = "semantics", "business_definition_unverified"
                elif item.sensitivity == "restricted" or system_restricted:
                    stage, reason = "sensitivity", "sensitive_variable_needs_review"
                elif work["mode"] == "hybrid" and (item.key or item.usage == "identifier"):
                    stage, reason = "variables", "key_variable_needs_review"
        if reason:
            blocker(pending, key, stage, reason, hard=hard)
        else:
            accepted[key] = "expert" if certified else "catalog" if matches_prior else "transfer" if transferred else "verifier"
        checks[key] = {"field": document(item.field), "tested_type_rows": checked, "observed_type": profile.get("type"),
                       "non_missing": profile.get("count", 0), "distinct": profile.get("distinct_count", 0),
                       "declared_unit": profile.get("unit"), "declared_semantic": profile.get("semantic"),
                       "declared_primary_key": physical.get("primary_key", False),
                       "reported_confidence": item.confidence, "restricted_by_policy": system_restricted,
                       "supported": key in accepted, "basis": accepted.get(key)}

    for item in definition.groups:
        key = group_key(item)
        prior = known.get(key)
        mark = trusted.get(key)
        certified = bool(mark and mark["digest"] == binding(item))
        matches_prior = bool(prior and prior["payload"]["definition"] == definition_value(item))
        inputs = [field_key(ref) for ref in item.fields]
        matches = all("variable:" + name in accepted for name in inputs)
        selected = item.selected
        validation, reason, hard = None, None, False
        if selected:
            if any(name not in variables for name in inputs):
                reason, hard = "group_inputs_need_definitions", True
            elif any(name in restricted or variables[name].sensitivity == "restricted"
                     or variables[name].usage == "exclude" for name in inputs):
                reason, hard = "group_uses_restricted_field", True
            else:
                mapping = document(item.mapping())
                target = document(item.output)
                try:
                    compile_mapping(mapping, target)
                    if len({ref.source for ref in item.fields}) == 1:
                        validation = measure_mapping(mapping, target, session.snapshots, session.schemas)
                except ValueError:
                    reason, hard = "invalid_group_operation", True
                if validation is not None and not validation.get("converted") and validation.get("checked"):
                    reason, hard = "group_conversion_has_no_valid_values", True
                if not reason:
                    if item.alternatives:
                        reason = "ambiguous_grouping"
                    elif not matches:
                        reason = "group_inputs_unverified"
                    elif prior and not (matches_prior or certified):
                        reason = "grouping_changes_verified_definition"
                    elif not (matches_prior or certified):
                        original = variables[inputs[0]]
                        direct = (item.operation == "copy" and len(inputs) == 1 and validation and validation.get("supported")
                                  and (item.output.semantic or item.output.name) == original.semantic
                                  and item.confidence is not None and item.confidence >= 0.85)
                        if direct:
                            accepted[key] = "verifier"
                    if reason is None and key not in accepted and not (certified or matches_prior):
                        reason = "grouping_requires_business_definition"
        if reason:
            blocker(pending, key, "groups", reason, hard=hard)
        elif selected and key not in accepted:
            accepted[key] = "expert" if certified else "catalog"
        checks[key] = {"fields": [document(ref) for ref in item.fields], "selected": selected,
                       "observed_distinct_by_field": {field_key(ref): annotations(session, variables[field_key(ref)])[0].get(
                           "distinct_count", 0) for ref in item.fields if field_key(ref) in variables},
                       "validation": validation, "supported": key in accepted, "basis": accepted.get(key),
                       "reported_confidence": item.confidence}

    for text in definition.uncertainties:
        key = "definition-question:" + digest(text)[:24]
        if key not in work.get("answered", {}):
            blocker(pending, key, "semantics", "business_question", text=text)
    if work["mode"] == "confirmation" and not work.get("definition_confirmation"):
        blocker(pending, "definition:checkpoint", "variables", "automation_mode_requests_confirmation")
    if work["mode"] == "expert_led" and not work.get("expert_definition"):
        blocker(pending, "definition:expert", "variables", "expert_definition_required", hard=True)
    if work.get("proposed_removals"):
        blocker(pending, "definition:removal", "groups", "group_removal_requires_confirmation")
    return checks, accepted, pending


def apply_definition_section(previous, incoming, stage):
    old = document(previous)
    allowed = {"groups", "uncertainties"} if stage == "groups" else {"variables", "uncertainties"}
    if not incoming or set(incoming) - allowed:
        raise ValueError("变更包含当前阶段以外的字段。")
    if stage in VARIABLE_ATTRIBUTES and "variables" in incoming:
        candidate = Definition.model_validate({**old, **incoming})
        by_ref = {field_key(item.field): item for item in candidate.variables}
        if set(by_ref) != {field_key(item.field) for item in previous.variables}:
            raise ValueError("请在变量阶段增减变量。")
        attributes = VARIABLE_ATTRIBUTES[stage]
        incoming = dict(incoming)
        incoming["variables"] = [
            {**document(item), **{key: document(by_ref[field_key(item.field)])[key] for key in attributes}}
            for item in previous.variables
        ]
    return Definition.model_validate({**old, **incoming})


def semantic_schemas(schemas, definition, accepted):
    effective = {key: {**value, "fields": {field: dict(item) for field, item in value["fields"].items()}}
                 for key, value in schemas.items()}
    for variable in definition.variables:
        if variable_key(variable.field) not in accepted:
            continue
        fields = effective[variable.field.source]["fields"]
        shape = fields[variable.field.field]
        shape.update(semantic=variable.semantic, comment=variable.meaning)
        if variable.unit is not None:
            shape["unit"] = variable.unit
        if variable.codes:
            shape["codes"] = variable.codes
    return effective


def compile_groups(session, plan, definition):
    selected = [item for item in definition.groups if item.selected]
    if not selected:
        return plan, []
    targets, primary, registered, _ = declared_targets(session.request, plan, session.standards)
    by_name = {item.name: item for item in targets}
    changed, problems = {}, []
    for group in selected:
        target = group.output
        if target.name == primary:
            blocker(problems, group_key(group), "groups", "group_cannot_replace_primary_key", hard=True)
            continue
        old = by_name.get(target.name)
        if old is None and not (registered or session.request.targets) and primary:
            by_name[target.name] = target
        elif old is None or (canonical_kind(old.kind), old.unit, old.enum) != (canonical_kind(target.kind), target.unit, target.enum):
            blocker(problems, group_key(group), "groups", "group_differs_from_target_contract", hard=True)
            continue
        changed[target.name] = group.mapping()
    mapped = [item for item in plan.mappings if item.target not in changed]
    update = {"mappings": [*mapped, *changed.values()]}
    if not (registered or session.request.targets):
        update["proposed_targets"] = list(by_name.values())
    return AutonomyPlan.model_validate({**document(plan), **update}), problems


def plan_nodes(plan):
    if plan is None:
        return []
    entries = [("mapping", mapping_key(item), item, compact_refs(item.inputs), item.target) for item in plan.mappings]
    for item in plan.associations:
        fields = compact_refs((item.left, item.right))
        for pair in (*item.pairs, *item.supplement):
            fields[item.left.source].append(pair.left)
            fields[item.right.source].append(pair.right)
        if item.valid_to:
            fields[item.right.source].append(item.valid_to)
        try:
            key = relation_key(item)
        except ValueError:
            key = "unsupported_association:" + digest(document(item))[:24]
        entries.append(("relationship", key, item, fields, key))
    for item in plan.quality:
        fields = {item.source: list(item.fields)}
        if item.kind in {"reference", "cross_source_compare"} and isinstance(item.params.get("target_source"), str):
            names = item.params.get("target_fields")
            if isinstance(names, list) and all(isinstance(name, str) for name in names):
                fields.setdefault(item.params["target_source"], []).extend(names)
        entries.append(("quality", quality_key(item), item, fields, quality_key(item)))
    return entries


def plan_stage(key, plan):
    for kind, node, _, _, _ in plan_nodes(plan):
        if node == key:
            return {"mapping": "mappings", "relationship": "associations", "quality": "quality"}[kind]
    return "dataset"
