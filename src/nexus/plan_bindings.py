"""Bind model references to an existing output mapping without changing data semantics."""


def bind_output_primary_key(session, plan):
    if session.request.targets or session.request.standard_ref or plan.standard_ref or not plan.primary_key:
        return plan
    table_key = tuple(session.schemas.get(plan.root, {}).get("primary_key", ()))
    source_key = plan.primary_key
    targets = [target.name for target in plan.proposed_targets]
    if table_key != (source_key,) or source_key in targets:
        return plan
    copies = [mapping.target for mapping in plan.mappings
              if mapping.op == "copy" and not mapping.params and len(mapping.inputs) == 1
              and (mapping.inputs[0].source, mapping.inputs[0].field) == (plan.root, source_key)]
    if len(copies) != 1 or targets.count(copies[0]) != 1 or sum(item.target == copies[0] for item in plan.mappings) != 1:
        return plan
    return plan.model_copy(update={"primary_key": copies[0]})
