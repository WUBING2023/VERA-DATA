"""Rebind a certified foundation after a measured, reviewer-confirmed physical rename."""

from uuid import uuid4

from .autonomy_contracts import AutonomyPlan, AutonomyRequest
from .autonomy_planning import UnderstandingSession, document
from .contracts import Contract, Digest, FieldRef, Name, Note
from .foundation_review import dependent_builds
from .model import ChatModel, ModelError
from .optimization_api import OptimizationService, restore_session
from .optimization_catalog import known_definitions, persist_optimization
from .optimization_contracts import Definition
from .optimization_definitions import binding, plan_nodes, variable_key
from .sources import record_value
from .store import Conflict, canonical, digest, now


class RebindConfirmation(Contract):
    evidence_digest: Digest
    reason: Note


class RebindOpinion(Contract):
    assessment: Name
    reason: Note


def model_assessment(service, evidence):
    model = service.autonomy.model
    if not callable(getattr(model, "complete", None)):
        raise ModelError("当前部署没有用于解读字段变化的模型。")
    service.autonomy.model_policy(evidence["snapshots"])
    if (isinstance(model, ChatModel) and model.host not in {"127.0.0.1", "localhost", "::1"}
            and not service.autonomy.config.allow_expert_model_guidance):
        raise ModelError("当前部署未授权外部模型解读组织语义资料。")
    return model.complete({name: evidence[name] for name in ("candidates", "changes", "status")},
        "Return one JSON object explaining whether this is a plausible physical rename or requires a new semantic definition. "
        "Use only the typed evidence. Identical frozen values are technical evidence, never semantic authorization. "
        "Do not infer equivalence for changes in units, encoding, grain or scope.",
        "foundation_rebind_opinion", RebindOpinion, max_tokens=700)


def shape(field):
    return {key: value for key, value in field.items() if key != "path"}


def records_by_key(snapshot, keys):
    positions = {}
    if not keys or set(keys) - snapshot.fields.keys():
        return positions
    for row in snapshot.records:
        values = [record_value(row, snapshot.fields[key]) for key in keys]
        point = canonical(values)
        if None in values or point in positions:
            return {}
        positions[point] = row
    return positions


def review_rebinding(service, prior):
    request = AutonomyRequest.model_validate(prior["request"]["query"])
    sources, discovered = service.autonomy.select(tuple(prior["inputs"]), request.database_refs, 8)
    snapshots, schemas, refs, observations = service.autonomy.freeze(sources, discovered, include_unavailable=True)
    session = UnderstandingSession(snapshots, schemas, request, restore_session(prior, service.store).standards)
    work = prior["optimization"]
    definition = Definition.model_validate(work["definition"])
    plan = AutonomyPlan.model_validate(prior["approved_plan"])
    evidence = {"prior": prior["id"], "prior_digest": prior["version"]["content_digest"], "snapshots": refs,
                "impacted_datasets": sorted(dependent_builds(service.store, prior)), "candidates": [], "changes": []}
    if (refs.keys() != prior["inputs"].keys() or set(schemas) != set(refs)
            or any(len(item.records) > service.config.max_source_rows for item in snapshots.values())):
        return {**evidence, "status": "source_or_scope_changed"}, session, observations
    if (definition.groups or work.get("task_business_definitions") or work.get("constraints") or work.get("cleaning_enforce")
            or plan.probes or plan.uncertainties or plan.understanding or not service.autonomy.config.sql_plan_validation
            or any(item.op != "copy" for item in plan.mappings)
            or any(item.method != "exact" or item.supplement or item.key_preparation for item in plan.associations)
            or any(item.kind not in {"unique", "not_null", "enum", "type", "range", "compare"} for item in plan.quality)):
        return {**evidence, "status": "plan_requires_recertification"}, session, observations
    required = {source: set() for source in refs}
    for _, _, _, fields, _ in plan_nodes(plan):
        for source, names in fields.items():
            required[source].update(names)
    for variable in definition.variables:
        required[variable.field.source].add(variable.field.field)
    if any((source, name) in service.protected for source, names in required.items() for name in names):
        return {**evidence, "status": "protected_plan"}, session, observations
    for source, used in sorted(required.items()):
        before = prior["autonomy_schemas"][source]
        after = schemas[source]
        old, new = before["fields"], after["fields"]
        removed, appended = sorted(used - new.keys()), sorted(new.keys() - old.keys())
        metadata = [name for name in sorted(used & new.keys()) if shape(old[name]) != shape(new[name])]
        if not removed and not metadata:
            continue
        keys = tuple(before.get("primary_key", ()))
        stable_identity = keys == tuple(after.get("primary_key", ())) and not set(keys) & set(metadata)
        evidence["changes"].append({"source": source, "removed": removed,
            "added": [name for name in appended if (source, name) not in service.protected],
            "metadata_changed": metadata, "stable_identity": stable_identity})
        if not stable_identity or metadata:
            continue
        old_snapshot, new_snapshot = service.store.snapshot(prior["inputs"][source]), snapshots[source]
        was, current = records_by_key(old_snapshot, keys), records_by_key(new_snapshot, keys)
        if not was or len(was) > service.config.max_source_rows or not was.keys() <= current.keys():
            continue
        for former in removed:
            for present in appended:
                if (source, present) in service.protected or shape(old[former]) != shape(new[present]):
                    continue
                lhs, rhs = old_snapshot.fields[former], new_snapshot.fields[present]
                values = [canonical(record_value(was[key], lhs)) for key in was]
                agreements = sum(value == canonical(record_value(current[key], rhs))
                                 for key, value in zip(was, values, strict=True))
                if agreements == len(was) and len(set(values) - {"null"}) >= 2:
                    evidence["candidates"].append({"source": source, "before": former, "after": present,
                        "compared": agreements, "distinct_non_null": len(set(values) - {"null"}),
                        "new_identity_rows": len(current) - len(was), "identity_fields": list(keys),
                        "binding": "exact_anchored_values_and_compatible_metadata"})
    candidates = evidence["candidates"]
    if not evidence["changes"]:
        return {**evidence, "status": "unchanged" if refs == prior["inputs"] else "use_batch_refresh"}, session, observations
    changed = {(item["source"], name) for item in evidence["changes"] for name in item["removed"]}
    mapped = {(item["source"], item["before"]) for item in candidates}
    destinations = {(item["source"], item["after"]) for item in candidates}
    ready = bool(changed and changed == mapped and len(mapped) == len(destinations) == len(candidates)
                 and not any(item["metadata_changed"] for item in evidence["changes"]))
    evidence["status"] = "needs_rename_confirmation" if ready else "needs_new_semantic_definition"
    evidence["schema_digest"] = digest(schemas)
    evidence["evidence_digest"] = digest(evidence)
    return evidence, session, observations


def renamed_plan(plan, rename):
    def name(source, field):
        return rename.get((source, field), field)

    def ref(value):
        return FieldRef(source=value.source, field=name(value.source, value.field))

    links = tuple(item.model_copy(update={
        "left": ref(item.left), "right": ref(item.right),
        "pairs": tuple(pair.model_copy(update={"left": name(item.left.source, pair.left),
                                             "right": name(item.right.source, pair.right)}) for pair in item.pairs),
    }) for item in plan.associations)
    mappings = tuple(item.model_copy(update={"inputs": tuple(ref(value) for value in item.inputs)}) for item in plan.mappings)
    rules = tuple(item.model_copy(update={"fields": tuple(name(item.source, field) for field in item.fields)}) for item in plan.quality)
    return AutonomyPlan.model_validate(document(plan.model_copy(update={"associations": links, "mappings": mappings, "quality": rules})))


def prepare_rebinding(service, prior, actor, confirmation):
    evidence, session, observations = review_rebinding(service, prior)
    if evidence["status"] != "needs_rename_confirmation" or evidence["evidence_digest"] != confirmation.evidence_digest:
        raise Conflict("重绑定证据或来源批次已变更，需要重新调查。")
    if prior.get("successor_id"):
        existing = service.store.get(prior["successor_id"])
        if existing and existing.get("optimization", {}).get("semantic_rebinding", {}).get("evidence_digest") == confirmation.evidence_digest:
            return {"state": existing["state"], "id": existing["id"], "version": existing.get("version")}
        raise Conflict("已有后续基座版本，请从当前版本重新调查。")
    previous = prior["optimization"]
    rename = {(entry["source"], entry["before"]): entry["after"] for entry in evidence["candidates"]}
    prior_definition = Definition.model_validate(previous["definition"])
    if any(variable_key(item.field) not in previous["accepted"] for item in prior_definition.variables):
        raise Conflict("原基座含有未认证变量。")
    definition = prior_definition.model_copy(update={"variables": tuple(item.model_copy(update={
        "field": FieldRef(source=item.field.source, field=rename.get((item.field.source, item.field.field), item.field.field))
    }) for item in prior_definition.variables)})
    plan = renamed_plan(AutonomyPlan.model_validate(prior["approved_plan"]), rename)
    run = {key: prior[key] for key in ("owner", "request", "autonomy_organization", "autonomy_scope", "autonomy_standards")}
    run.update(id=str(uuid4()), created_at=now(), revision=1, state="collecting", events=[],
               inputs=evidence["snapshots"], observations=observations, autonomy_schemas=session.schemas)
    work = run["optimization"] = {"workflow_id": previous["workflow_id"], "parent_id": prior["id"],
        "number": previous["number"] + 1, "mode": previous["mode"], "answered": {}, "constraints": {},
        "plan_answers": {}, "plan_locks": {}, "cleaning_enforce": [], "plan_confirmations": {},
        "semantic_rebinding": evidence, "attestations": {}}
    optimizer = OptimizationService(service.autonomy)
    known = known_definitions(optimizer.catalog, run)
    for old, new in zip(prior_definition.variables, definition.variables, strict=True):
        node = variable_key(new.field)
        if old.field == new.field and node in known:
            continue
        work["attestations"][node] = {"actor": actor.name, "digest": binding(new), "reason": confirmation.reason,
                                      "rebinding_evidence": confirmation.evidence_digest,
                                      "origin": previous.get("knowledge", {}).get(variable_key(old.field))}
    chosen = optimizer.finish(run, session, definition, known, plan=plan)
    shadow = work.get("sql_validation", {}).get("shadow", {})
    if run["state"] != "awaiting_release" or shadow.get("status") != "matched":
        return {"state": "rebound_plan_requires_review", "pending": run.get("pending", []), "shadow": shadow}

    def persist(record, db):
        persist_optimization(optimizer.catalog, record, definition, chosen, known, None, db)

    saved = service.store.fork(prior, run, {"actor": actor.name, "action": "foundation_rename_prepared",
        "based_on": prior["id"], "evidence_digest": confirmation.evidence_digest, "reason": confirmation.reason}, prepare=persist)
    return {"state": saved["state"], "id": saved["id"], "version": saved["version"], "shadow": shadow}


def approved_rebinding(base, next_base, checked_schema):
    proof = next_base["optimization"].get("semantic_rebinding") or {}
    return (proof.get("prior") == base["id"] and proof.get("prior_digest") == base["version"]["content_digest"]
            and proof.get("snapshots") == next_base["inputs"] and proof.get("status") == "needs_rename_confirmation"
            and checked_schema == proof.get("schema_digest") == digest(next_base["autonomy_schemas"])
            and proof.get("evidence_digest") == digest({key: value for key, value in proof.items() if key != "evidence_digest"}))
