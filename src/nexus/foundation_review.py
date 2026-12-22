"""Check a released semantic path against new source observations without releasing data."""

from uuid import uuid4

from .autonomy_contracts import AutonomyPlan, AutonomyRequest
from .autonomy_planning import UnderstandingSession
from .autonomy_relationship import relation_key
from .optimization_api import OptimizationService, approval_signatures, restore_session
from .optimization_catalog import active_release_asset, known_definitions, persist_optimization
from .optimization_contracts import Definition
from .optimization_definitions import children, definition_value, plan_nodes, semantic_schemas
from .intelligence import dependency_fingerprint
from .store import Conflict, IntegrityError, digest, now


PROFILE_FIELDS = ("null_count", "distinct_count", "type_counts", "numeric_magnitude_bins")


def dependent_builds(store, base):
    with store.connect() as db:
        rows = db.execute("""SELECT id FROM runs WHERE owner = ?
            AND json_extract(document, '$.autonomy_organization') = ?
            AND json_extract(document, '$.request.purpose_ref') = ?
            AND (json_extract(document, '$.approved_plan.selection.base_version') = ?
              OR json_extract(document, '$.approved_plan.selection.compose_with') = ?
              OR EXISTS (SELECT 1 FROM json_each(document, '$.approved_plan.selection.federation')
                         WHERE json_extract(value, '$.base_version') = ?))
            AND json_extract(document, '$.state') IN ('released', 'awaiting_release')""",
            (base["owner"], base["autonomy_organization"], base["request"]["purpose_ref"], base["id"], base["id"], base["id"]))
        return {"dataset:" + str(row[0]) for row in rows}


def field_changes(previous, current, refs):
    def fields(session):
        return {f'{profile["source"]}.{field}': {"records": profile["record_count"], **{
            key: shape.get(key) for key in PROFILE_FIELDS}} for profile in session.profiles
            for field, shape in profile["fields"].items() if f'{profile["source"]}.{field}' in refs}

    old, new = fields(previous), fields(current)
    return [{"field": key, "previous": old[key], "current": new[key]}
            for key in sorted(old.keys() & new.keys()) if old[key] != new[key]]


def recheck_foundation(service, base, *, refresh_actor=None):
    if (digest(base["approved_plan"]) != base["approved_plan_digest"]
            or digest(base["bundle"]) != base["version"]["content_digest"]):
        raise IntegrityError("已发布语义范围的内容指纹不一致。")
    request = AutonomyRequest.model_validate(base["request"]["query"])
    sources, discovered = service.autonomy.select(tuple(base["inputs"]), request.database_refs, 8)
    snapshots, schemas, refs, observations = service.autonomy.freeze(sources, discovered, include_unavailable=True)
    impacted = {asset for item in observations.values() for asset in item["impacted_datasets"]}
    impacted = [key for key in sorted(impacted) if key.startswith("dataset:")
                and (run := service.store.get(key.removeprefix("dataset:")))
                and run["owner"] == base["owner"] and run["request"]["purpose_ref"] == base["request"]["purpose_ref"]]
    if refs != base["inputs"]:
        impacted = sorted(set(impacted) | dependent_builds(service.store, base))
    result = {"base_version": base["id"], "base_digest": base["version"]["content_digest"],
              "previous_snapshots": base["inputs"], "snapshots": refs, "schema_digest": digest(schemas),
              "batches": {source: observations[source]["batch"] for source in observations}, "model_calls": 0,
              "impacted_datasets": impacted}
    plan = AutonomyPlan.model_validate(base["approved_plan"])
    required = {}
    for kind, _, operation, fields, _ in plan_nodes(plan):
        if kind == "relationship" and not operation.use_for_delivery:
            continue
        for source, selected in fields.items():
            required.setdefault(source, set()).update(selected)
    changes = [source for source, fields in required.items()
               if source not in refs or dependency_fingerprint(schemas[source], fields)
               != dependency_fingerprint(base["autonomy_schemas"][source], fields)]
    if changes or set(refs) != set(base["inputs"]):
        return {**result, "status": "schema_changed", "affected_sources": sorted(set(changes) | (base["inputs"].keys() - refs)),
                "relationships": [], "profile_changes": []}
    if refs == base["inputs"]:
        return {**result, "status": "unchanged", "relationships": [], "profile_changes": []}
    if any(len(snapshot.records) > service.config.max_source_rows for snapshot in snapshots.values()):
        return {**result, "status": "inspection_limit", "relationships": [], "profile_changes": []}

    previous = restore_session(base, service.store, effective=True)
    work = base["optimization"]
    definition = Definition.model_validate(work["definition"])
    variables = tuple(item for item in definition.variables
                      if item.field.field in schemas.get(item.field.source, {}).get("fields", {}))
    effective = semantic_schemas(schemas, definition.model_copy(update={"variables": variables}), work["accepted"])
    current = UnderstandingSession(snapshots, effective, request, previous.standards)
    checked = current.assess(plan)
    hard = [item["reason"] for item in checked["blockers"] if item["hard"]]
    shadow = None
    if service.autonomy.config.sql_plan_validation:
        from .plan_validation import check_plan, compare_shadow

        validation, projection = check_plan(current, plan, {f"{source}.{field}" for source, field in service.protected})
        hard.extend(item["code"] for item in validation["issues"])
        shadow = compare_shadow(current, projection) if projection else {
            "status": "not_run", "reason": validation.get("shadow_subset", "static_validation_failed")}
        if shadow["status"] in {"mismatch", "failed"}:
            hard.append("shadow_recheck_failed")
    relationships = []
    for link in plan.associations:
        if not link.use_for_delivery:
            continue
        key = relation_key(link)
        old, new = base["assessment"]["associations"].get(key, {}), checked["associations"].get(key, {})
        facts = ("valid", "matches", "left_records", "coverage", "reason")
        relationships.append({"id": key, "role": link.role, "left": link.left.source, "right": link.right.source,
                              "previous": {name: old.get(name) for name in facts},
                              "current": {name: new.get(name) for name in facts},
                              "requires_review": bool(not new.get("valid") or new.get("exceptions") or new.get("alternatives")
                                  or (new.get("coverage") or 0) < (old.get("coverage") or 0))})
    fields = {f"{source}.{field}" for source, names in required.items() for field in names}
    profiles = field_changes(previous, current, fields)
    status = "review_needed" if hard or any(item["requires_review"] for item in relationships) else "technically_verified"
    result.update(status=status, blockers=sorted(set(hard)), relationships=relationships,
                  profile_changes=profiles[:80], profile_changes_count=len(profiles), shadow=shadow)
    if refresh_actor and status == "technically_verified":
        raw = UnderstandingSession(snapshots, schemas, request, previous.standards)
        result["foundation_refresh"] = prepare_refresh(service, base, raw, refs, observations, refresh_actor)
    return result


def prepare_refresh(builder, prior, session, refs, observations, actor):
    """Prepare a new approval using the original contract and the independently rechecked batch."""
    store = builder.store
    if prior.get("successor_id"):
        existing = store.get(prior["successor_id"])
        if existing and existing["inputs"] == refs and existing["optimization"].get("batch_refresh") == prior["id"]:
            return {"status": existing["state"], "run": existing["id"], "model_calls": 0}
        return {"status": "use_latest_foundation", "model_calls": 0}
    previous = prior["optimization"]
    plan = AutonomyPlan.model_validate(prior["approved_plan"])
    request = prior["request"]
    if (request.get("automation") != "fully_ai" or request.get("governance_mode") == "strict"
            or request["purpose_ref"] in builder.config.strict_purposes or previous.get("task_business_definitions")
            or previous.get("constraints") or previous.get("cleaning_enforce") or plan.probes or plan.uncertainties
            or any(item.op != "copy" for item in plan.mappings)
            or any(item.method != "exact" or item.supplement or item.key_preparation for item in plan.associations)
            or any(item.kind not in {"unique", "not_null", "enum"} for item in plan.quality)):
        return {"status": "foundation_refresh_needs_review", "model_calls": 0}
    run = {key: prior[key] for key in ("owner", "request", "autonomy_organization", "autonomy_scope", "autonomy_standards")}
    run.update(id=str(uuid4()), created_at=now(), revision=1, state="collecting", events=[],
               inputs=refs, observations=observations, autonomy_schemas=session.schemas)
    work = run["optimization"] = {"workflow_id": previous["workflow_id"], "parent_id": prior["id"],
        "number": previous["number"] + 1, "mode": previous["mode"], "batch_refresh": prior["id"],
        "attestations": {}, "answered": {}, "constraints": {}, "plan_answers": {}, "plan_locks": {},
        "cleaning_enforce": [], "plan_confirmations": {}}
    definition = Definition.model_validate(previous["definition"])
    optimizer = OptimizationService(builder.autonomy)
    known = known_definitions(optimizer.catalog, run)
    if any(node not in known or node not in previous["accepted"]
           or known[node]["payload"]["definition"] != definition_value(item) for node, item in children(definition).items()):
        return {"status": "foundation_refresh_needs_certified_definitions", "model_calls": 0}
    signatures = approval_signatures(plan, definition, run)
    prior_nodes = {item["id"] for item in prior["assessment"]["blockers"] if not item["hard"]}
    work["plan_confirmations"] = {key: signatures[key] for key in prior.get("autonomy_confirmed", ())
                                  if key in signatures and key in prior_nodes}
    chosen = optimizer.finish(run, session, definition, known, plan=plan)
    if run["state"] != "awaiting_release" or run["approved_plan"] != prior["approved_plan"]:
        return {"status": "foundation_refresh_needs_review", "model_calls": 0,
                "blockers": sorted({item["reason"] for item in run.get("pending", ())})}

    def persist(record, db):
        active_release_asset(prior, db)
        persist_optimization(optimizer.catalog, record, definition, chosen, known, None, db)

    try:
        saved = store.fork(prior, run, {"actor": actor.name, "action": "foundation_batch_prepared",
                                      "based_on": prior["id"], "model_calls": 0}, prepare=persist)
    except Conflict:
        return {"status": "foundation_refresh_state_changed", "model_calls": 0}
    return {"status": saved["state"], "run": saved["id"], "model_calls": 0}
