"""Find approved role definitions and revalidate them for a different frozen source."""

from collections import Counter

from .autonomy_contracts import Association
from .autonomy_relationship import binding
from .autonomy_transform import canonical_kind
from .optimization_contracts import Variable
from .optimization_definitions import binding as definition_binding, field_key, variable_key


def expert_derived(asset):
    return asset["proof"]["basis"] == "expert" or (asset["kind"] == "variable" and bool(asset["upstream"]))


def namespace(session, field):
    return session.schemas.get(field.source, {}).get("fields", {}).get(field.field, {}).get("namespace")


def old_roles(catalog, run, store, protected):
    roles, origins = [], {}
    for asset in catalog.assets("variable"):
        if asset["payload"]["purpose"] != run["request"]["purpose_ref"] or asset["proof"]["basis"] != "expert":
            continue
        variable = Variable.model_validate(asset["payload"]["definition"])
        if field_key(variable.field) in protected or variable.sensitivity == "restricted" or variable.usage == "exclude":
            continue
        origin = asset["proof"].get("run_id")
        if origin not in origins:
            origins[origin] = store.get(origin) if origin else None
        source = origins[origin]
        if source is None or source["autonomy_organization"] != run["autonomy_organization"]:
            continue
        field = source["autonomy_schemas"].get(variable.field.source, {}).get("fields", {}).get(variable.field.field, {})
        roles.append((asset, variable, field.get("namespace")))
    return roles


def role_hints(roles, session, allowed, protected, *, include_sensitivity=False):
    scopes = {f"{source}.{field}": shape["namespace"] for source, schema in session.schemas.items()
              for field, shape in schema["fields"].items()
              if shape.get("namespace") in allowed and f"{source}.{field}" not in protected}
    return [{"field": field, "role": old.semantic, "namespace": origin,
             "kind": old.kind, "meaning": old.meaning, **({"sensitivity": old.sensitivity} if include_sensitivity else {})}
            for field, current in sorted(scopes.items()) for _, old, origin in roles if current == origin][:12]


def current_fk(session, field, scope, protected):
    matches = []
    for fk in session.schemas[field.source].get("foreign_keys", ()):
        target, columns = fk.get("target_source"), fk["target_fields"]
        if list(fk["fields"]) != [field.field] or len(columns) != 1 or target not in session.snapshots:
            continue
        right = {"source": target, "field": columns[0]}
        if f"{target}.{columns[0]}" in protected:
            continue
        plan = Association.model_validate({"left": field.model_dump(), "right": right})
        if namespace(session, plan.right) != scope:
            continue
        link = plan.execution_link()
        verifier = session.relationships
        if not verifier.compatible(link) or "declared_foreign_key" not in binding(link, session.schemas, session.snapshots):
            continue
        outcome = verifier.outcome(link)
        count = sum(item is not None for item in outcome.targets)
        if (count and count == len(outcome.targets) and not outcome.right_duplicate_keys
                and not outcome.comparison_limit and not outcome.exceptions):
            matches.append({"target": right, "matched": count, "rows": len(outcome.targets)})
    return matches[0] if len(matches) == 1 else None


def candidate_reason(session, item, historical, old_scope, allowed, protected, shared_count):
    scope = namespace(session, item.field)
    if field_key(item.field) in protected or item.sensitivity == "restricted" or item.usage == "exclude":
        return "restricted", None
    if not scope or scope != old_scope or scope not in allowed:
        return "business_scope_unverified", None
    if shared_count != 1:
        return "multiple_historical_definitions", None
    shape = session.schemas[item.field.source]["fields"][item.field.field]
    observed = session.snapshots[item.field.source].fields[item.field.field]
    if (item.semantic != historical.semantic or not item.semantic or item.alternatives
            or shape.get("semantic") not in (None, item.semantic)
            or item.kind != historical.kind or item.kind not in ("text", "integer")
            or canonical_kind(observed.type) != item.kind
            or any((item.unit, historical.unit, item.codes, historical.codes, item.time_role, historical.time_role,
                    shape.get("unit"), shape.get("codes")))
            or item.sensitivity != historical.sensitivity):
        return "semantic_or_type_conflict", None
    proof = current_fk(session, item.field, scope, protected)
    return ("revalidated_role" if proof else "current_foreign_key_not_verified"), proof


def revalidate_transfers(session, definition, known, roles, allowed, protected):
    protected = protected | {field_key(item.field) for item in definition.variables
                             if item.sensitivity == "restricted" or item.usage == "exclude"}
    updated, proposals, accepted = [], [], {}
    for item in definition.variables:
        key = variable_key(item.field)
        scope = namespace(session, item.field)
        candidates = [(asset, old, old_scope) for asset, old, old_scope in roles
                      if old.field.source != item.field.source and old.field.field != item.field.field
                      and ((item.semantic and old.semantic == item.semantic) or (scope and scope == old_scope))]
        scopes = Counter(old_scope for _, _, old_scope in candidates)
        if key not in known and item.field.source in session.snapshots and item.field.field in session.snapshots[item.field.source].fields:
            for asset, old, old_scope in candidates[:4]:
                reason, proof = candidate_reason(session, item, old, old_scope, allowed, protected, scopes[old_scope])
                origin = {name: asset[name] for name in ("key", "version", "digest")}
                record = {"node": key, "from_field": old.field.model_dump(), "origin": origin,
                          "scope": old_scope, "semantic": old.semantic, "status": reason}
                if proof:
                    item = old.model_copy(update={"field": item.field, "name": item.name, "key": False,
                                                  "confidence": None, "evidence": ()})
                    record.update(foreign_key=proof, binding=definition_binding(item))
                    accepted[key] = record
                proposals.append(record)
        updated.append(item)
    return definition.model_copy(update={"variables": tuple(updated)}), proposals, accepted


def stale_transfers(session, definition, known, allowed, protected):
    unresolved = set()
    for item in definition.variables:
        key = variable_key(item.field)
        previous = known.get(key)
        if not previous or not previous["upstream"]:
            continue
        scope = namespace(session, item.field)
        if (scope not in allowed or field_key(item.field) in protected or item.sensitivity == "restricted"
                or item.usage == "exclude" or not current_fk(session, item.field, scope, protected)):
            unresolved.add(key)
    return unresolved
