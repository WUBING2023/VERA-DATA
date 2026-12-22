from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Protocol
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Security
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from .ai_review import assess, relationship_tests
from .harness.workspace_web import Mounted, Question as WorkspaceQuestion, RuleChoice, install as install_local_workspaces
from .autonomy_contracts import AutonomyConfig
from .clarifications import checked_answers, expert_choices, expert_conflicts, questions_for
from .contracts import AIReviewRequest, MAX_SOURCES, ClarificationRequest, Decision, MappingDecision, Proposal, RunRequest, Source, SourceLimits, Standard
from .exploration import install_exploration, wire
from .governance import QUALITY_POLICY, SUPPORTED_EXECUTORS, execute, include_exact_proposals, join_evidence, joins_needing_review, links_for, plan_issues
from .mining import MiningError, MiningRequest, analyze
from .mining_tables import analyze_table
from .model import ModelError, ModelResult
from .profiling import ProfilingError, WhiteRabbitProfiler
from .relationship_discovery import include_proposed, scope_variants
from .relationship_reach import measure_chain
from .relationships import FUZZY_MIN_MARGIN, FUZZY_MIN_SCORE, relationship_id
from .sources import SourceError, profile, read_source
from .store import Conflict, IntegrityError, Store, digest, now
from .table_execution import TABLE_EXECUTOR, execute_tables, json_table_artifact, table_plan_issues
from .table_io import association_evidence, freeze_table, include_table_proposed, load_table, profile_table

if TYPE_CHECKING:
    from .dataset_builder import DatasetBuilderConfig


class Planner(Protocol):
    def propose(self, context: dict) -> ModelResult: ...


@dataclass(frozen=True)
class Actor:
    name: str
    role: str
    purposes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Settings:
    state: Path
    sources: tuple[Source, ...]
    standards: tuple[Standard, ...]
    actors: dict[str, Actor]
    default_sources: tuple[str, ...]
    default_purpose: str
    model: Planner
    profiler: WhiteRabbitProfiler | None = None
    sample_values: bool = False
    source_limits: SourceLimits = field(default_factory=SourceLimits)
    autonomy: AutonomyConfig | None = None
    dataset_builder: "DatasetBuilderConfig | None" = None
    local_workspaces: tuple[Mounted, ...] = ()


def mark(run: dict, step: int, result: str) -> None:
    run["events"].append({"step": step, "result": result, "at": now()})


def public(run: dict) -> dict:
    if "builder" in run:
        from .dataset_builder import public_builder
        return public_builder(run)
    if "autonomy_organization" in run:
        from .autonomy_api import autonomy_public

        return autonomy_public(run)
    return {**{key: value for key, value in run.items() if key not in {"bundle", "standards"}},
            "questions": questions_for(run)}


def confirmed_relationships(run: dict, evidence: list[dict] | None = None) -> set[str]:
    measured = evidence if evidence is not None else run.get("join_evidence", [])
    choices = set(expert_choices(run.get("clarifications", []), {item["id"]: item for item in measured}).values())
    return {item["id"] for item in measured if item["id"] in choices
            and (run.get("strict_relationship_review") or "definition" in item)}


def review_rules(run: dict) -> dict:
    return {"include_close": bool(run.get("near_match_review")),
            "strict_relationships": bool(run.get("strict_relationship_review"))}


def create_app(settings: Settings) -> FastAPI:
    if settings.dataset_builder is not None and settings.autonomy is None:
        raise ValueError("自然语言数据集需要启用组织语义目录。")
    app = FastAPI(title="Nexus Data Governance", version="0.8.1")
    assets = Path(__file__).with_name("web")
    app.mount("/workspace/assets", StaticFiles(directory=assets, check_dir=False), name="workspace-assets")
    store = Store(settings.state)
    spaces, workspace_ask, workspace_rules = install_local_workspaces(settings, store)
    sources = {item.id: item for item in settings.sources}
    standards = {item.ref: item for item in settings.standards}
    if len(sources) != len(settings.sources) or len(standards) != len(settings.standards):
        raise ValueError("数据源 ID 和标准版本必须唯一。")
    for standard in standards.values():
        fields = {item.id: item for item in standard.fields}
        primary = fields.get(standard.primary_key)
        if len(fields) != len(standard.fields) or primary is None or primary.operator != "copy" or primary.nullable:
            raise ValueError(f"标准 {standard.ref} 需要唯一字段和直接映射的非空主键。")
        for condition in standard.required_filters:
            field = fields.get(condition.field)
            if not field or field.type != "text" or (field.values and condition.equals not in field.values):
                raise ValueError(f"标准 {standard.ref} 的筛选条件与字段定义不一致。")

    bearer = HTTPBearer(auto_error=False)

    def identity(credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)]) -> Actor:
        actor = settings.actors.get(credentials.credentials) if credentials else None
        if actor is None:
            raise HTTPException(401, "需要 Nexus 访问凭据。", headers={"WWW-Authenticate": "Bearer"})
        return actor

    Identity = Annotated[Actor, Depends(identity)]

    def in_deployment(run: dict) -> bool:
        scope = run.get("autonomy_organization")
        return scope is None or (settings.autonomy is not None and settings.autonomy.organization == scope)

    def allowed_run(run: dict, actor: Actor) -> bool:
        return in_deployment(run) and (actor.role != "requester" or run["owner"] == actor.name and (
            not ({"optimization", "builder"} & run.keys()) or run["request"]["purpose_ref"] in actor.purposes))

    def visible(run_id: UUID, actor: Actor) -> dict:
        run = store.get(str(run_id))
        if run is None or not allowed_run(run, actor):
            raise HTTPException(404, "运行不存在。")
        return run

    def read_frozen(run: dict):
        if run.get("columnar"):
            return {source: load_table(store, key) for source, key in run["inputs"].items()}
        return {source: store.snapshot(key) for source, key in run["inputs"].items()}

    def check(run: dict, plan: Proposal, frozen: dict, confirmed_joins=(), *, evidence: list[dict] | None = None,
              computed=None):
        definition = run["standards"].get(plan.standard_ref)
        standard = Standard.model_validate(definition) if definition else None
        if evidence is None:
            evidence = run.get("join_evidence")
        rules = review_rules(run)
        links = links_for(plan)
        to_measure = list(links)
        scope_of = {}
        if rules["strict_relationships"]:
            for link in links:
                left, right = frozen.get(link.left.source), frozen.get(link.right.source)
                if left is not None and right is not None:
                    for variant in scope_variants(link, left, right):
                        to_measure.append(variant)
                        scope_of.setdefault(relationship_id(variant), set()).add(relationship_id(link))
        if run.get("columnar"):
            evidence = include_table_proposed(frozen, evidence, to_measure)
            validate_plan = table_plan_issues
        else:
            if evidence is None:
                evidence = join_evidence(frozen, discover=bool(run.get("extended_relationships")))
            if rules["strict_relationships"]:
                evidence = include_exact_proposals(frozen, evidence, to_measure)
            evidence = include_proposed(frozen, evidence, to_measure, computed)
            validate_plan = plan_issues
        if scope_of:
            evidence = [{**item, "scope_for": sorted(scope_of[item["id"]] | set(item.get("scope_for", ())))}
                        if item["id"] in scope_of else item for item in evidence]
        if rules["strict_relationships"]:
            evidence = measure_chain(links, frozen, evidence)
        confirmations = (*confirmed_joins, *confirmed_relationships(run, evidence))
        issues = validate_plan(plan, standard, frozen, evidence, confirmations, **rules)
        issues.extend(expert_conflicts(plan, run.get("clarifications", []), evidence))
        return standard, evidence, issues

    def model_context(run: dict, profiles: list[dict], evidence: list[dict]):
        request = run["request"]
        context = {
            "requirement": request["requirement"], "purpose_ref": request["purpose_ref"],
            "requested_standard": request["standard_ref"], "standards": list(run["standards"].values()),
            "source_profiles": profiles, "join_evidence": evidence, "quality_policy": QUALITY_POLICY,
            "profiling": run.get("profiling"),
        }
        if run.get("extended_relationships"):
            context["quality_policy"] = {**QUALITY_POLICY,
                "fuzzy": f"Accept at normalized edit similarity >= {FUZZY_MIN_SCORE} with a lead of at least "
                         f"{FUZZY_MIN_MARGIN} over the next candidate in the same exact block. Quarantine ties and misses.",
                "effective": "Choose the latest valid start on or before the event in the same exact group. "
                             "An explicit end is exclusive. Conflicting or invalid histories require review.",
            }
        if run.get("clarifications"):
            context["previous_proposal"] = run["model_proposal"]
            context["validation_findings"] = run["issues"]
            context["expert_clarifications"] = [
                {"question": item["question"], "answer": item["answer"],
                 "selected_candidate": item["candidate"]["id"] if item["candidate"] else None,
                 **({"selected_relationship": item["candidate"]["definition"]}
                    if item["candidate"] and "definition" in item["candidate"] else {})}
                for turn in run["clarifications"] for item in turn["answers"]
            ]
        return context

    def record_proposal(run: dict, result: ModelResult, context: dict, frozen: dict, evidence: list[dict], *, computed=None):
        plan = result.proposal
        selected = run["standards"].get(plan.standard_ref)
        run.pop("raw_model_proposal", None)
        if selected and plan.row_grain != selected["row_grain"]:
            # The chosen contract supplies the grain. Keep the model's wording for audit.
            run["raw_model_proposal"] = plan.model_dump(mode="json")
            plan = plan.model_copy(update={"row_grain": selected["row_grain"]})
        _, evidence, issues = check(run, plan, frozen, evidence=evidence, computed=computed)
        proposal = plan.model_dump(mode="json")
        receipt = {**result.receipt, "context_digest": digest(context)}
        if "initial_model_proposal" not in run and run.get("strict_relationship_review"):
            run.update(initial_model_proposal=run.get("raw_model_proposal", proposal),
                       initial_model=receipt, initial_findings=issues)
        run.update(
            state="needs_mapping_review", model=receipt,
            model_proposal=proposal, plan_digest=digest(proposal), issues=issues,
            profiles=context["source_profiles"], join_evidence=evidence,
            join_review=joins_needing_review(plan, evidence, **review_rules(run)),
            dataset_spec={
                "requirement": context["requirement"], "objective": plan.objective,
                "row_grain": plan.row_grain, "standard_ref": plan.standard_ref,
                "filters": proposal["filters"], "fields": list(result.proposal.mappings),
            },
        )

    def materialize(run, proposal, standard, frozen, audit, confirmations, *, computed=None):
        strict = bool(run.get("strict_relationship_review"))
        if run.get("columnar"):
            bundle = execute_tables(store, proposal, standard, frozen, run["inputs"], run["join_evidence"], confirmations,
                                    strict_relationships=strict)
        else:
            bundle = execute(proposal, standard, frozen, run["inputs"], confirmations, computed=computed,
                             evidence=run["join_evidence"] if strict else None,
                             strict_relationships=strict, legacy_engine=not strict)
        version = {"dataset": standard.dataset, "id": run["id"], "standard_ref": standard.ref,
                   "content_digest": digest(bundle), "executor": bundle["lineage"]["executor"], "created_at": now()}
        approved = proposal.model_dump(mode="json")
        audit["approved_plan_digest"] = digest(approved)
        audit["confirmed_joins"] = confirmations
        run.update(
            state="awaiting_release" if bundle["quality"]["passed"] else "quality_blocked",
            approved_plan=approved, approved_plan_digest=digest(approved), review=audit,
            version=version, bundle=bundle,
            quality={key: value for key, value in bundle["quality"].items() if key != "exceptions"},
        )
        run["dataset_spec"] = {
            "requirement": run["request"]["requirement"], "objective": proposal.objective,
            "row_grain": proposal.row_grain, "standard_ref": proposal.standard_ref,
            "filters": approved["filters"], "fields": [field.id for field in standard.fields],
        }
        mark(run, 5, "quality_rechecked")
        mark(run, 6, "version_materialized")
        mark(run, 7, run["state"])

    def apply_ai_review(run, actor, frozen):
        audit = {"actor": "nexus-ai", "requested_by": actor.name, "action": "ai_evidence_review",
                 "based_on_plan_digest": run["plan_digest"]}
        turn = {"at": now(), "requested_by": actor.name, "plan_digest": run["plan_digest"],
                "previous_proposal": run["model_proposal"], "previous_model": run["model"], "input_snapshots": run["inputs"]}
        run["ai_reviews"] = [*run.get("ai_reviews", []), turn]
        reviewer = getattr(settings.model, "review", None)
        if reviewer is None:
            turn["status"] = audit["result"] = "review_unavailable"
            mark(run, 5, "ai_review_unavailable")
            return audit

        plan = Proposal.model_validate(run["model_proposal"])
        questions = questions_for(run)
        evidence = run["join_evidence"]
        strict = bool(run.get("strict_relationship_review"))
        tests, verified = ({}, None) if run.get("columnar") else relationship_tests(
            plan, evidence, frozen, strict_relationships=strict,
        )
        context = {**model_context(run, run["profiles"], evidence),
                   "previous_proposal": run["model_proposal"], "validation_findings": run["issues"],
                   "questions": questions, "planned_relationships": [relationship_id(link) for link in links_for(plan)],
                   "local_relationship_tests": tests}
        turn["context_digest"] = digest(context)
        try:
            result = reviewer(context)
        except ModelError as error:
            turn.update(status="review_failed", error=str(error))
            audit["result"] = "review_failed"
            return audit

        reviewed, answers, measured, computed, changed_anchor = assess(
            plan, result.review, questions, evidence, frozen, tests, verified, include_close=bool(run.get("near_match_review")),
            allow_supplement=not run.get("columnar"), strict_relationships=strict,
        )
        backed = [item["question_id"] for item in answers if item["status"] == "evidence_backed"]
        turn.update(answers=answers, suggestion=result.review.model_dump(mode="json"), measurement=measured,
                    relationship_tests=tests, anchor_change=changed_anchor, receipt=result.receipt, backed_question_ids=backed)
        changed = bool(backed or computed or changed_anchor)
        if changed:
            revised = ModelResult(reviewed, {**result.receipt, "phase": "ai_review"})
            record_proposal(run, revised, context, frozen, evidence, computed=computed)
        turn["revised_plan_digest"] = run["plan_digest"]
        audit["revised_plan_digest"] = run["plan_digest"]
        audit["question_ids"] = backed
        audit["result"] = "questions_remain"
        if changed and not run["issues"]:
            standard = Standard.model_validate(run["standards"][reviewed.standard_ref])
            audit["result"] = "draft_prepared"
            materialize(run, reviewed, standard, frozen, audit, sorted(confirmed_relationships(run)), computed=computed)
        else:
            mark(run, 5, "ai_evidence_review")
        turn["status"] = audit["result"]
        return audit

    def check_version(run: dict, *, verify_files: bool = True) -> None:
        if digest(run["bundle"]) != run["version"]["content_digest"]:
            raise IntegrityError("数据集内容指纹不一致。")
        if verify_files and run.get("columnar"):
            for blob in run["bundle"]["files"].values():
                store.file(blob)

    def refuse(run: dict, actor: Actor, action: str, reason: str, purpose: str | None = None) -> None:
        store.audit(run["id"], {"actor": actor.name, "action": action, "result": "denied",
                                "reason": reason, "purpose_ref": purpose})
        raise HTTPException(403, "该身份或用途未获授权。")

    @app.exception_handler(Conflict)
    @app.exception_handler(IntegrityError)
    async def handle_conflict(_, error):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def workspace_redirect():
        return RedirectResponse("/workspace")

    def workspace_page(name):
        return FileResponse(assets / name, headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                                       "object-src 'none'; base-uri 'none'",
        })

    @app.get("/workspace", include_in_schema=False)
    def workspace(advanced: bool = False, demo: str | None = None, run: str | None = None):
        return workspace_page("studio.html" if spaces and not (advanced or demo or run) else "index.html")

    if settings.dataset_builder is not None:
        @app.get("/platform", include_in_schema=False)
        def platform():
            return workspace_page("platform.html")

    @app.get("/v1/session")
    def session(actor: Identity):
        from .model import ChatModel
        previews = []
        if (settings.autonomy and actor.role=="requester" and isinstance(settings.model, ChatModel)
                and settings.model.host in {"localhost","127.0.0.1","::1"}):
            previews = sorted(set(actor.purposes) & settings.autonomy.agent_workspaces.keys())
        visible=[s.info() for s in spaces.values() if s.allowed(actor)]
        for_review=[s.info() for s in spaces.values() if s.can_review(actor)]
        return {"name": actor.name, "role": actor.role, "purposes": actor.purposes,
                **({"local_workspaces":visible} if visible else {}),
                **({"rule_workspaces":for_review} if for_review else {}),
                "default_sources": settings.default_sources, "default_purpose": settings.default_purpose,
                "sources": [{"id": item.id, "connector": item.connector} for item in sources.values()],
                "optimization": {"databases": [item.id for item in settings.autonomy.databases],
                                 **({"agent_purposes":previews} if previews else {})} if settings.autonomy else None,
                **({"dataset_builder": True} if settings.dataset_builder is not None else {})}

    if workspace_ask is not None:
        @app.get("/v1/local-workspaces/{key}/map")
        def local_map(key:str, actor:Identity):
            from .studio.catalog import describe
            from .studio.session import SAFE_ERRORS
            slot=spaces.get(key)
            if not slot or not slot.allowed(actor):
                raise HTTPException(404,"未登记这个工作区。")
            try:
                info=describe(slot)
            except SAFE_ERRORS:
                raise HTTPException(409,"无法读取当前版本，请核对登记和授权字段。") from None
            store.audit("workspace-"+uuid4().hex,dict(action="map",actor=actor.name,workspace=key,
                        purpose=slot.spec.purpose,revision=slot.revision,snapshot=info["snapshot"],published=False))
            return JSONResponse(dict(**info,engine="model",sample_rows=0),headers={"Cache-Control":"no-store"})

        @app.post("/v1/local-workspaces/{key}/question")
        def local_question(key:str, body:WorkspaceQuestion, actor:Identity):
            reply=workspace_ask(key,body,actor)
            return JSONResponse(reply,headers={"Cache-Control":"no-store"})

        @app.get("/v1/local-workspaces/{key}/rules")
        def get_local_rules(key:str, revision:str, actor:Identity):
            data=workspace_rules(key,revision,actor)
            return JSONResponse(data,headers={"Cache-Control":"no-store"})

        @app.post("/v1/local-workspaces/{key}/rules")
        def decide_local_rules(key:str, body:RuleChoice, actor:Identity):
            data=workspace_rules(key,body.revision,actor,body)
            return JSONResponse(data,headers={"Cache-Control":"no-store"})

    @app.get("/v1/runs")
    def recent(actor: Identity):
        runs = store.recent(actor.name if actor.role == "requester" else None)
        return [{key: run[key] for key in ("id", "state", "owner", "request", "created_at", "dataset_spec", "version")
                 if key in run} for run in runs if "builder" not in run and allowed_run(run, actor)]

    @app.get("/v1/standards")
    def catalog(actor: Identity):
        return list(standards.values())

    @app.post("/v1/runs", status_code=201)
    def start(
        request: RunRequest, actor: Identity,
        idempotency_key: Annotated[str | None, Header(max_length=128)] = None,
    ):
        if actor.role != "requester":
            raise HTTPException(403, "仅请求方可以发起运行。")
        purpose = request.purpose_ref or settings.default_purpose
        if purpose not in actor.purposes:
            raise HTTPException(403, "该用途未获授权。")
        if settings.dataset_builder and purpose in settings.dataset_builder.strict_purposes:
            raise HTTPException(403, "该用途需要通过严格治理工作流发起。")
        source_refs = request.source_refs or settings.default_sources
        if not 2 <= len(source_refs) <= MAX_SOURCES or len(set(source_refs)) != len(source_refs) or any(
            source not in sources for source in source_refs
        ):
            raise HTTPException(422, f"请选择 2 到 {MAX_SOURCES} 个已登记且不同的数据源。")
        if request.standard_ref and request.standard_ref not in standards:
            raise HTTPException(422, "指定的数据标准不存在。")
        selection = [sources[source] for source in source_refs]
        columnar = any(source.columnar is not None for source in selection)
        if columnar and (any(source.columnar is None for source in selection) or settings.profiler is not None):
            raise HTTPException(422, "列式运行的所有来源须启用列式接入，并使用内置的列式画像。")
        inputs = {
            "requirement": request.requirement, "source_refs": list(source_refs),
            "standard_ref": request.standard_ref, "purpose_ref": purpose,
        }
        if request.ai_review:
            inputs["ai_review"] = True
        run, created = store.create(actor.name, idempotency_key, inputs)
        if not created:
            return public(run)
        run["near_match_review"] = True
        run["extended_relationships"] = True
        run["strict_relationship_review"] = True
        if columnar:
            run["columnar"] = True
        mark(run, 1, "requirement_received")
        audit = None
        try:
            if columnar:
                collected = {source.id: freeze_table(store, source, settings.source_limits) for source in selection}
                frozen = {source: snapshot for source, (_, snapshot) in collected.items()}
                run["inputs"] = {source: key for source, (key, _) in collected.items()}
            else:
                frozen = {source.id: read_source(source, settings.source_limits) for source in selection}
                run["inputs"] = {source: store.put_snapshot(snapshot) for source, snapshot in frozen.items()}
            mark(run, 2, "sources_read")
            mark(run, 3, "snapshots_frozen")
            candidates = [standards[request.standard_ref]] if request.standard_ref else list(standards.values())
            run["standards"] = {item.ref: item.model_dump(mode="json") for item in candidates}
            profiler = profile_table if columnar else profile
            profiles = [profiler(snapshot, sample_values=settings.sample_values) for snapshot in frozen.values()]
            if settings.profiler:
                supplemental, receipt = settings.profiler.scan(frozen)
                run["profiling"] = receipt
                for item in profiles:
                    for key, field in item["fields"].items():
                        field["whiterabbit"] = supplemental[item["source"]][key]
            evidence = association_evidence(frozen, profiles, discover=True) if columnar else join_evidence(frozen, discover=True)
            context = model_context(run, profiles, evidence)
            run = store.save(run)
            result = settings.model.propose(context)
            record_proposal(run, result, context, frozen, evidence)
            mark(run, 4, "standard_and_mapping_proposed")
            mark(run, 5, "awaiting_mapping_review")
            if request.ai_review or run["issues"]:
                audit = apply_ai_review(run, actor, frozen)
        except (SourceError, ProfilingError, ModelError) as error:
            run.update(state="failed", error=str(error))
        return public(store.save(run, audit))

    @app.get("/v1/runs/{run_id}")
    def get_run(run_id: UUID, actor: Identity):
        return public(visible(run_id, actor))

    @app.post("/v1/runs/{run_id}/ai-review")
    def ai_review(run_id: UUID, request: AIReviewRequest, actor: Identity):
        run = visible(run_id, actor)
        if "autonomy_organization" in run:
            raise Conflict("自主运行的自动复核记录位于自主运行接口。")
        if actor.role not in {"requester", "reviewer"}:
            refuse(run, actor, "ai_evidence_review", "requester_or_reviewer_required")
        if (run["state"] != "needs_mapping_review" or run["plan_digest"] != request.plan_digest
                or run["revision"] != request.revision):
            raise Conflict("AI 复核须对应当前待确认的计划和修订号。")
        audit = apply_ai_review(run, actor, read_frozen(run))
        return public(store.save(run, audit))

    @app.post("/v1/runs/{run_id}/clarifications")
    def clarify(run_id: UUID, request: ClarificationRequest, actor: Identity):
        run = visible(run_id, actor)
        if "autonomy_organization" in run:
            raise Conflict("请使用自主运行的专家复核接口。")
        if actor.role != "reviewer":
            refuse(run, actor, "expert_clarification", "reviewer_required")
        if (run["state"] != "needs_mapping_review" or run["plan_digest"] != request.plan_digest
                or run["revision"] != request.revision):
            raise Conflict("问题或计划已发生变化，请刷新后再提交。")
        try:
            answers = checked_answers(request, run)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        frozen = read_frozen(run)
        evidence = run["join_evidence"]
        turn = {"actor": actor.name, "at": now(), "based_on_plan_digest": run["plan_digest"], "answers": answers,
                "previous_proposal": run["model_proposal"], "previous_model": run["model"]}
        if "raw_model_proposal" in run:
            turn["previous_raw_proposal"] = run["raw_model_proposal"]
        run["clarifications"] = [*run.get("clarifications", []), turn]
        context = model_context(run, run["profiles"], evidence)
        try:
            result = settings.model.propose(context)
        except ModelError as error:
            raise HTTPException(502, str(error)) from None
        record_proposal(run, result, context, frozen, evidence)
        turn["revised_plan_digest"] = run["plan_digest"]
        mark(run, 5, "expert_reply_and_replan")
        return public(store.save(run, {"actor": actor.name, "action": "expert_clarification", "result": "replanned",
                                      "based_on_plan_digest": request.plan_digest, "revised_plan_digest": run["plan_digest"],
                                      "question_ids": [answer["question_id"] for answer in answers]}))

    @app.post("/v1/runs/{run_id}/decisions")
    def decide(run_id: UUID, request: Decision, actor: Identity):
        run = visible(run_id, actor)
        if isinstance(request, MappingDecision):
            if "autonomy_organization" in run:
                raise Conflict("请使用自主运行的专家复核接口。")
            if actor.role != "reviewer":
                refuse(run, actor, "mapping_review", "reviewer_required")
            if run["state"] != "needs_mapping_review" or request.plan_digest != run["plan_digest"]:
                raise Conflict("复核必须针对当前待确认的计划指纹。")
            audit = {"actor": actor.name, "action": "mapping_review", "result": request.decision,
                     "plan_digest": request.plan_digest, "note": request.note}
            if request.decision == "reject":
                run["state"] = "mapping_rejected"
                mark(run, 5, "mapping_rejected")
                return public(store.save(run, audit))

            proposal = request.replacement or Proposal.model_validate(run["model_proposal"])
            frozen = read_frozen(run)
            standard, evidence, issues = check(run, proposal, frozen, request.confirmed_joins)
            pending = {item["id"] for item in joins_needing_review(proposal, evidence, **review_rules(run))
                       if item["reason"] != "missing_relationship_constraint"}
            if set(request.confirmed_joins) - pending:
                issues.append("业务确认须针对当前计划中待复核的关联。")
            if issues:
                store.audit(run["id"], {**audit, "result": "blocked", "issues": issues})
                raise HTTPException(422, {"message": "请修正计划后再确认。", "issues": issues})
            confirmations = sorted(set(request.confirmed_joins) | confirmed_relationships(run, evidence))
            run["join_evidence"] = evidence
            materialize(run, proposal, standard, frozen, audit, confirmations)
            return public(store.save(run, audit))

        if actor.role != "approver":
            refuse(run, actor, "release_review", "approver_required", request.purpose_ref)
        if "builder" in run and (actor.name == run["owner"] or
                                 any(actor.name == review["actor"] for review in run["builder"].get("reviews", ()))):
            refuse(run, actor, "release_review", "independent_approver_required", request.purpose_ref)
        if "builder" in run and actor.purposes and request.purpose_ref not in actor.purposes:
            refuse(run, actor, "release_review", "approver_purpose_required", request.purpose_ref)
        if conversation := run.get("optimization", {}).get("business_review"):
            if actor.name == run["owner"] or any(actor.name == item["actor"] for item in conversation["answers"]):
                refuse(run, actor, "release_review", "independent_approver_required", request.purpose_ref)
            if actor.purposes and request.purpose_ref not in actor.purposes:
                refuse(run, actor, "release_review", "approver_purpose_required", request.purpose_ref)
        if run["request"].get("governance_mode") == "strict" and (
                actor.name == run["owner"] or actor.name in run["optimization"].get("strict_reviewers", ())):
            refuse(run, actor, "release_review", "independent_approver_required", request.purpose_ref)
        if run["state"] != "awaiting_release":
            raise Conflict("当前运行未等待交付审批。")
        version = run["version"]
        check_version(run)
        if (request.version != version["id"] or request.content_digest != version["content_digest"]
                or request.purpose_ref != run["request"]["purpose_ref"]):
            raise Conflict("审批须对应当前数据版本、内容指纹和登记用途。")
        decision = {
            "actor": actor.name, "action": "release_review", "result": request.decision,
            "version": version["id"], "content_digest": version["content_digest"],
            "purpose_ref": request.purpose_ref, "recipient": run["owner"], "note": request.note,
        }
        run["state"] = "released" if request.decision == "approve" else "release_rejected"
        run["release"] = decision
        mark(run, 7, run["state"])
        prepare = None
        if settings.autonomy and settings.autonomy.restricted_fields and request.decision == "approve":
            from .optimization_catalog import uses_restricted_output

            if uses_restricted_output(run, settings.autonomy.restricted_fields):
                refuse(run, actor, "release_review", "restricted_output_policy", request.purpose_ref)
        if "optimization" in run and request.decision == "approve":
            from .optimization_catalog import active_release_asset

            prepare = active_release_asset
        if "builder" in run and request.decision == "approve":
            def prepare(record, db):
                from .dataset_builder import get_primary_base
                from .optimization_catalog import active_release_asset

                protected = {(field.source, field.field) for field in settings.autonomy.restricted_fields}
                get_primary_base(record, store, protected, connection=db, active=True)
                active_release_asset(record, db, section="builder")
        return public(store.save(run, decision, prepare=prepare))

    @app.post("/v1/runs/{run_id}/replay")
    def replay(run_id: UUID, actor: Identity):
        run = visible(run_id, actor)
        if "autonomy_organization" in run:
            from .autonomy_api import replay_autonomy

            if "approved_plan" not in run:
                raise Conflict("复跑需要已核验的自主计划和数据版本。")
            check_version(run)
            expected = run["version"]["content_digest"]
            if "builder" in run:
                from .dataset_builder import replay_builder
                protected = {(field.source, field.field) for field in settings.autonomy.restricted_fields}
                replayed = replay_builder(run, store, protected)
            else:
                replayed = replay_autonomy(run, settings, store)
            if replayed != expected:
                raise IntegrityError("复跑产物与已登记的版本不同。")
            result = {"matches": True, "content_digest": replayed, "expected_digest": expected,
                      "input_snapshots": run["inputs"], "model_calls": 0}
            store.audit(run["id"], {"actor": actor.name, "action": "replay", **result})
            return result
        if "approved_plan" not in run or run["version"]["executor"] not in {*SUPPORTED_EXECUTORS, TABLE_EXECUTOR}:
            raise Conflict("复跑需要已确认计划和对应版本的执行器。")
        if digest(run["approved_plan"]) != run["approved_plan_digest"]:
            raise IntegrityError("已确认计划的指纹不一致。")
        check_version(run)
        proposal = Proposal.model_validate(run["approved_plan"])
        standard = Standard.model_validate(run["standards"][proposal.standard_ref])
        frozen = read_frozen(run)
        confirmations = run["review"].get("confirmed_joins", [])
        strict = bool(run.get("strict_relationship_review"))
        if run.get("columnar"):
            replayed = digest(execute_tables(
                store, proposal, standard, frozen, run["inputs"], run["join_evidence"], confirmations, persist=False,
                strict_relationships=strict,
            ))
        else:
            replayed = digest(execute(proposal, standard, frozen, run["inputs"], confirmations,
                                      evidence=run["join_evidence"] if strict else None,
                                      strict_relationships=strict, legacy_engine=not strict))
        expected = run["version"]["content_digest"]
        result = {"matches": replayed == expected, "content_digest": replayed, "expected_digest": expected,
                  "input_snapshots": run["inputs"], "model_calls": 0}
        store.audit(run["id"], {"actor": actor.name, "action": "replay", **result})
        if not result["matches"]:
            raise IntegrityError("复跑产物与已登记的版本不同。")
        return result

    @app.get("/v1/runs/{run_id}/audit")
    def audits(run_id: UUID, actor: Identity):
        if actor.role != "approver":
            raise HTTPException(403, "审计需要审批员权限。")
        return store.audits(visible(run_id, actor)["id"])

    @app.get("/v1/datasets/{dataset}/versions")
    def versions(dataset: str, actor: Identity):
        return [{**run["version"], "state": run["state"]} for run in store.versions()
                if in_deployment(run) and run["version"]["dataset"] == dataset
                and (actor.role != "requester" or run["owner"] == actor.name)]

    def allowed_version(dataset: str, version: UUID, purpose_ref: str, actor: Actor, action: str) -> dict:
        run = store.get(str(version))
        if run is None or not in_deployment(run) or run.get("version", {}).get("dataset") != dataset:
            raise HTTPException(404, "数据版本不存在。")
        grant = run.get("release", {})
        if run["state"] != "released":
            refuse(run, actor, action, "version_not_released", purpose_ref)
        if actor.name != grant["recipient"] or actor.role != "requester":
            refuse(run, actor, action, "recipient_mismatch", purpose_ref)
        if purpose_ref != grant["purpose_ref"] or purpose_ref not in actor.purposes:
            refuse(run, actor, action, "purpose_mismatch", purpose_ref)
        if settings.autonomy and settings.autonomy.restricted_fields:
            from .optimization_catalog import uses_restricted_output

            if uses_restricted_output(run, settings.autonomy.restricted_fields):
                refuse(run, actor, action, "restricted_output_policy", purpose_ref)
        if "builder" in run:
            from .dataset_builder import get_primary_base
            protected = {(field.source, field.field) for field in settings.autonomy.restricted_fields}
            try:
                get_primary_base(run, store, protected)
            except Conflict:
                refuse(run, actor, action, "underlying_grant_unavailable", purpose_ref)
        if str(version) != grant["version"] or run["version"]["content_digest"] != grant["content_digest"]:
            raise IntegrityError("授权与该数据版本的内容指纹不同。")
        check_version(run, verify_files=False)
        return run

    @app.post("/v1/datasets/{dataset}/versions/{version}/analysis")
    def mining(dataset: str, version: UUID, request: MiningRequest, actor: Identity):
        run = allowed_version(dataset, version, request.purpose_ref, actor, "analysis_read")
        bundle = run["bundle"]
        method_version = 2 if run.get("columnar") else 1
        try:
            if run.get("columnar"):
                result = analyze_table(store.file(bundle["files"]["data"]), bundle, request)
            else:
                result = analyze(bundle, request)
        except MiningError as error:
            raise HTTPException(422, str(error)) from None
        payload = {"method": request.method, "method_version": method_version,
                   "parameters": request.model_dump(mode="json", exclude={"method", "purpose_ref"}),
                   "source": {"dataset": dataset, "version": str(version), "standard_ref": run["version"]["standard_ref"],
                              "content_digest": run["version"]["content_digest"], "purpose_ref": request.purpose_ref},
                   "result": wire(result) if method_version == 2 else result}
        result_digest = digest(payload)
        store.audit(run["id"], {"actor": actor.name, "action": "analysis_read", "result": "allowed", "version": str(version),
                                "method": request.method, "method_version": method_version, "parameters": payload["parameters"],
                                "purpose_ref": request.purpose_ref, "analysis_digest": result_digest})
        return JSONResponse(content={**payload, "analysis_digest": result_digest}, headers={"Cache-Control": "private, no-store"})

    @app.get("/v1/datasets/{dataset}/versions/{version}/artifacts/{kind}")
    def artifact(dataset: str, version: UUID, kind: str, purpose_ref: str, actor: Identity,
                 format: Literal["json", "parquet"] = "json"):
        run = allowed_version(dataset, version, purpose_ref, actor, "artifact_read")
        bundle = run["bundle"]
        headers = {"Cache-Control": "private, no-store"}
        if kind == "manifest":
            value = {**run["version"], "input_snapshots": run["inputs"],
                     "plan_digest": run["approved_plan_digest"], "purpose_ref": purpose_ref}
            if run.get("columnar"):
                value["files"] = bundle["files"]
        elif run.get("columnar") and kind in {"data", "lineage", "quality"}:
            path = store.file(bundle["files"]["exceptions" if kind == "quality" else kind])
            if format == "parquet":
                response = FileResponse(path, media_type="application/vnd.apache.parquet",
                                        filename=f"{dataset}-{kind}.parquet", headers=headers)
            else:
                response = StreamingResponse(json_table_artifact(path, bundle, kind),
                                             media_type="application/json", headers=headers)
        elif kind in bundle:
            if kind == "files":
                raise HTTPException(404, "交付件不存在。")
            value = bundle[kind]
        else:
            raise HTTPException(404, "交付件不存在。")
        if not (run.get("columnar") and kind in {"data", "lineage", "quality"}):
            if format == "parquet":
                raise HTTPException(422, "该交付件只提供 JSON。")
            response = JSONResponse(content=value, headers=headers)
        store.audit(run["id"], {"actor": actor.name, "action": "artifact_read", "result": "allowed",
                                "version": str(version), "kind": kind, "purpose_ref": purpose_ref})
        return response

    install_exploration(app, store, identity, allowed_version)
    if settings.autonomy is not None:
        from .autonomy_api import install_autonomy

        install_autonomy(app, settings, store, identity)
        if settings.dataset_builder is not None:
            from .autonomy_api import AutonomyService
            from .dataset_builder import install_builder
            from .platform_api import install_platform

            builder = install_builder(app, AutonomyService(settings, store), identity)
            install_platform(app, builder, identity, allowed_version)
    return app
