"""Permission-scoped read model for the five Nexus product views."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException

from .autonomy_contracts import Association, AutonomyPlan
from .autonomy_relationship import relation_key
from .conditional_governance import dependencies
from .contracts import Name
from .dataset_builder import authorized_base, base_choices, get_primary_base, model_metadata
from .exploration import wire
from .foundation_rebinding import RebindConfirmation, model_assessment, prepare_rebinding, review_rebinding
from .foundation_review import recheck_foundation
from .model import ModelError
from .sources import SourceError
from .store import Conflict, IntegrityError


EVIDENCE_FIELDS = ("matches", "left_records", "supported", "admin_evidence", "reason", "right_unique",
                   "valid", "coverage", "key_preparation")


def relationship_view(raw, assessment):
    key = relation_key(Association.model_validate(raw))
    proof = assessment.get(key, {})
    return {"id": key, "left": raw["left"], "right": raw["right"], "method": raw["method"],
            "role": raw.get("role"), "pairs": raw["pairs"], "cardinality": raw["cardinality"],
            "valid_to": raw.get("valid_to"), "competing": len(proof.get("alternatives", ())),
            "evidence": {name: proof[name] for name in EVIDENCE_FIELDS if name in proof}}


def semantic_model(base):
    work = base["optimization"]
    definitions = {(item["field"]["source"], item["field"]["field"]): item
                   for item in work["definition"]["variables"]}
    columns = {item["target"]: item for item in base["bundle"]["lineage"]["columns"]}
    result = model_metadata(base)
    fields = []
    for field in result["fields"]:
        column = columns[field["id"]]
        mapped = []
        for ref in column["inputs"]:
            key = (ref["source"], ref["field"])
            variable = definitions.get(key, {})
            node = "variable:" + ".".join(key)
            mapped.append({**ref, "meaning": variable.get("meaning"), "basis": work["accepted"].get(node),
                           "semantic": variable.get("semantic"), "unit": variable.get("unit"),
                           "knowledge": work["knowledge"].get(node)})
        fields.append({**field, "mapping": mapped, "operator": column["operator"]})
    edges = []
    for raw in base["approved_plan"]["associations"]:
        if not raw["use_for_delivery"]:
            continue
        edge = relationship_view(raw, base["assessment"]["associations"])
        edges.append({**edge, "expert_confirmed": edge["id"] in base["autonomy_confirmed"], "status": "verified"})
    entities = {}
    for item in base["approved_plan"].get("schema", ()):
        source, name = item["source"], item.get("entity")
        if name:
            entities.setdefault(name, set()).add(source)
    return {**result, "fields": fields, "relationships": edges, "root": base["approved_plan"]["root"],
            "entities": [{"id": name, "sources": sorted(sources)} for name, sources in sorted(entities.items())],
            "sources": list(base["inputs"]), "definition_digest": work["definition_digest"],
            "checked_at": base["version"]["created_at"], "quality": quality_summary(base)}


def quality_summary(run):
    return {name: run["bundle"]["quality"][name] for name in (
        "source_records", "accepted", "filtered", "quarantined", "passed", "recheck")}


def scoped_workflows(service, scope):
    owner = scope.get("owner")
    with service.store.connect() as db:
        rows = db.execute("""
            SELECT id FROM runs WHERE json_extract(document, '$.autonomy_organization') = ?
              AND json_extract(document, '$.request.purpose_ref') = ?
              AND json_type(document, '$.optimization') = 'object'
              AND json_extract(document, '$.state') NOT IN ('superseded', 'collecting')
              AND (? IS NULL OR owner = ?)
            ORDER BY rowid DESC LIMIT 40
        """, (scope["autonomy_organization"], scope["request"]["purpose_ref"], owner, owner)).fetchall()
    return [service.store.get(row[0]) for row in rows]


def source_map(service, bases, workflows, *, all_sources):
    observed = {item["source"]: item for item in service.catalog.sources()}
    config = service.autonomy
    active_inputs = {name for run in workflows for name in run.get("inputs", {})}
    names = set(observed) | config.sources.keys() if all_sources else {
        name for base in bases.values() for name in base["inputs"]} | active_inputs
    visible_fields = set().union(*(dependencies(AutonomyPlan.model_validate(base["approved_plan"])) for base in bases.values()))
    for run in workflows:
        for value in run["optimization"].get("definition", {}).get("variables", ()):
            link = value["field"]
            if value.get("sensitivity") != "restricted" and value.get("usage") != "exclude":
                visible_fields.add(f'{link["source"]}.{link["field"]}')
    result = []
    for name in sorted(names):
        item = observed.get(name, {})
        registered = config.sources.get(name)
        schema = item.get("schema", {})
        used = [base["id"] for base in bases.values() if name in base["inputs"]]
        declared = schema.get("fields", {}) or ({key: field.model_dump(mode="json")
                                                 for key, field in registered.fields.items()} if registered else {})
        fields = [{"id": key, "kind": field.get("type") or field.get("native_type"),
                   "semantic": field.get("semantic"), "description": field.get("comment") or field.get("description")}
                  for key, field in declared.items() if (name, key) not in service.protected
                  and (all_sources or f"{name}.{key}" in visible_fields)]
        current = [run for run in workflows if name in run.get("inputs", {})]
        needs_review = [run for run in current if run["state"] in {"needs_definition_review", "needs_mapping_review"}]
        understanding = "pending" if needs_review else "certified" if used else "observed" if current else None
        result.append({"id": name, "table": schema.get("table") or (registered.table if registered else None),
                       "connector": schema.get("connector") or (registered.connector if registered else None),
                       "schema": schema.get("database_schema"), "database": schema.get("database"),
                       "fields": fields, "schema_version": item.get("version"), "snapshot": item.get("snapshot_digest"),
                       "observed_at": item.get("observed_at"), "models": used, "understanding": understanding,
                       "pending": sum(len(run.get("pending", ())) for run in needs_review),
                       "state": "unavailable" if schema.get("available") is False else "governed" if used
                       else "observed" if item else "registered"})
    databases = [{"id": item.id, "connector": item.connector} for item in config.databases.values()
                 if all_sources or any(source["database"] == item.id for source in result)]
    return databases, result


def pending_relationships(workflows, visible, protected):
    result = []
    for run in workflows:
        work = run["optimization"]
        if run["state"] not in {"needs_definition_review", "needs_mapping_review"}:
            continue
        hidden = protected | {(item["field"]["source"], item["field"]["field"])
                              for item in work.get("definition", {}).get("variables", ())
                              if item.get("sensitivity") == "restricted" or item.get("usage") == "exclude"}
        investigation = work.get("investigation", {}).get("candidates", ())
        candidates = investigation or ({"plan": run.get("active_plan"), "technical": run.get("assessment", {})},)
        for candidate in candidates:
            if not candidate.get("plan"):
                continue
            for raw in candidate["plan"].get("associations", ()):
                if not raw.get("use_for_delivery"):
                    continue
                try:
                    association = Association.model_validate(raw)
                    used = dependencies(AutonomyPlan(associations=(association,)))
                    if used - visible or used & {f"{source}.{field}" for source, field in hidden}:
                        continue
                    edge = relationship_view(raw, candidate.get("technical", {}).get("associations", {}))
                except ValueError:
                    continue
                difference = candidate.get("difference", {}).get("different_entity_rows", 0)
                result.append({**edge, "status": "conflict" if difference > 0 or edge["competing"] else "uncertain",
                               "run": run["id"], "difference": difference, "candidate": candidate.get("id")})
    return list({(edge["id"], edge["run"], edge["status"]): edge for edge in result}.values())


def install_platform(app, service, identity, allowed_version):
    Identity = Annotated[object, Depends(identity)]

    def scope_for(purpose_ref, actor):
        owner = actor.name if actor.role == "requester" else None
        if (owner or actor.purposes) and purpose_ref not in actor.purposes:
            raise HTTPException(403, "该用途不在账号授权范围内。")
        return {"owner": owner, "request": {"purpose_ref": purpose_ref},
                "autonomy_organization": service.catalog.organization}

    @app.get("/v1/platform")
    def overview(purpose_ref: Name, actor: Identity):
        scope = scope_for(purpose_ref, actor)
        owner = scope["owner"]
        bases = service.available(scope)
        workflows = scoped_workflows(service, scope)
        databases, sources = source_map(service, bases, workflows, all_sources=owner is None)
        revisions = []
        for run in base_choices(service, scope, bases_only=False, limit=50):
            revisions.append({**{key: run[key] for key in ("id", "state", "created_at", "request")},
                              "version": run.get("version"), "dataset": run["builder"]["dataset"],
                              "base_version": run.get("approved_plan", {}).get("selection", {}).get("base_version")})
        impacts = []
        if owner is None:
            for run in workflows:
                impact = run.get("optimization", {}).get("catalog_impact")
                if impact and impact.get("affected_runs"):
                    impacts.append({"run": run["id"], "impact": impact})
        visible = {f'{source["id"]}.{field["id"]}' for source in sources for field in source["fields"]}
        tasks = [{"id": run["id"], "state": run["state"], "requirement": run["request"]["requirement"],
                  "mode": run["request"].get("governance_mode"), "pending": len(run.get("pending", ()))}
                 for run in workflows if run["state"] in {"needs_definition_review", "needs_mapping_review", "awaiting_release"}]
        models = []
        for base in bases.values():
            model = semantic_model(base)
            latest = next((item for item in reversed(service.store.audits(base["id"]))
                           if item.get("action") == "foundation_rechecked"), None)
            if latest is not None:
                review = latest["result"]
                model["recheck"] = {**review, "checked_at": latest["at"]} if actor.role == "reviewer" else {"status": review["status"]}
            else:
                model["recheck"] = None
            models.append(model)
        return wire({"organization": service.catalog.organization, "example": service.config.example,
                     "strict": purpose_ref in service.config.strict_purposes, "databases": databases, "sources": sources,
                     "models": models, "datasets": revisions, "impacts": impacts,
                     "governance_tasks": tasks, "pending_relationships": pending_relationships(workflows, visible, service.protected)})

    def reviewer_version(version, purpose_ref, actor):
        scope = scope_for(purpose_ref, actor)
        if actor.role != "reviewer":
            raise HTTPException(403, "由登记的治理复核人员复核来源批次。")
        base = service.store.get(str(version))
        if not base or not authorized_base(base, {**scope, "owner": base["owner"]}, service.protected):
            raise HTTPException(404, "当前用途没有这个已授权语义版本。")
        return base

    @app.post("/v1/platform/semantic-recheck/{version}")
    def recheck(version: UUID, purpose_ref: Name, actor: Identity, prepare_refresh: bool = False):
        base = reviewer_version(version, purpose_ref, actor)
        try:
            result = recheck_foundation(service, base, refresh_actor=actor if prepare_refresh else None)
        except SourceError as error:
            raise HTTPException(422, str(error)) from None
        except IntegrityError as error:
            raise HTTPException(409, str(error)) from None
        from .dataset_continuity import wake_watched_datasets

        result["watched_datasets"] = wake_watched_datasets(service, base, result, actor)
        service.store.audit(base["id"], {"actor": actor.name, "action": "foundation_rechecked",
                                         "purpose": purpose_ref, "result": result})
        return wire(result)

    @app.post("/v1/platform/semantic-rebind/{version}/preview")
    def inspect_rebind(version: UUID, purpose_ref: Name, actor: Identity, assess_with_model: bool = False):
        base = reviewer_version(version, purpose_ref, actor)
        try:
            evidence, _, _ = review_rebinding(service, base)
        except SourceError as error:
            raise HTTPException(422, str(error)) from None
        if assess_with_model and evidence.get("changes"):
            try:
                opinion, receipt = model_assessment(service, evidence)
                evidence = {**evidence, "model_opinion": opinion.model_dump(), "model_receipt": receipt}
            except ModelError as error:
                evidence = {**evidence, "model_unavailable": str(error)}
        service.store.audit(base["id"], {"actor": actor.name, "action": "foundation_rebinding_investigated",
                                        "purpose": purpose_ref, "result": evidence})
        return wire(evidence)

    @app.post("/v1/platform/semantic-rebind/{version}", status_code=201)
    def rebind(version: UUID, purpose_ref: Name, actor: Identity, body: RebindConfirmation):
        base = reviewer_version(version, purpose_ref, actor)
        try:
            return wire(prepare_rebinding(service, base, actor, body))
        except SourceError as error:
            raise HTTPException(422, str(error)) from None

    @app.get("/v1/platform/semantic-history/{version}/{field}")
    def semantic_history(version: UUID, field: Name, purpose_ref: Name, actor: Identity):
        bases = service.available(scope_for(purpose_ref, actor), (str(version),))
        if not bases:
            raise HTTPException(404, "当前用途下没有该认证范围。")
        model = semantic_model(bases[str(version)])
        selected = next((item for item in model["fields"] if item["id"] == field), None)
        if selected is None:
            raise HTTPException(404, "当前范围下没有该变量。")
        history = []
        for binding in selected["mapping"]:
            reference = binding["knowledge"]
            if not reference:
                continue
            versions = service.catalog.history(reference["key"])
            history.append({"source": binding["source"], "field": binding["field"], "versions": [
                {"version": item["version"], "status": item["status"], "basis": item["proof"]["basis"],
                 "verified_at": item["verified_at"], "semantic": item["payload"]["definition"].get("semantic")}
                for item in versions if item["payload"].get("purpose") == purpose_ref]})
        return wire(history)

    @app.get("/v1/platform/lineage/{run_id}")
    def lineage(run_id: UUID, purpose_ref: Name, actor: Identity):
        run = service.store.get(str(run_id))
        if (not run or "builder" not in run or run["autonomy_organization"] != service.catalog.organization
                or run["request"]["purpose_ref"] != purpose_ref or "version" not in run):
            raise HTTPException(404, "当前用途下没有该版本。")
        if actor.role == "requester":
            if run["owner"] != actor.name:
                raise HTTPException(404, "当前用途下没有该版本。")
            allowed_version(run["version"]["dataset"], run_id, purpose_ref, actor, "platform_lineage")
        try:
            base = get_primary_base(run, service.store, service.protected)
        except Conflict:
            raise HTTPException(403, "该版本的来源授权已不可用。") from None
        work = run["builder"]
        return wire({"version": run["version"], "snapshots": run["inputs"],
                     "columns": run["bundle"]["lineage"]["columns"],
                     "dependencies": run["bundle"]["lineage"]["builder"],
                     "quality": quality_summary(run), "rules": run["bundle"]["quality"]["rules"],
                     "grant": run.get("release"), "reviews": run["builder"].get("reviews", []),
                     "impact": work["impact"], "definition_digest": base["optimization"]["definition_digest"],
                     "planning": {"mode": run["request"]["mode"], "requirement": run["request"]["requirement"],
                                  "question": (work.get("proposal") or {}).get("question"),
                                  "first": work.get("model_receipt"), "expert_turn": work.get("expert_model_receipt"),
                                  "hypotheses": [item["reason"] for item in (work.get("proposal") or {}).get("candidates", ())],
                                  "chosen": work["options"][work["chosen"]]["reason"] if work.get("chosen") is not None else None},
                     "audit": service.store.audits(run["id"]) if actor.role == "approver" else []})
