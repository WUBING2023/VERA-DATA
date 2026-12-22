"""Autonomous understanding routes, using the existing checkpoint and release APIs."""

from collections import defaultdict
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException
from pydantic import ValidationError

from .autonomy_contracts import AutonomyPlan, AutonomyRequest, AutonomyReview, CatalogRefresh
from .autonomy_delivery import AUTONOMY_EXECUTOR, materialize
from .autonomy_planning import UnderstandingSession, document, mapping_key, quality_key, schema_key, shareable, target_from_standard
from .autonomy_relationship import relation_key
from .contracts import Standard
from .database_schema import discover_database, schema_for_source
from .intelligence import Catalog
from .model import ChatModel, ModelError
from .sources import SourceError, read_source
from .store import Conflict, IntegrityError, digest, now


MAX_REVIEW_ROUNDS = 2


def scope_key(request: AutonomyRequest, purpose: str, refs) -> str:
    objective = " ".join(request.requirement.casefold().split())
    return digest([purpose, objective, sorted(refs), request.standard_ref, request.dataset, request.primary_key,
                   [field.model_dump(mode="json") for field in request.targets], request.semantic_vocabulary])


def add_dependencies(dependencies: dict, references) -> None:
    for ref in references:
        dependencies.setdefault(ref.source, set()).add(ref.field)


def disclosed_assets(assets: list[dict]) -> list[dict]:
    return [{"kind": item["kind"], "key": item["key"], "payload": item["payload"]["definition"]}
            for item in assets if item["kind"] in {"semantic", "mapping", "relationship", "quality"}][:60]


class AutonomyService:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store
        self.config = settings.autonomy
        self.model = settings.model
        self.catalog = Catalog(store.path, self.config.organization)
        self.sources = {source.id: source for source in settings.sources}
        self.databases = {database.id: database for database in self.config.databases}
        self.standards = {standard.ref: standard for standard in settings.standards}
        if len(self.databases) != len(self.config.databases):
            raise ValueError("数据库登记 ID 必须唯一。")

    def discovery(self, databases: tuple[str, ...]) -> dict:
        if len(set(databases)) != len(databases) or set(databases) - self.databases.keys():
            raise HTTPException(422, "请选择已登记且不同的数据库。")
        discovered = {}
        for database in databases:
            registered = self.databases[database]
            tables = discover_database(database, registered.connector, registered.location, registered.database_schema,
                                       max_fields=self.settings.source_limits.max_fields)
            for table in tables:
                if table.id in self.sources or table.id in discovered:
                    raise Conflict("数据库发现的逻辑来源重复。")
                discovered[table.id] = (database, table)
        return discovered

    def model_policy(self, selected: dict) -> None:
        if not isinstance(self.model, ChatModel) or self.model.host in {"127.0.0.1", "localhost", "::1"}:
            return
        allowed = set(self.config.model_sources)
        if not self.config.external_model or any(name not in allowed for name in selected):
            raise HTTPException(403, "当前来源缺少向外部模型发送汇总画像的部署授权。")

    def select(self, sources: tuple[str, ...], database_refs: tuple[str, ...], cap: int) -> tuple[dict, dict]:
        discovered = self.discovery(database_refs)
        known = {**self.sources, **{name: table.source for name, (_, table) in discovered.items()}}
        names = sources or tuple(discovered) or self.settings.default_sources
        if not names or len(names) > cap or len(names) != len(set(names)) or any(not known.get(name) for name in names):
            raise HTTPException(422, "请选择可读取的已登记来源，或在数据库目录缩小本次选择范围。")
        return {name: known[name] for name in names}, discovered

    def annotated_schema(self, name, schema, discovered):
        fields = {key: dict(item) for key, item in schema.get("fields", {}).items()}
        for field, note in self.config.notes.get(name, {}).items():
            if field in fields:
                fields[field].update(note.model_dump(mode="json", exclude_none=True, exclude_defaults=True))
        database = {"database": discovered[name][0]} if name in discovered else {}
        return {**schema, **database, "fields": fields}

    def source_schema(self, source, discovered, snapshot=None):
        related = {**self.sources, **{name: table.source for name, (_, table) in discovered.items() if table.source}}
        schema = schema_for_source(source, snapshot, max_fields=self.settings.source_limits.max_fields,
                                   related_sources=tuple(related.values()))
        return self.annotated_schema(source.id, schema, discovered)

    def freeze(self, sources: dict, discovered: dict, *, include_unavailable: bool = False):
        snapshots, schemas, refs, observations = {}, {}, {}, {}
        for name, source in sources.items():
            original = self.source_schema(source, discovered)
            if original.get("available") is False:
                observations[name] = self.catalog.observe(name, original)
                if include_unavailable:
                    continue
                raise SourceError(f"{name} 的表结构已不可用。")
            snapshot = read_source(source, self.settings.source_limits)
            after = self.source_schema(source, discovered, snapshot)
            if source.connector in {"sqlite", "postgresql"}:
                again = self.source_schema(source, discovered)
                if digest(original) != digest(again):
                    raise SourceError(f"{name} 的数据库表在读取时发生变化。")
            refs[name] = self.store.put_snapshot(snapshot)
            snapshots[name], schemas[name] = snapshot, after
            observations[name] = self.catalog.observe(name, after, refs[name])
        return snapshots, schemas, refs, observations

    def prior_knowledge(self, intent, purpose, sources, request):
        standard = self.standards.get(request.standard_ref)
        targets = request.targets or (tuple(map(target_from_standard, standard.fields)) if standard else ())
        target_digests = {digest(target.model_dump(mode="json")) for target in targets}
        usable = []
        for entry in self.catalog.assets():
            if not set(entry["dependencies"]).issubset(sources):
                continue
            payload = entry["payload"]
            if payload.get("workflow"):
                continue
            if payload.get("scope") == intent:
                usable.append(entry)
            elif payload.get("purpose") == purpose and (
                    entry["kind"] in {"semantic", "relationship", "quality"} or
                    entry["kind"] == "mapping" and payload.get("target_digest") in target_digests):
                usable.append(entry)
        return usable

    def propose(self, context, phase):
        method = getattr(self.model, "autonomy", None)
        if method is None:
            raise ModelError("当前模型适配器没有 v0.8 自主规划入口。")
        plan, receipt = method(context, phase)
        return AutonomyPlan.model_validate(plan), {**receipt, "context_digest": digest(context)}

    def propose_and_verify(self, run, session, assets):
        context = session.context()
        context["known_verified_assets"] = disclosed_assets(assets)
        first, receipt = self.propose(context, "initial")
        assessment = session.assess(first)
        probes = session.probe(first)
        run["first_plan"] = {"plan": document(first), "assessment": assessment, "receipt": receipt, "probe_results": probes}
        current = first
        run["review_receipts"] = []
        for _ in range(MAX_REVIEW_ROUNDS):
            incoming = {**context, "previous_plan": document(current), "assessment": shareable(assessment), "probe_results": probes}
            try:
                current, review = self.propose(incoming, "review")
            except ModelError as error:
                run["review_error"] = str(error)
                assessment["blockers"].append({"id": "model_review", "reason": "model_review_unavailable", "hard": False})
                break
            run["review_receipts"].append(review)
            assessment = session.assess(current)
            if not current.probes:
                break
            probes = session.probe(current)
        return current, assessment

    def evaluate(self, run, request, selected, discovered):
        snapshots, schemas, refs, observed = self.freeze(selected, discovered)
        archived = {ref: standard.model_dump(mode="json") for ref, standard in self.standards.items()}
        run.update(inputs=refs, autonomy_schemas=schemas, observations=observed, autonomy_standards=archived)
        assets = self.prior_knowledge(run["autonomy_scope"], run["request"]["purpose_ref"], set(snapshots), request)
        reusable = {entry["payload"]["item"] for entry in assets if "item" in entry["payload"]}
        session = UnderstandingSession(snapshots, schemas, request, self.standards, reusable)
        previous = next((entry for entry in assets if entry["kind"] == "plan"), None)
        confirmed = set()
        if previous:
            old = previous["payload"]
            proposed = AutonomyPlan.model_validate(old["definition"])
            assessed = session.assess(proposed)
            old_sources = previous.get("proof", {}).get("sources", {})
            if all(old_sources.get(source, {}).get("snapshot_digest") == ref for source, ref in refs.items()):
                confirmed.update(old.get("confirmed", ()))
            if not any(item["hard"] or item["id"] not in confirmed for item in assessed["blockers"]):
                run["reuse"] = {"plan": previous["key"], "version": previous["version"], "items": sorted(reusable),
                                "model_calls": 0}
                return session, proposed, assessed, confirmed
            self.catalog.invalidate(previous["key"], "failed_revalidation_in_current_scope", expected_version=previous["version"])
        self.model_policy(selected)
        plan, assessment = self.propose_and_verify(run, session, assets)
        return session, plan, assessment, set()

    def finish(self, run, session, plan, assessment, confirmed=()):
        confirmed = sorted(confirmed)
        pending = [item for item in assessment["blockers"] if item["hard"] or item["id"] not in confirmed]
        approved = document(plan)
        run.update(active_plan=approved, plan_digest=digest(approved), assessment=assessment, pending=pending,
                   autonomy_confirmed=confirmed)
        if pending:
            run["state"] = "needs_mapping_review"
        elif not assessment["targets"]:
            run["state"] = "observed"
        else:
            bundle = materialize(session, plan, assessment, run["inputs"], confirmed)
            dataset = session.request.dataset or "autonomy_" + run["autonomy_scope"][:12]
            standard = self.standards.get(assessment["standard_ref"])
            if standard and not session.request.dataset:
                dataset = standard.dataset
            run.update(state="awaiting_release" if bundle["quality"]["passed"] else "quality_blocked", bundle=bundle,
                       approved_plan=approved, approved_plan_digest=digest(approved),
                       version={"id": run["id"], "dataset": dataset, "executor": AUTONOMY_EXECUTOR,
                                "standard_ref": bundle["dictionary"]["standard_ref"], "created_at": now(),
                                "content_digest": digest(bundle)})
        run["events"].append({"step": 5, "result": run["state"], "at": now()})

    def restore(self, run):
        request = AutonomyRequest.model_validate(run["request"]["query"])
        snapshots = {name: self.store.snapshot(ref) for name, ref in run["inputs"].items()}
        standards = {ref: Standard.model_validate(item) for ref, item in run["autonomy_standards"].items()}
        return UnderstandingSession(snapshots, run["autonomy_schemas"], request, standards)

    def remember(self, run, plan, assessment):
        if run["state"] not in {"observed", "awaiting_release", "released"}:
            return
        try:
            self.save_knowledge(run, plan, assessment)
        except (Conflict, ValueError) as error:
            self.store.audit(run["id"], {"action": "catalog_record", "result": "stale_or_unavailable", "detail": str(error)})

    def save_knowledge(self, run, plan, assessment):
        intent = run["autonomy_scope"]
        confirmed = set(run["autonomy_confirmed"])
        basis = "expert" if run.get("expert_review") else "verifier"
        proof = {"basis": basis, "digest": digest([run["active_plan"], assessment, run["inputs"]]), "run_id": run["id"]}
        expected = run["observations"]
        dependencies = {}
        upstream = []
        targets = {entry["name"]: entry for entry in assessment["targets"]}

        def save(kind, key, item, fields):
            payload = {"scope": intent, "purpose": run["request"]["purpose_ref"], "item": key,
                       "definition": item.model_dump(mode="json", exclude={"confidence", "evidence"})}
            if kind == "mapping":
                payload["target_digest"] = digest(targets[item.target])
            stored = self.catalog.save_asset(kind, payload, {name: sorted(names) for name, names in fields.items()},
                                             proof, key=kind + ":" + digest([intent, key]), expected=expected)
            upstream.append(stored["key"])
            for name, names in fields.items():
                dependencies.setdefault(name, set()).update(names)

        for item in plan.understanding:
            key = schema_key(item)
            if assessment["schema"][key]["supported"]:
                save("semantic", key, item, {item.source: {item.field}})
        for item in plan.mappings:
            key = mapping_key(item)
            if assessment["mappings"][key]["supported"] or key in confirmed:
                fields = {}
                add_dependencies(fields, item.inputs)
                save("mapping", key, item, fields)
        for item in plan.associations:
            try:
                key = relation_key(item)
            except ValueError:
                continue
            if assessment["associations"][key]["supported"] or key in confirmed:
                fields = defaultdict(set)
                add_dependencies(fields, (item.left, item.right))
                for pair in (*item.pairs, *item.supplement):
                    fields[item.left.source].add(pair.left)
                    fields[item.right.source].add(pair.right)
                if item.valid_to:
                    fields[item.right.source].add(item.valid_to)
                save("relationship", key, item, fields)
        for item in plan.quality:
            key = quality_key(item)
            if assessment["quality"][key]["supported"] or key in confirmed:
                fields = {item.source: set(item.fields)}
                if item.kind in {"reference", "cross_source_compare"}:
                    fields.setdefault(item.params["target_source"], set()).update(item.params["target_fields"])
                save("quality", key, item, fields)

        if not dependencies:
            return
        if assessment["targets"]:
            standard = {"scope": intent, "targets": assessment["targets"], "primary_key": assessment["primary_key"],
                        "registered_standard": assessment["standard_ref"]}
            asset = self.catalog.save_asset("standard", standard, {}, proof, key="standard:" + digest(standard))
            upstream.append(asset["key"])
        plan_asset = self.catalog.save_asset("plan", {"scope": intent, "definition": run["active_plan"],
                                             "confirmed": sorted(confirmed)}, {name: sorted(fields) for name, fields in dependencies.items()},
                                            proof, key="plan:" + intent, upstream=upstream, expected=expected)
        if run.get("version"):
            version = run["version"]
            self.catalog.save_asset("dataset", {**version, "scope": intent}, {}, proof, key="dataset:" + version["id"],
                                    upstream=[plan_asset["key"]])


def autonomy_public(run: dict) -> dict:
    if "optimization" in run:
        from .optimization_api import public

        return public(run)
    allowed = ("id", "owner", "request", "revision", "state", "created_at", "events", "inputs", "pending", "plan_digest",
               "active_plan", "review_receipts", "expert_review", "reuse", "version", "release", "error", "review_error")
    data = {key: run[key] for key in allowed if key in run}
    if "first_plan" in run:
        first = run["first_plan"]
        data["first_plan"] = {**first, "assessment": shareable(first["assessment"])}
    if "assessment" in run:
        data["assessment"] = shareable(run["assessment"])
    if "observations" in run:
        data["observations"] = run["observations"]
    return data


def replay_autonomy(run: dict, settings, store) -> str:
    if "optimization" in run:
        from .optimization_api import replay_optimization

        return replay_optimization(run, store)
    if digest(run["approved_plan"]) != run["approved_plan_digest"]:
        raise IntegrityError("已确认的自主计划指纹不一致。")
    service = AutonomyService(settings, store)
    session = service.restore(run)
    plan = AutonomyPlan.model_validate(run["approved_plan"])
    assessment = session.assess(plan)
    return digest(materialize(session, plan, assessment, run["inputs"], run["autonomy_confirmed"]))


def install_autonomy(app, settings, store, identity):
    service = AutonomyService(settings, store)
    Identity = Annotated[object, Depends(identity)]

    def review_actor(actor) -> None:
        if actor.role not in {"reviewer", "approver"}:
            raise HTTPException(403, "组织数据目录仅供登记的复核和审批角色查看。")

    def visible(run_id, actor):
        run = store.get(str(run_id))
        if (not run or "optimization" in run or run.get("autonomy_organization") != service.config.organization or
                actor.role == "requester" and run["owner"] != actor.name):
            raise HTTPException(404, "自主运行不存在。")
        return run

    @app.get("/v1/autonomy/catalog")
    def catalog(actor: Identity):
        review_actor(actor)
        return {"organization": service.config.organization, "sources": service.catalog.sources(),
                "assets": service.catalog.assets(active_only=False)}

    @app.get("/v1/autonomy/catalog/assets/{key}")
    def asset_history(key: str, actor: Identity):
        review_actor(actor)
        history = service.catalog.history(key)
        if not history:
            raise HTTPException(404, "组织数据资产不存在。")
        return {"history": history, "evidence": service.catalog.evidence(key)}

    @app.get("/v1/autonomy/databases/{database}")
    def database_catalog(database: str, actor: Identity):
        review_actor(actor)
        try:
            tables = service.discovery((database,))
        except SourceError as error:
            raise HTTPException(422, str(error)) from None
        return {"database": database, "tables": [{"id": name, "table": table.table, "schema": table.schema,
                  "readable": table.source is not None} for name, (_, table) in tables.items()]}

    @app.post("/v1/autonomy/catalog/refresh")
    def refresh(request: CatalogRefresh, actor: Identity):
        review_actor(actor)
        try:
            if request.database_refs and not request.source_refs:
                discovered = service.discovery(request.database_refs)
                observed = [service.catalog.observe(name, service.annotated_schema(name, table.schema, discovered))
                            for name, (_, table) in discovered.items()]
                for previous in service.catalog.sources():
                    name = previous["source"]
                    schema = previous["schema"]
                    if schema.get("database") in request.database_refs and name not in discovered:
                        observed.append(service.catalog.observe(name, {**schema, "available": False, "fields": {}}))
                return {"observations": observed}
            sources, discovered = service.select(request.source_refs, request.database_refs, 64)
            _, _, _, observed = service.freeze(sources, discovered, include_unavailable=True)
        except SourceError as error:
            raise HTTPException(422, str(error)) from None
        return {"observations": list(observed.values())}

    @app.post("/v1/autonomy/runs", status_code=201)
    def start(request: AutonomyRequest, actor: Identity, idempotency_key: Annotated[str | None, Header(max_length=100)] = None):
        purpose = request.purpose_ref or settings.default_purpose
        if actor.role != "requester" or purpose not in actor.purposes:
            raise HTTPException(403, "此账号不能为所请求的用途新建自主运行。")
        if settings.dataset_builder and purpose in settings.dataset_builder.strict_purposes:
            raise HTTPException(403, "该用途需要通过严格治理工作流发起。")
        if request.standard_ref and request.standard_ref not in service.standards:
            raise HTTPException(422, "请求的标准尚未登记。")
        try:
            selected, discovered = service.select(request.source_refs, request.database_refs, 8)
        except SourceError as error:
            raise HTTPException(422, str(error)) from None
        intent = scope_key(request, purpose, selected)
        namespace = service.config.organization
        inputs = {"requirement": request.requirement, "purpose_ref": purpose, "source_refs": list(selected),
                  "query": request.model_dump(mode="json"), "organization": namespace}
        idem = "autonomy:" + namespace + ":" + idempotency_key if idempotency_key is not None else None
        run, created = store.create(actor.name, idem, inputs)
        if not created:
            return autonomy_public(run)
        run.update(autonomy_organization=namespace, autonomy_scope=intent)
        run = store.save(run)
        try:
            session, plan, assessment, confirmed = service.evaluate(run, request, selected, discovered)
            run["automatic_plan"] = {"plan": document(plan), "assessment": assessment}
            service.finish(run, session, plan, assessment, confirmed)
        except HTTPException as error:
            run.update(state="failed", error=error.detail)
            store.save(run, {"action": "autonomy_model_transfer", "result": "denied", "actor": actor.name})
            raise
        except (ModelError, SourceError, ValidationError) as error:
            run.update(state="failed", error=str(error) if not isinstance(error, ValidationError) else "自主计划未通过结构验证。")
            return autonomy_public(store.save(run, {"action": "autonomy_validation", "result": "failed", "actor": actor.name}))
        run = store.save(run, {"action": "autonomy_validation", "result": run["state"], "actor": actor.name})
        service.remember(run, plan, assessment)
        return autonomy_public(run)

    from .optimization_api import install_optimization

    install_optimization(app, service, identity)

    @app.get("/v1/autonomy/runs/{run_id}")
    def get_run(run_id: UUID, actor: Identity):
        return autonomy_public(visible(run_id, actor))

    @app.post("/v1/autonomy/runs/{run_id}/review")
    def review(run_id: UUID, request: AutonomyReview, actor: Identity):
        run = visible(run_id, actor)
        if actor.role != "reviewer":
            raise HTTPException(403, "只有业务专家能确认自主运行的待核事项。")
        if run["state"] != "needs_mapping_review" or run["revision"] != request.revision or run["plan_digest"] != request.plan_digest:
            raise Conflict("专家结论须对应当前计划的修订和指纹。")
        session = service.restore(run)
        plan = request.replacement or AutonomyPlan.model_validate(run["active_plan"])
        assessment = session.assess(plan)
        eligible = {item["id"] for item in assessment["blockers"] if not item["hard"]}
        eligible |= {key for key, measured in assessment["quality"].items() if measured["valid"] and not measured["supported"]}
        if set(request.confirmed) - eligible:
            raise HTTPException(422, "确认项须对应本次可复核的证据或业务问题。")
        run["expert_review"] = {"actor": actor.name, "note": request.note, "confirmed": list(request.confirmed),
                                "previous_plan_digest": request.plan_digest, "at": now()}
        service.finish(run, session, plan, assessment, request.confirmed)
        run = store.save(run, {"actor": actor.name, "action": "autonomy_expert_review", "result": run["state"]})
        service.remember(run, plan, assessment)
        return autonomy_public(run)
