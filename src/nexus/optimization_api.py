"""Semantic-first workflows with stage-scoped, versioned expert intervention."""

from copy import deepcopy
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, Header, HTTPException
from pydantic import ValidationError

from .autonomy_contracts import AutonomyPlan, AutonomyRequest
from .autonomy_delivery import materialize
from .autonomy_planning import UnderstandingSession, document, mapping_key, quality_key, shareable
from .conditional_governance import compare_candidates, conditional_context, dependencies, reference_plan
from .contracts import Standard
from .decision_evidence import measured_choices
from .governance_dependencies import (assess_questions, bind_declared_foreign_key_labels, capture, compact_model_context,
                                       complete_required_variables, pending_definitions, plan_requirements)
from .knowledge_transfer import expert_derived, old_roles, revalidate_transfers, role_hints, stale_transfers
from .model import ChatModel, ModelError
from .optimization_catalog import known_definitions, persist_optimization, version_ref
from .optimization_contracts import DEFINITION_STAGES, PLAN_SECTIONS, Cleanup, Definition, Intervention, OptimizationRequest, Variable
from .optimization_definitions import (apply_definition_section, assess_definition, binding, blocker, children, compile_groups,
                                       field_key, group_key, identity, plan_nodes, plan_stage, semantic_schemas, variable_key)
from .optimization_investigation import compact_context, investigation_evidence, review_payload
from .plan_bindings import bind_output_primary_key
from .sources import SourceError
from .store import Conflict, IntegrityError, digest, now


def workflow_bundle(session, plan, measured, inputs, confirmed, work, *, base_bundle=None):
    bundle = base_bundle if base_bundle is not None else materialize(session, plan, measured, inputs, confirmed)
    selected = [group for group in work["definition"]["groups"] if group["selected"]]
    bundle["dictionary"]["semantic_definition"] = {
        "digest": work["definition_digest"], "groups": [
            {"id": group["id"], "label": group["label"], "output": group["output"]["name"]}
            for group in selected],
    }
    bundle["lineage"]["semantic_definition_digest"] = work["definition_digest"]
    return bundle


def replay_optimization(run, store):
    if digest(run["approved_plan"]) != run["approved_plan_digest"]:
        raise IntegrityError("治理计划的指纹不一致。")
    session = restore_session(run, store, effective=True)
    plan = AutonomyPlan.model_validate(run["approved_plan"])
    return digest(workflow_bundle(session, plan, session.assess(plan), run["inputs"], run["autonomy_confirmed"], run["optimization"]))


def restore_session(run, store, *, effective=False):
    schemas = run.get("effective_schemas") if effective else None
    snapshots = {name: store.snapshot(ref) for name, ref in run["inputs"].items()}
    standards = {key: Standard.model_validate(value) for key, value in run["autonomy_standards"].items()}
    return UnderstandingSession(snapshots, schemas or run["autonomy_schemas"],
                                AutonomyRequest.model_validate(run["request"]["query"]), standards)


def public(run):
    names = ("id", "owner", "created_at", "request", "state", "revision", "successor_id", "prior_state",
             "pending", "active_plan", "plan_digest", "version", "release", "error")
    result = {key: run[key] for key in names if key in run}
    if "assessment" in run:
        result["assessment"] = shareable(run["assessment"])
    work = run["optimization"]
    fields = ("workflow_id", "parent_id", "number", "mode", "definition", "definition_digest", "definition_checks",
              "change", "catalog_impact", "knowledge", "knowledge_reused", "definition_proposal", "plan_proposal",
              "definition_confirmation", "stage", "cleaning_enforce", "model_status", "constraints", "investigation",
              "knowledge_transfer", "knowledge_transferred", "scoped_delivery", "dependency_report", "declared_label_bindings",
              "definition_completion", "sql_validation", "sql_repair")
    result["optimization"] = {key: work[key] for key in fields if key in work}
    if review := work.get("business_review"):
        result["optimization"]["business_review"] = {"state": review["state"]}
    if run.get("bundle"):
        result["quality"] = {key: run["bundle"]["quality"][key] for key in ("accepted", "quarantined", "filtered")}
    return result


def same_snapshot_expert_definitions(known, run, store):
    previous = {}
    reusable = set()
    for node, asset in known.items():
        proof = asset["proof"]
        if not node.startswith("variable:") or proof["basis"] != "expert" or not proof.get("run_id"):
            continue
        origin = proof["run_id"]
        if origin not in previous:
            previous[origin] = store.get(origin)
        source_run = previous[origin]
        if (source_run is not None and source_run["autonomy_organization"] == run["autonomy_organization"]
                and source_run["request"]["purpose_ref"] == run["request"]["purpose_ref"]
                and all(run["inputs"].get(source) == source_run["inputs"].get(source) for source in asset["dependencies"])):
            reusable.add(node)
    return reusable


def same_variable_semantics(recorded, proposed):
    return (all(getattr(recorded, key) == getattr(proposed, key)
                for key in ("field", "semantic", "kind", "unit", "codes", "time_role", "sensitivity"))
            and (recorded.usage == "exclude") == (proposed.usage == "exclude"))


def merge_known(definition, known, same_snapshot=()):
    variables = []
    for item in definition.variables:
        node = variable_key(item.field)
        archive = known.get(node)
        if archive:
            recorded = Variable.model_validate(archive["payload"]["definition"])
            if ((node in same_snapshot and same_variable_semantics(recorded, item))
                    or (not item.alternatives and identity(recorded) == identity(item))):
                item = recorded
        variables.append(item)
    included = {variable_key(item.field) for item in variables}
    variables.extend(Variable.model_validate(asset["payload"]["definition"])
                     for key, asset in known.items()
                     if key.startswith("variable:") and key not in included and len(variables) < 128)
    return Definition.model_validate({**document(definition), "variables": variables})


def revise_plan(plan, stage, changes):
    fields = PLAN_SECTIONS.get(stage, ("quality",) if stage == "cleaning" else ())
    if not changes or set(changes) - set(fields):
        raise ValueError("请只提交当前阶段可修改的计划字段。")
    return AutonomyPlan.model_validate({**document(plan), **changes})


def assert_group_mapping(definition, plan):
    by_target = {item.target: item for item in plan.mappings}
    if any(group.selected and (group.output.name not in by_target or
           mapping_key(by_target[group.output.name]) != mapping_key(group.mapping())) for group in definition.groups):
        raise ValueError("该映射受交付分组约束。请在分组阶段修改口径。")


def assert_dataset_scope(session, plan):
    request = session.request
    if request.targets or request.standard_ref:
        standard = session.standards.get(request.standard_ref)
        primary = standard.primary_key if standard else request.primary_key or request.targets[0].name
        if plan.proposed_targets or plan.primary_key not in {None, primary}:
            raise ValueError("登记标准或请求已固定字段与主键。可修改行来源或用新目标重新发起。")


def definition_delta(before, after):
    old, new = children(before), children(after)
    changed = {key for key in old.keys() | new.keys() if key not in old or key not in new
               or binding(old[key]) != binding(new[key])}
    refs = set()
    for key in changed:
        for item in (old.get(key), new.get(key)):
            if isinstance(item, Variable):
                refs.add(field_key(item.field))
            elif item is not None:
                refs.update(field_key(ref) for ref in item.fields)
    return sorted(changed), refs


def removed_definitions(before, after):
    old, new = children(before), children(after)
    return sorted(key for key, value in old.items() if key not in new or
                  key.startswith("group:") and value.selected and not new[key].selected)


def impact(before, after, changed_fields):
    old = {(kind, name): (key, refs) for kind, key, _, refs, name in plan_nodes(before)}
    new = {(kind, name): (key, refs) for kind, key, _, refs, name in plan_nodes(after)}
    affected = {"mapping": [], "relationship": [], "quality": []}
    for node in sorted(old.keys() | new.keys()):
        fields = [f"{source}.{column}" for entries in (old.get(node), new.get(node)) if entries
                  for source, columns in entries[1].items() for column in columns]
        if changed_fields.intersection(fields) or old.get(node) != new.get(node):
            affected[node[0]].append(node[1])
    return affected


def approval_signatures(plan, definition, run):
    variables = {field_key(item.field): binding(item) for item in definition.variables}
    signatures = {}
    for _, node, _, refs, _ in plan_nodes(plan):
        columns = sorted({f"{name}.{field}" for name, group in refs.items() for field in group})
        signatures[node] = digest([node, [variables.get(field) for field in columns], [run["inputs"].get(name) for name in sorted(refs)]])
    signatures["standard_selection"] = digest([plan.standard_ref, plan.root, plan.primary_key,
                                                [document(item) for item in plan.proposed_targets]])
    for text in plan.uncertainties:
        key = "question_" + digest(text)[:24]
        signatures[key] = digest([key, sorted(variables.items()), run["inputs"]])
    return signatures


class OptimizationService:
    def __init__(self, autonomy):
        self.autonomy = autonomy
        self.store, self.model, self.catalog = autonomy.store, autonomy.model, autonomy.catalog
        self.restricted = {field_key(item) for item in autonomy.config.restricted_fields}
        self.external = isinstance(self.model, ChatModel) and self.model.host not in {"127.0.0.1", "localhost", "::1"}
        self.expert_transfer = autonomy.config.allow_expert_model_guidance or not self.external
        self.grounded = autonomy.config.dependency_governance and autonomy.config.grounded_planning
        self.sql_validation = None
        if autonomy.config.sql_plan_validation:
            try:
                from . import plan_validation
            except ModuleNotFoundError as error:
                raise ValueError("SQL plan validation requires the Nexus plan-validation extra.") from error
            self.sql_validation = plan_validation

    def authorize_model(self, run, *, expert=False):
        self.autonomy.model_policy(run["inputs"])
        if expert and not self.expert_transfer:
            raise HTTPException(403, "部署尚未授权向外部模型传送专家定义或修改说明。")
        if expert and self.external and any(item["from_field"]["source"] not in self.autonomy.config.model_sources
                                           for item in run["optimization"].get("transfer_proofs", {}).values()):
            raise HTTPException(403, "历史资产的来源未获外部模型使用许可。")

    def legacy_hints(self, session, run):
        assets = self.autonomy.prior_knowledge(run["autonomy_scope"], run["request"]["purpose_ref"],
                                               set(run["inputs"]), session.request)
        return [{"kind": asset["kind"], "version": asset["version"], "definition": asset["payload"]["definition"]}
                for asset in assets if asset["kind"] in {"semantic", "mapping", "relationship", "quality"}
                and (self.expert_transfer or asset["proof"]["basis"] != "expert")][:40]

    def model_definition(self, session, run, known, *, before=None, stage=None, instruction=None, roles=()):
        self.authorize_model(run, expert=instruction is not None)
        method = getattr(self.model, "define_semantics", None)
        if method is None:
            raise ModelError("模型适配器没有语义定义接口。")
        context = {**session.context(), "legacy_knowledge": self.legacy_hints(session, run), "known_definitions": [
            {"node": key, "version": asset["version"], "definition": asset["payload"]["definition"]}
            for key, asset in list(known.items())[:80]
            if self.expert_transfer or not expert_derived(asset)]}
        if roles and self.expert_transfer:
            view = [row for row in roles if not self.external or row[1].field.source in self.autonomy.config.model_sources]
            context["known_role_candidates"] = role_hints(view, session, self.autonomy.config.portable_role_namespaces, self.restricted,
                                                          include_sensitivity=self.grounded)
        if instruction is not None:
            context.update(previous_definition=document(before), stage=stage, expert_instruction=instruction)
        elif self.autonomy.config.definition_format == "field_map":
            context["definition_format"] = "field_map"
        if self.autonomy.config.conditional_governance:
            context["conditional_governance"] = True
        if self.autonomy.config.dependency_governance:
            context["dependency_governance"] = True
        if self.autonomy.config.proof_based_autonomy and session.request.targets:
            context["declared_contract_guidance"] = (
                "Use declared semantic IDs exactly where available and applicable. A direct projection into a named "
                "target is a mapping, so leave groups empty unless the user asked for actual grouping. No further "
                "business question is needed for a declared fact unless you identify a concrete inconsistency. "
                "Ask only questions that change this task's output, relationships or rules. Excluded notes and "
                "hypothetical future changes do not need a question.")
        if self.grounded:
            context = compact_model_context({**context, "grounded_planning": True})
        proposal, receipt = method(context, "initial" if instruction is None else "expert")
        work = run["optimization"]
        draft = (capture(work, proposal, "definition", Definition) if self.autonomy.config.dependency_governance
                 else Definition.model_validate(proposal))
        run["optimization"]["definition_proposal"] = {"proposal": document(draft), "receipt": receipt,
                                                      "context_digest": digest(context)}
        return draft

    def plan_with_model(self, session, run, definition, plan, *, stage=None, instruction=None, advisory=None):
        work = run["optimization"]
        self.authorize_model(run, expert=bool(work["attestations"] or work["constraints"] or work["used_expert_knowledge"]
                                             or work["answered"] or work["plan_answers"] or work["plan_locks"]))
        signatures = approval_signatures(plan, definition, run) if plan is not None else {}
        answers = {key: value for key, value in work["plan_answers"].items()
                   if signatures.get(key) == work["plan_confirmations"][key]}
        continuation = self.autonomy.config.conditional_governance
        if continuation:
            observed = compact_context(session, Definition(), ())
            observed["candidate_relationships"] = observed["candidate_relationships"][:4]
            observed["candidate_quality"] = observed["candidate_quality"][:2]
            summarized = definition.model_dump(mode="json", exclude_defaults=True,
                                               exclude={"variables": {"__all__": {"evidence", "confidence"}},
                                                        "groups": {"__all__": {"evidence", "confidence"}}})
        else:
            observed, summarized = session.context(), document(definition)
        context = {**observed, "legacy_knowledge": self.legacy_hints(session, run), "governance": {
            "definition": summarized, "mode": work["mode"], "constraints": work["constraints"],
            "locked_sections": work["plan_locks"], "affected_fields": work.get("change", {}).get("fields", []),
            "approved_answers": {key: value["reason"] for key, value in list(
                {**work["answered"], **answers}.items())[-32:]},
            "stage": stage,
        }}
        if continuation:
            context["governance"]["certified_continuation"] = True
        tracked = self.autonomy.config.dependency_governance
        if tracked:
            context["governance"]["dependency_governance"] = True
        if plan is not None:
            context.update(previous_plan=document(plan), assessment=shareable(session.assess(plan)), probe_results=[])
        elif advisory is not None:
            # Advice is only context. A failed model call cannot promote an unapproved candidate.
            context["governance"]["previous_conditional_relationships"] = [
                item.model_dump(mode="json", exclude_defaults=True, exclude={"evidence", "confidence"})
                for item in advisory.associations[:3]]
        if instruction is not None:
            context["governance"]["expert_instruction"] = instruction
        if self.grounded:
            context["governance"]["grounded_planning"] = True
            context = compact_model_context(context)
        phase = "initial" if plan is None and instruction is None else "review"
        draft, receipt = self.autonomy.propose(context, phase)
        if tracked:
            draft = capture(work, draft, "plan", AutonomyPlan)
        record = {"proposal": document(draft), "receipt": receipt}
        work["plan_proposal"] = record
        bound = self.bind_plan(session, draft, record, "initial")
        if (self.grounded or self.sql_validation) and phase == "initial" and work["parent_id"] is None:
            # The first complete plan is locally assessed even when its advisory probes would need another request.
            return bound
        candidate, measured, blockers, _ = self.assess_plan(run, session, definition, bound)
        if draft.probes or blockers:
            probes = session.probe(candidate)
            if continuation:
                evidence = {"assessment": shareable(measured), "probes": probes, "contrasts": []}
                review = review_payload(candidate, evidence, context)
                review.update(primary_key=context["primary_key"])
                review["governance"] = {key: value for key, value in review["governance"].items()
                                        if key in {"definition", "certified_continuation", "constraints", "expert_instruction",
                                                   "dependency_governance", "grounded_planning"}}
            else:
                review = {**context, "previous_plan": document(candidate), "assessment": shareable(measured),
                          "governance_blockers": blockers, "probe_results": probes}
            try:
                revised, recheck = self.autonomy.propose(review, "review")
            except ModelError as error:
                if not continuation or instruction is not None or not blockers:
                    raise
                # Keep the fresh post-certification proposal for independent assessment.
                # The same blockers remain in force when finish reassesses the plan.
                record["review_error"] = str(error)
                return bound
            receipt = {"proposal": receipt, "review": recheck}
            if tracked:
                revised = capture(work, revised, "plan", AutonomyPlan)
        else:
            revised = draft
        record.update(reviewed=document(revised), receipt=receipt)
        return self.bind_plan(session, revised, record, "review")

    def define(self, run, base, definition, known):
        work = run["optimization"]
        config = self.autonomy.config
        stale = stale_transfers(base, definition, known, config.portable_role_namespaces, self.restricted)
        checks, accepted, issues = assess_definition(base, definition, work, self.restricted, known,
                                                     authoritative_labels=config.proof_based_autonomy,
                                                     stale_transfers=stale)
        used_expert = any(basis == "transfer" or (basis == "catalog" and expert_derived(known[key]))
                          for key, basis in accepted.items())
        work.update(definition=document(definition), definition_checks=checks, accepted=accepted, used_expert_knowledge=used_expert)
        run["effective_schemas"] = semantic_schemas(base.schemas, definition, accepted)
        return [*issues, *pending_definitions(work, run["inputs"])]

    def complete_first_plan(self, run, base, session, definition, plan, known, issues):
        work = run["optimization"]
        if self.grounded and work["parent_id"] is None:
            extended, report = complete_required_variables(base, definition, plan, self.restricted)
            work["definition_completion"] = report
            if extended != definition:
                issues = self.define(run, base, extended, known)
                run["pending"] = list(issues)
                session = UnderstandingSession(base.snapshots, run["effective_schemas"], base.request, base.standards)
                return extended, session, issues
        return definition, session, issues

    def investigate(self, session, run, definition, pending):
        work = run["optimization"]
        self.authorize_model(run, expert=bool(work["used_expert_knowledge"] or work["attestations"] or work["constraints"]))
        context = compact_context(session, definition, pending)
        initial, receipt = self.autonomy.propose(context, "initial")
        record = work["plan_proposal"] = {"proposal": document(initial), "receipt": receipt}
        bound = self.bind_plan(session, initial, record, "initial")
        evidence = investigation_evidence(session, bound)
        investigation = work["investigation"] = {**evidence, "decision": "ask_expert", "requires_definition_review": True}
        revised, review = self.autonomy.propose(review_payload(bound, evidence, context), "review")
        record.update(reviewed=document(revised), receipt={"proposal": receipt, "review": review})
        investigation["review_assessment"] = shareable(session.assess(self.bind_plan(session, revised, record, "review")))
        investigation["expert_questions"] = list(revised.uncertainties[:4])

    def investigate_conditions(self, session, run, definition, pending):
        work = run["optimization"]
        self.authorize_model(run, expert=bool(work["used_expert_knowledge"] or work["attestations"] or work["constraints"]
                                             or work["answered"] or work["plan_answers"] or work["plan_locks"]))
        protected = self.restricted | {field_key(item.field) for item in definition.variables
                                       if item.sensitivity == "restricted" or item.usage == "exclude"}
        context = conditional_context(session, definition, pending, protected)
        if self.autonomy.config.dependency_governance:
            context["governance"]["dependency_governance"] = True
            context["candidate_relationships"] = context["candidate_relationships"][:5]
            context["candidate_quality"] = context["candidate_quality"][:2]
        if self.autonomy.config.proof_based_autonomy and session.request.targets:
            verified = work["accepted"]
            governance = context["governance"]
            governance["verified_variables"] = [
                {"field": document(item.field), "semantic": item.semantic}
                for item in definition.variables if variable_key(item.field) in verified and field_key(item.field) not in protected]
            governance["unverified_variables"] = [
                item for item in governance["unverified_variables"]
                if "variable:" + item["field"]["source"] + "." + item["field"]["field"] not in verified]
            governance["scope_guidance"] = (
                "Use only the requested output mappings and the active relationships required to compute them. "
                "A verified role with no inconsistent evidence needs no question. Keep genuine unresolved scope. "
                "For a primary key test a unique rule with empty params suffices.")
        if self.grounded:
            context["governance"]["grounded_planning"] = True
            context = compact_model_context(context)
        proposal, receipt = self.autonomy.propose(context, "initial")
        if self.autonomy.config.dependency_governance:
            proposal = capture(work, proposal, "plan", AutonomyPlan)
        record = work["plan_proposal"] = {"proposal": document(proposal), "receipt": receipt}
        draft = self.bind_plan(session, proposal, record, "initial")
        if self.sql_validation:
            draft, _ = self.audit_sql_plan(run, session, definition, draft, repair=True)
        work["investigation"] = compare_candidates(session, definition, draft, pending, run["inputs"], protected, work["accepted"])
        if self.autonomy.config.proof_based_autonomy:
            _, work["investigation"]["relationship_decisions"] = measured_choices(session, draft, protected,
                                                                                  independent_scope=self.grounded)
        return draft

    def scoped_plan(self, run, session, definition, plan, issues):
        work = run["optimization"]
        status = work["scoped_delivery"] = {"status": "held"}
        plan = plan.model_copy(update={"probes": (), "understanding": (),
                                       "associations": tuple(item for item in plan.associations if item.use_for_delivery)})
        plan, measured, pending, confirmed = self.assess_plan(run, session, definition, plan, sql_gate=True)
        used = dependencies(plan)
        required = {"variable:" + field for field in used}
        protected = self.restricted | {field_key(item.field) for item in definition.variables
                                       if item.sensitivity == "restricted" or item.usage == "exclude"}
        if self.autonomy.config.dependency_governance or "definition_questions" in work or "plan_questions" in work:
            questions = self.check_dependencies(run, session, definition, plan, measured, required, protected, pending)
            issues = [item for item in issues if item["reason"] != "dependency_question_pending"]
            run["pending"] = [*issues, *questions]
            pending = [*pending, *questions]
        if work["mode"] != "fully_ai" or not (session.request.targets or session.request.standard_ref):
            status["reason"] = "explicit_output_contract_required"
            return None
        if used & protected or required - work["accepted"].keys():
            status["reason"] = "plan_references_unverified_or_restricted_fields"
            return None
        if any(item["hard"] or not item["id"].startswith("variable:") or item["id"] in required
               or item["reason"] not in {"business_definition_unverified", "ambiguous_variable"} for item in issues):
            status["reason"] = "definition_issue_requires_resolution"
            return None
        if pending or not measured["targets"] or not any(item["supported"] for item in measured["quality"].values()):
            status["reason"] = "formal_plan_has_pending_checks"
            return None
        status.update(status="validated_for_execution", deferred=issues)
        return plan, measured, confirmed

    def check_dependencies(self, run, session, definition, plan, measured, required, protected, pending):
        work = run["optimization"]
        questions, blockers = assess_questions(session, plan, definition, measured, work, run["inputs"], protected)
        signatures = {"snapshot_digest": digest(run["inputs"]), "plan_digest": digest(document(plan))}
        work["dependency_report"] = {**signatures, "questions": questions,
                                     "notes": {key: work.get(key + "_notes", []) for key in ("definition", "plan")},
                                     "completeness": plan_requirements(plan, definition, measured, work["accepted"], required,
                                                                       [*pending, *blockers])}
        return blockers

    def bind_plan(self, session, draft, record, stage):
        if not self.autonomy.config.bind_output_keys:
            return draft
        bound = bind_output_primary_key(session, draft)
        if bound is not draft:
            record.setdefault("primary_key_bindings", {})[stage] = {"source": draft.primary_key, "target": bound.primary_key}
        return bound

    def repair_sql_plan(self, run, session, plan, report, protected):
        from .plan_repair import PlanRepairChoice, REPAIR_PROMPT, model_context, repair_options

        work = run["optimization"]
        choices = {}
        for key, (candidate, details) in repair_options(session, plan, report["issues"]).items():
            checked, _ = self.sql_validation.check_plan(session, candidate, protected)
            if checked["status"] == "passed":
                choices[key] = (candidate, details)
        if not choices or not callable(complete := getattr(self.model, "complete", None)):
            return None
        audit = work["sql_repair"] = {"attempts": 1, "status": "requested", "options": list(choices),
                                       "before_plan_digest": report["plan_digest"]}
        try:
            self.authorize_model(run, expert=bool(work["used_expert_knowledge"] or work["attestations"]))
            context = model_context(session, report["issues"], choices, protected)
            choice, receipt = complete(context, REPAIR_PROMPT, "plan_repair_json_schema", PlanRepairChoice, max_tokens=600)
            audit["receipt"] = receipt
        except (HTTPException, ModelError, ValidationError) as error:
            audit.update(status="model_failed", failure=type(error).__name__)
            return None
        selected = choices.get(choice.option_id)
        if selected is None:
            audit.update(status="declined" if choice.option_id is None else "rejected_option", selection=choice.option_id)
            return None
        candidate, _ = selected
        checked, projection = self.sql_validation.check_plan(session, candidate, protected)
        if checked["status"] != "passed":
            audit.update(status="failed_revalidation", selection=choice.option_id, issues=checked["issues"])
            return None
        audit.update(status="applied", selection=choice.option_id, applied_plan=document(candidate),
                     applied_plan_digest=checked["plan_digest"])
        return candidate, checked, projection

    def audit_sql_plan(self, run, session, definition, plan, *, repair=False):
        work = run["optimization"]
        protected = self.restricted | {field_key(item.field) for item in definition.variables
                                       if item.sensitivity == "restricted" or item.usage == "exclude"}
        audit = work.setdefault("sql_validation", {"snapshot_digest": digest(run["inputs"])})
        scope = digest([document(plan), sorted(protected)])
        if audit.get("scope_digest") != scope:
            report, projection = self.sql_validation.check_plan(session, plan, protected)
            audit.setdefault("before_repair", report)
            if repair and work["parent_id"] is None and not work.get("sql_repair") and report["status"] == "failed":
                revised = self.repair_sql_plan(run, session, plan, report, protected)
                if revised is not None:
                    plan, report, projection = revised
                    scope = digest([document(plan), sorted(protected)])
            shadow = self.sql_validation.compare_shadow(session, projection) if projection else {
                "status": "not_run", "reason": report.get("shadow_subset", "validation_not_passed_or_no_outputs")}
            audit.update(scope_digest=scope, current=report, shadow=shadow)
        issues = []
        for item in audit["current"]["issues"]:
            blocker(issues, "sql:" + digest(item)[:24], "dataset", item["code"], hard=True)
        if audit["shadow"]["status"] in {"failed", "mismatch"}:
            blocker(issues, "sql:shadow", "dataset", "independent_shadow_disagrees", hard=True)
        return plan, issues

    def assess_plan(self, run, session, definition, plan, *, sql_gate=False):
        work = run["optimization"]
        plan, issues = compile_groups(session, plan, definition)
        if sql_gate and self.sql_validation:
            plan, sql_issues = self.audit_sql_plan(run, session, definition, plan)
            issues.extend(sql_issues)
        measured = session.assess(plan)
        signatures = approval_signatures(plan, definition, run)
        confirmed = {key for key, sig in work["plan_confirmations"].items() if key in signatures and signatures[key] == sig}
        defined = {field_key(item.field): item for item in definition.variables}
        protected = self.restricted | {key for key, item in defined.items()
                                        if item.sensitivity == "restricted" or item.usage == "exclude"}
        for item in plan.mappings:
            refs = {field_key(ref) for ref in item.inputs}
            if refs & protected:
                blocker(issues, mapping_key(item), "sensitivity", "mapping_uses_restricted_field", hard=True)
            elif any("variable:" + key not in work["accepted"] for key in refs):
                blocker(issues, mapping_key(item), "variables", "mapping_inputs_need_definitions", hard=True)

        for group in definition.groups:
            if group.selected and group_key(group) in work["accepted"]:
                key = mapping_key(group.mapping())
                tested = measured["mappings"].get(key, {})
                if tested.get("valid") and tested.get("evidence", {}).get("operation_verified"):
                    confirmed.add(key)
        quality = {quality_key(item): item for item in plan.quality}
        for key in work["cleaning_enforce"]:
            if key in quality and quality[key].kind != "outlier" and measured["quality"][key]["valid"]:
                confirmed.add(key)
            else:
                blocker(issues, key, "cleaning", "invalid_cleanup_rule_reference", hard=True)
        for item in measured["blockers"]:
            if item["hard"] or item["id"] not in confirmed:
                stage = plan_stage(item["id"], plan)
                issues.append({**item, "stage": stage})
        return plan, measured, issues, confirmed

    def finish(self, run, base, definition, known, prior_plan=None, *, plan=None, replan=False, plan_stage_name=None,
               instruction=None, previous_investigation=None):
        work = run["optimization"]
        definition_issues = self.define(run, base, definition, known)
        if self.grounded and work["parent_id"] is None and base.request.dataset and not definition.variables:
            blocker(definition_issues, "definition:variables", "variables", "no_semantic_variables")
        chosen = plan or prior_plan
        run["pending"] = list(definition_issues)
        advisory = reference_plan(previous_investigation) if self.autonomy.config.conditional_governance else None
        advisory = AutonomyPlan.model_validate(advisory) if advisory else None
        if not definition_issues:
            session = UnderstandingSession(base.snapshots, run["effective_schemas"], base.request, base.standards)
            if replan or instruction is not None:
                try:
                    draft = self.plan_with_model(session, run, definition, chosen, stage=plan_stage_name,
                                                 instruction=instruction, advisory=advisory)
                    if instruction:
                        section = PLAN_SECTIONS.get(plan_stage_name, ("quality",))
                        rejected_locks = set(section) & work["plan_locks"].keys()
                        for column in rejected_locks:
                            del work["plan_locks"][column]
                        chosen = revise_plan(chosen or AutonomyPlan(), plan_stage_name,
                                             {key: document(draft)[key] for key in section})
                        if plan_stage_name == "mappings":
                            assert_group_mapping(definition, chosen)
                        elif plan_stage_name == "dataset":
                            assert_dataset_scope(session, chosen)
                    else:
                        chosen = draft
                    work["model_status"] = "plan_generated"
                except (ModelError, HTTPException, ValidationError) as error:
                    if instruction:
                        raise
                    work["model_status"] = error.detail if isinstance(error, HTTPException) else str(error)
                    if chosen is not None:
                        blocker(run["pending"], "model:replan", "dataset", "model_replan_needed")
            if chosen is None:
                blocker(run["pending"], "plan:missing", "dataset", "no_delivery_plan", hard=True)
            else:
                chosen = AutonomyPlan.model_validate({**document(chosen), **work["plan_locks"]})
                if self.sql_validation:
                    chosen, _ = self.audit_sql_plan(run, session, definition, chosen,
                                                    repair=replan and not instruction and not work["plan_locks"])
                definition, session, definition_issues = self.complete_first_plan(run, base, session, definition, chosen,
                                                                                  known, definition_issues)
                chosen, measured, plan_issues, confirmed = self.assess_plan(run, session, definition, chosen, sql_gate=True)
                if self.autonomy.config.dependency_governance or "plan_questions" in work or "definition_questions" in work:
                    used = dependencies(chosen.model_copy(update={"associations": tuple(
                        item for item in chosen.associations if item.use_for_delivery)}))
                    required = {"variable:" + field for field in used}
                    protected = self.restricted | {field_key(item.field) for item in definition.variables
                                                   if item.sensitivity == "restricted" or item.usage == "exclude"}
                    if used & protected or required - work["accepted"].keys():
                        blocker(plan_issues, "dependency:required_fields", "dataset", "required_dependencies_unverified", hard=True)
                    plan_issues += self.check_dependencies(run, session, definition, chosen, measured, required, protected, plan_issues)
                run.update(assessment=measured, autonomy_confirmed=sorted(confirmed))
                run["pending"] += plan_issues
        elif instruction is not None:
            raise Conflict("请先解决语义定义的待核事项，再请求 AI 修订执行计划。")
        elif (self.autonomy.config.conditional_governance or self.autonomy.config.dependency_governance) and replan:
            session = UnderstandingSession(base.snapshots, run["effective_schemas"], base.request, base.standards)
            try:
                draft = self.investigate_conditions(session, run, definition, definition_issues)
                definition, session, definition_issues = self.complete_first_plan(run, base, session, definition, draft,
                                                                                  known, definition_issues)
                if (self.autonomy.config.proof_based_autonomy or self.autonomy.config.dependency_governance) and chosen is None:
                    scoped = self.scoped_plan(run, session, definition, draft, definition_issues)
                    if scoped is not None:
                        chosen, measured, confirmed = scoped
                        run.update(assessment=measured, autonomy_confirmed=sorted(confirmed), pending=[])
                        definition_issues = []
                    elif not definition_issues:
                        # An advisory plan may satisfy definitions but still fail its scope or execution check.
                        blocker(run["pending"], "plan:scoped", "dataset", "provisional_plan_requires_review")
            except (ModelError, HTTPException, ValidationError) as error:
                work["investigation"] = {"status": "unavailable", "mode": "read_only", "requires_definition_review": True,
                                         "input_digest": digest(run["inputs"]),
                                         "reason": error.detail if isinstance(error, HTTPException) else str(error)}
        elif (self.autonomy.config.evidence_first and work["mode"] == "fully_ai" and replan and chosen is None
              and work["parent_id"] is None and all(not item["hard"] or item["reason"] == "invalid_group_operation"
                                                  for item in definition_issues)):
            session = UnderstandingSession(base.snapshots, run["effective_schemas"], base.request, base.standards)
            try:
                self.investigate(session, run, definition, definition_issues)
                work["model_status"] = "investigation_completed"
            except (ModelError, HTTPException, ValidationError) as error:
                work["model_status"] = error.detail if isinstance(error, HTTPException) else str(error)

        plan_document = document(chosen) if chosen is not None else None
        fingerprint = [work["definition"], plan_document, work["cleaning_enforce"], work["constraints"],
                       run["inputs"], work["attestations"], work["plan_confirmations"]]
        if self.autonomy.config.conditional_governance and work.get("investigation"):
            fingerprint.append(work["investigation"])
        if "dependency_report" in work:
            fingerprint.append(work["dependency_report"])
        if "sql_validation" in work:
            fingerprint.append(work["sql_validation"])
        work["definition_digest"] = digest(fingerprint)
        if chosen is not None:
            run.update(active_plan=plan_document, plan_digest=digest(plan_document))
        if "change" in work:
            updated_conditional = reference_plan(work.get("investigation"))
            updated = chosen or (AutonomyPlan.model_validate(updated_conditional) if updated_conditional else None)
            work["change"].update(after_digest=work["definition_digest"],
                                  affected=impact(prior_plan or advisory, updated, set(work["change"]["fields"])))
        if definition_issues:
            run["state"] = "needs_definition_review"
        elif run["pending"]:
            run["state"] = "needs_mapping_review"
        elif not run["assessment"]["targets"]:
            run["state"] = "observed"
        else:
            self.autonomy.finish(run, session, chosen, run["assessment"], run["autonomy_confirmed"])
            # The existing finish step uses the same confirmed plan. The workflow fingerprint travels with delivery.
            bundle = workflow_bundle(session, chosen, run["assessment"], run["inputs"], run["autonomy_confirmed"], work,
                                     base_bundle=run["bundle"])
            run["version"]["content_digest"] = digest(bundle)
        work["stage"] = run["pending"][0]["stage"] if run["pending"] else "dataset"
        return chosen

    def edit(self, action, before, plan, work, session):
        if action.stage in DEFINITION_STAGES:
            definition = apply_definition_section(before, action.changes, action.stage)
            return definition, plan
        changes = dict(action.changes)
        if action.stage == "cleaning" and "enforce" in changes:
            work["cleaning_enforce"] = document(Cleanup.model_validate({"enforce": changes.pop("enforce")}))["enforce"]
            if not changes:
                return before, plan
        plan = revise_plan(plan or AutonomyPlan(), action.stage, changes)
        if action.stage == "mappings":
            assert_group_mapping(before, plan)
        elif action.stage == "dataset":
            assert_dataset_scope(session, plan)
        work["plan_locks"].update({key: document(plan)[key] for key in changes})
        return before, plan

    def confirm(self, action, previous, work, definition, plan):
        allowed = {item["id"]: item for item in previous["pending"] if not item["hard"]
                   and item["stage"] == action.stage and item["id"] not in {"model:replan"}}
        if not action.confirmed or set(action.confirmed) - allowed.keys():
            raise ValueError("请选择当前阶段可确认的事项。")
        items = children(definition)
        signatures = approval_signatures(plan, definition, previous) if plan else {}
        for key in action.confirmed:
            if key in items:
                item = items[key]
                if item.alternatives or isinstance(item, Variable) and item.semantic is None:
                    raise ValueError("请先明确采用哪项业务解释。")
                work["attestations"][key] = {**work["change"]["attestation"], "digest": binding(item)}
            elif key == "definition:checkpoint":
                work["definition_confirmation"] = work["change"]["attestation"]
            elif key == "definition:removal":
                work["removed_refs"] = work.pop("proposed_removals")
                work["removed_nodes"] = sorted(work["removed_refs"])
            elif key.startswith(("definition-question:", "dependency-question:")):
                work["answered"][key] = work["change"]["attestation"]
            elif key in signatures:
                work["plan_confirmations"][key] = signatures[key]
                work["plan_answers"][key] = work["change"]["attestation"]
            else:
                raise ValueError("请先修订当前执行计划。")


def install_optimization(app, autonomy, identity):
    from .autonomy_api import scope_key
    from .business_review import capture_originals, install_business, original_before, start_business

    service = OptimizationService(autonomy)
    store = service.store
    Identity = Annotated[object, Depends(identity)]
    prefix = "/v1/optimization/workflows"
    review_config = autonomy.config.business_review
    if review_config is not None:
        install_business(app, service, identity)

    def visible(run_id, actor):
        run = store.get(str(run_id))
        if (not run or "optimization" not in run or run["autonomy_organization"] != service.catalog.organization or
                actor.role == "requester" and (run["owner"] != actor.name or run["request"]["purpose_ref"] not in actor.purposes)):
            raise HTTPException(404, "语义治理工作流不存在。")
        return run

    if autonomy.config.agent_workspaces:
        from .harness.contracts import PreviewRequest
        from .harness.preview import agent_preview

        @app.post(prefix + "/{run_id}/agent")
        def plan_data_task(run_id: UUID, request: PreviewRequest, actor: Identity):
            return agent_preview(service, visible(run_id, actor), actor, request.requirement)

    if autonomy.config.harness_previews:
        from .harness.contracts import PreviewRequest
        from .harness.preview import preview

        if any(p.allow_request for p in autonomy.config.harness_previews.values()):
            @app.post(prefix + "/{run_id}/harness")
            def harness_request(run_id: UUID, request: PreviewRequest, actor: Identity):
                return preview(service, visible(run_id, actor), actor, requirement=request.requirement)

        @app.post(prefix + "/{run_id}/harness/{name}")
        def harness_preview(run_id: UUID, name: str, actor: Identity):
            return preview(service, visible(run_id, actor), actor, name)

    @app.post(prefix, status_code=201)
    def start(request: OptimizationRequest, actor: Identity,
              idempotency_key: Annotated[str | None, Header(max_length=100)] = None):
        purpose = request.purpose_ref or autonomy.settings.default_purpose
        if actor.role != "requester" or purpose not in actor.purposes:
            raise HTTPException(403, "该账号无权发起这个用途的语义治理。")
        if request.standard_ref and request.standard_ref not in autonomy.standards:
            raise HTTPException(422, "所选标准尚未登记。")
        builder = autonomy.settings.dataset_builder
        mode = "strict" if builder and purpose in builder.strict_purposes else request.governance_mode
        automation = {"autonomous": "fully_ai", "expert": "hybrid", "strict": "confirmation"}.get(mode, request.automation)
        if request.business_facts_first and review_config is None:
            raise HTTPException(422, "部署需要启用业务确认才能先收集来源说明。")
        contract = AutonomyRequest.model_validate(request.model_dump(
            exclude={"automation", "governance_mode", "business_facts_first"}))
        try:
            selected, discovered = autonomy.select(request.source_refs, request.database_refs, 8)
        except SourceError as error:
            raise HTTPException(422, str(error)) from None
        query = {"requirement": request.requirement, "purpose_ref": purpose, "source_refs": list(selected),
                 "query": document(contract), "automation": automation}
        if mode:
            query["governance_mode"] = mode
        if request.business_facts_first:
            query["business_facts_first"] = True
        organization = service.catalog.organization
        idem = f"optimization:{organization}:{idempotency_key}" if idempotency_key else None
        run, created = store.create(actor.name, idem, query)
        if not created:
            if run["state"] == "collecting":
                raise Conflict("该请求仍在读取数据与生成计划。")
            return public(visible(run["id"], actor))
        work = {"workflow_id": run["id"], "parent_id": None, "number": 1, "mode": automation,
                "attestations": {}, "answered": {}, "constraints": {}, "plan_confirmations": {}, "plan_answers": {}, "plan_locks": {},
                "cleaning_enforce": []}
        run.update(optimization=work, autonomy_organization=organization,
                   autonomy_scope=scope_key(contract, purpose, selected))
        before = original_before(review_config, selected, purpose) if review_config is not None else {}
        try:
            snapshots, schemas, refs, observations = autonomy.freeze(selected, discovered)
        except SourceError as error:
            run.update(state="failed", error=str(error))
            return public(store.save(run, {"actor": actor.name, "action": "optimization_source", "result": "failed"}))
        run.update(inputs=refs, observations=observations, autonomy_schemas=schemas,
                   autonomy_standards={key: document(item) for key, item in autonomy.standards.items()})
        base = UnderstandingSession(snapshots, schemas, contract, autonomy.standards)
        if review_config is not None:
            originals = capture_originals(store, selected, before, refs)
            return public(start_business(service, run, base, originals, actor))
        known = known_definitions(service.catalog, run)
        stable = same_snapshot_expert_definitions(known, run, store) if autonomy.config.conditional_governance else ()
        roles = old_roles(service.catalog, run, store, service.restricted) if autonomy.config.proof_based_autonomy else ()
        try:
            definition = merge_known(service.model_definition(base, run, known, roles=roles), known, stable)
        except (ModelError, HTTPException, ValidationError) as error:
            work["model_status"] = error.detail if isinstance(error, HTTPException) else str(error)
            definition = Definition()
        if autonomy.config.dependency_governance:
            definition, work["declared_label_bindings"] = bind_declared_foreign_key_labels(
                base, definition, autonomy.config.portable_role_namespaces, service.restricted)
        if roles:
            definition, work["knowledge_transfer"], work["transfer_proofs"] = revalidate_transfers(
                base, definition, known, roles, autonomy.config.portable_role_namespaces, service.restricted)
        plan = service.finish(run, base, definition, known, replan=True)
        if service.grounded:
            definition = Definition.model_validate(work["definition"])
        prepare = lambda record, db: persist_optimization(service.catalog, record, definition, plan, known, None, db)
        saved = store.save(run, {"actor": actor.name, "action": "optimization_started", "result": run["state"]}, prepare=prepare)
        return public(saved)

    @app.get(prefix + "/{run_id}")
    def get(run_id: UUID, actor: Identity):
        return public(visible(run_id, actor))

    @app.get(prefix + "/{run_id}/history")
    def history(run_id: UUID, actor: Identity):
        current = visible(run_id, actor)
        while current.get("successor_id"):
            current = visible(current["successor_id"], actor)
        versions = []
        while current:
            work = current["optimization"]
            versions.append({"id": current["id"], "revision": work["number"], "state": current["state"],
                             "definition_digest": work.get("definition_digest"), "change": work.get("change"),
                             "catalog_impact": work.get("catalog_impact"), "version": current.get("version"),
                             "knowledge_reused": work.get("knowledge_reused")})
            parent = work["parent_id"]
            current = visible(parent, actor) if parent else None
        return {"versions": list(reversed(versions))}

    @app.post(prefix + "/{run_id}/interventions")
    def intervene(run_id: UUID, action: Intervention, actor: Identity):
        previous = visible(run_id, actor)
        if actor.role != "reviewer":
            raise HTTPException(403, "只有业务专家可以改变治理定义。")
        strict = previous["request"].get("governance_mode") == "strict"
        if strict and actor.name == previous["owner"]:
            raise HTTPException(403, "严格治理需要独立的业务专家身份。")
        old_work = previous["optimization"]
        if previous.get("successor_id") or previous["revision"] != action.revision or old_work.get("definition_digest") != action.definition_digest:
            raise Conflict("需要针对当前修订与定义指纹提交。")
        if not previous.get("inputs"):
            raise Conflict("请重新发起运行以取得可核验的输入。")
        run = {name: previous[name] for name in ("owner", "request", "autonomy_organization", "autonomy_scope",
                                                "inputs", "observations", "autonomy_schemas", "autonomy_standards")}
        run.update(id=str(uuid4()), created_at=now(), revision=0, state="collecting", events=[])
        work = deepcopy(old_work)
        if strict:
            work["strict_reviewers"] = sorted({*work.get("strict_reviewers", ()), actor.name})
        work.setdefault("plan_answers", {})
        for attr in ("change", "release_asset", "definition_proposal", "plan_proposal", "removed_nodes", "removed_refs", "investigation",
                     "definition_completion", "sql_validation"):
            work.pop(attr, None)
        work.pop("scoped_delivery", None)
        work.pop("dependency_report", None)
        attestation = {"actor": actor.name, "at": now(), "reason": action.reason,
                       "stage": action.stage, "run_id": run["id"]}
        work.update(parent_id=previous["id"], number=old_work["number"] + 1,
                    change={"action": action.action, "before_digest": action.definition_digest, "attestation": attestation})
        run["optimization"] = work
        base = restore_session(run, store)
        known = known_definitions(service.catalog, run)
        definition = before = Definition.model_validate(old_work["definition"])
        prior = AutonomyPlan.model_validate(previous["active_plan"]) if previous.get("active_plan") else None
        plan, instruction = prior, None
        for node, asset in old_work.get("knowledge", {}).items():
            if node not in known or asset != version_ref(known[node]):
                work["attestations"].pop(node, None)
        if previous.get("version") and old_work.get("release_asset"):
            work["prior_output"] = previous["id"]
        try:
            if action.action == "edit":
                definition, plan = service.edit(action, before, prior, work, base)
                if action.stage in work["constraints"]:
                    work["constraints"][action.stage] = action.reason
            elif action.action == "instruct":
                service.authorize_model(run, expert=True)
                work["constraints"][action.stage] = action.reason
                if action.stage in DEFINITION_STAGES:
                    draft = service.model_definition(base, run, known, before=before, stage=action.stage, instruction=action.reason)
                    section = "groups" if action.stage == "groups" else "variables"
                    definition = apply_definition_section(before, {section: document(draft)[section]}, action.stage)
                    if action.stage == "groups":
                        references = {**work.get("proposed_removals", {}), **old_work.get("knowledge", {})}
                        cleared = {key for key, item in children(definition).items() if key.startswith("group:") and item.selected}
                        removals = set(removed_definitions(before, definition)) | set(work.get("proposed_removals", {}))
                        work["proposed_removals"] = {key: references.get(key) for key in sorted(removals - cleared)}
                else:
                    instruction = action.reason
            else:
                service.confirm(action, previous, work, definition, plan)
            changed_nodes, changed_fields = definition_delta(before, definition)
            work["change"].update(nodes=changed_nodes, fields=sorted(changed_fields))
            if action.action == "edit" and action.stage in DEFINITION_STAGES:
                new = children(definition)
                work["removed_nodes"] = removed_definitions(before, definition)
                if action.stage == "groups":
                    proposed = work.pop("proposed_removals", {})
                    work["removed_refs"] = {key: value for key, value in proposed.items()
                                            if key not in new or not new[key].selected}
                    work["removed_nodes"] = sorted(set(work["removed_nodes"]) | set(work["removed_refs"]))
                for node in changed_nodes:
                    if node in new:
                        work["attestations"][node] = {**attestation, "digest": binding(new[node])}
                    else:
                        work["attestations"].pop(node, None)
                if changed_nodes or definition.uncertainties != before.uncertainties:
                    work["definition_confirmation"] = attestation
                    if any(node in new for node in changed_nodes):
                        work["expert_definition"] = attestation
            replan = (action.stage in DEFINITION_STAGES and (bool(changed_nodes) or
                      previous["state"] == "needs_definition_review" or prior is None))
            if "business_review" in work and action.action == "confirm" and prior is not None:
                replan = False
            plan = service.finish(run, base, definition, known, prior, plan=plan, replan=replan,
                                  plan_stage_name=action.stage, instruction=instruction,
                                  previous_investigation=old_work.get("investigation"))
        except ModelError as error:
            store.audit(previous["id"], {"actor": actor.name, "action": "optimization_model_failed", "stage": action.stage,
                                         "reason": str(error)})
            raise HTTPException(502, str(error)) from None
        except HTTPException as error:
            if error.status_code == 403:
                store.audit(previous["id"], {"actor": actor.name, "action": "optimization_model_transfer",
                                             "stage": action.stage, "result": "denied"})
            raise
        except (ValidationError, ValueError) as error:
            detail = "提交的内容不符合当前阶段的结构。" if isinstance(error, ValidationError) else str(error)
            raise HTTPException(422, detail) from None
        prepare = lambda record, db: persist_optimization(service.catalog, record, definition, plan, known, previous, db)
        saved = store.fork(previous, run, {"actor": actor.name, "action": action.action, "stage": action.stage,
                                           "reason": action.reason, "result": run["state"], "previous": previous["id"]}, prepare=prepare)
        return public(saved)
