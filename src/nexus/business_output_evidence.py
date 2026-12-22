"""Check a copied lookup identifier against the output the user actually requested."""

import re

from .autonomy_planning import declared_targets, document, recognized_kind
from .business_planning import OperationalMeaning, explicit_copy_reply, named_outputs, relationship_time_scope
from .conditional_governance import association_refs
from .contracts import FieldRef
from .optimization_definitions import field_key


def output_wording(requirement, name):
    matches = list(re.finditer(r"(?<![\w-])`?" + re.escape(name) + r"`?(?![\w-])",
                               requirement, flags=re.ASCII))
    if len(matches) != 1:
        return None
    alias, = matches
    after = re.match(r"\s*(?:为|是|表示|[:：])\s*([^，。；;！？\n]{5,40})", requirement[alias.end():])
    if after:
        wording = after[1].strip()
        return (wording,) if re.fullmatch(r"[\u3400-\u9fff]{5,30}", wording) else None
    before = re.search(r"[\u3400-\u9fff]{5,30}$", requirement[:alias.start()].rstrip())
    if not before:
        return None
    return tuple(before[0][-length:] for length in range(len(before[0]), 4, -1))


def source_fact(reply):
    return reply["audience"] == "fact" and reply["authority"] == "steward" and reply["applicability"] == "this_source"


def requested_root_issues(service, base, draft, evidence):
    """Detect a lookup-only draft that omits an independently witnessed event source."""
    plan = draft.plan
    if (not service.autonomy.config.bind_output_keys or len(base.snapshots) < 2 or draft.grain != "source_record"
            or plan.primary_key != "record_id" or any(link.use_for_delivery for link in plan.associations)
            or plan.standard_ref or base.request.targets or base.request.standard_ref):
        return []
    wording = output_wording(base.request.requirement, plan.primary_key)
    if not wording:
        return []
    roots = set()
    for reply in evidence:
        if not source_fact(reply):
            continue
        source = reply["source"]
        keys = base.schemas.get(source, {}).get("primary_key", ())
        if len(keys) != 1:
            continue
        key, = keys
        if key not in reply["fields"] or f"{source}.{key}" in service.restricted:
            continue
        statement = explicit_copy_reply(key, reply)
        if not statement or re.search(r"不是|并非|例外|可能|仅当", statement):
            continue
        clause = statement[len(key):].replace("原始", "")
        if any(phrase.replace("原始", "") in clause for phrase in wording if len(phrase.replace("原始", "")) >= 5):
            roots.add(source)
    if len(roots) == 1 and plan.root not in roots:
        return [{"code": "requested_record_source_not_used", "node": "root", "source": next(iter(roots))}]
    return []


def repair_witnessed_copy(service, base, draft, evidence, log):
    """Rebind a lookup-key copy only when one scoped definition identifies the requested value."""
    plan = draft.plan
    if (not service.autonomy.config.bind_output_keys or draft.unresolved or plan.standard_ref
            or base.request.targets or base.request.standard_ref or not evidence):
        return draft, []
    keys = {ref for link in plan.associations if link.use_for_delivery for ref in association_refs(link)}
    lookup_sources = {link.right.source for link in plan.associations if link.use_for_delivery}
    targets, _, _, _ = declared_targets(base.request, plan, base.standards)
    target_info = {item.name: item for item in targets}
    output_names = named_outputs(base.request)
    fields, repairs, issues = list(draft.fields), {}, []
    mappings = []
    for mapping in plan.mappings:
        mappings.append(mapping)
        target = target_info.get(mapping.target)
        if (mapping.target == plan.primary_key or mapping.target not in output_names or not target
                or target.unit or target.enum or mapping.op != "copy" or mapping.params or len(mapping.inputs) != 1):
            continue
        current, = mapping.inputs
        if current.source not in lookup_sources or field_key(current) not in keys:
            continue
        wording = output_wording(base.request.requirement, target.name)
        if not wording:
            continue
        required_scope = relationship_time_scope(wording[0])
        statements = {}
        conflicting_scope = False
        for reply in evidence:
            if reply["source"] != current.source or not source_fact(reply):
                continue
            for field in reply["fields"]:
                statement = explicit_copy_reply(field, reply)
                if not statement:
                    continue
                clause = statement[len(field):]
                literal = next((text for text in wording if text in clause), None)
                if literal is None:
                    continue
                witnessed_scope = relationship_time_scope(clause)
                if (len(witnessed_scope) > 1 or (witnessed_scope == {"previous"} and required_scope != {"previous"})
                        or (witnessed_scope == {"current"} and required_scope == {"previous"})
                        or re.search(r"不是|并非|例外|某些|仅当|可能|看情况|有时|通常|不一定", clause)):
                    conflicting_scope = True
                    continue
                statements[field] = (literal, statement, reply)
        if current.field in statements or (not statements and not conflicting_scope):
            continue
        if not statements:
            issues.append({"code": "requested_copy_evidence_scope_conflict", "node": "mappings." + target.name})
            continue
        if len(statements) != 1:
            issues.append({"code": "requested_copy_has_competing_definitions", "node": "mappings." + target.name,
                           "candidate_count": len(statements)})
            continue
        field, (literal, statement, reply) = next(iter(statements.items()))
        new_ref = FieldRef(source=current.source, field=field)
        source = base.snapshots[current.source]
        shape = base.schemas[current.source]["fields"].get(field, {})
        present = source.fields.get(field)
        if (not present or field_key(new_ref) in keys | service.restricted or shape.get("unit")
                or recognized_kind(target.kind) != present.type):
            issues.append({"code": "requested_copy_needs_safe_projection", "node": "mappings." + target.name})
            continue
        semantic = shape.get("semantic") or field
        revised = OperationalMeaning(source=current.source, field=field, semantic=semantic,
                                     meaning=statement, kind=target.kind, quote=statement)
        fields = [item for item in fields if (item.source, item.field) != (current.source, field)]
        fields.append(revised)
        mappings[-1] = mapping.model_copy(update={"inputs": (new_ref,), "confidence": None, "evidence": ()})
        repairs[target.name] = target.model_copy(update={"semantic": semantic, "description": statement})
        log.setdefault("witnessed_output_repairs", []).append({
            "output": target.name, "prior": document(current), "bound": document(new_ref), "requirement_phrase": literal,
            "source_snapshot": reply["snapshot"], "reply": reply["id"], "statement": statement})
    if not repairs:
        return draft, issues
    plan = plan.model_copy(update={"proposed_targets": tuple(repairs.get(item.name, item) for item in plan.proposed_targets),
                                  "mappings": tuple(mappings)})
    return draft.model_copy(update={"plan": plan, "fields": tuple(fields)}), issues
