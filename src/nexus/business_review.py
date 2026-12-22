"""Operational questions, original evidence and durable governance continuation."""

import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse

from .autonomy_planning import document
from .autonomy_contracts import Association
from .autonomy_relationship import relation_key
from .business_contracts import BusinessReplies, ResumeBusiness
from .business_output_evidence import repair_witnessed_copy, requested_root_issues
from .business_planning import (bind_attested_calculation_units, certify_supported_parts, definition_from_candidate,
                                interpret_existing_candidate, model_candidate, plan_issue_codes, relationship_scope_conflicts)
from .conditional_governance import association_refs, dependencies
from .contracts import Digest, Name
from .exploration import wire
from .model import ModelError
from .optimization_catalog import known_definitions, persist_optimization
from .optimization_contracts import Definition
from .optimization_definitions import blocker
from .sources import record_value
from .store import Conflict, digest, now


FILE_LIMIT = 2 * 1024**2
FILE_TYPES = {"csv", "tsv", "ndjson", "parquet"}
PAGE_SIZE = 12
NO_CACHE = {"Cache-Control": "no-store"}


def file_input(source):
    with Path(source.location).open("rb") as stream:
        return stream.read(FILE_LIMIT + 1)


def original_before(config, sources, purpose):
    candidates = {}
    wanted = {item.source for item in config.grants if item.original_file and item.purpose == purpose}
    for name, source in sources.items():
        if name not in wanted or source.connector not in FILE_TYPES:
            continue
        try:
            content = file_input(source)
        except OSError:
            continue
        if len(content) <= FILE_LIMIT:
            candidates[name] = sha256(content).hexdigest()
    return candidates


def capture_originals(store, sources, candidates, refs):
    originals = {}
    for name, expected in candidates.items():
        source = sources[name]
        try:
            content = file_input(source)
        except OSError:
            continue
        if sha256(content).hexdigest() != expected:
            continue
        directory = store.blobs / "source-originals"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / expected
        if not path.exists():
            with NamedTemporaryFile(dir=directory, delete=False) as buffer:
                buffer.write(content)
                temporary = Path(buffer.name)
            try:
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        originals[name] = {"sha256": expected, "snapshot": refs[name], "name": Path(source.location).name,
                           "format": source.connector, "bytes": len(content)}
    return originals


def business_grant(service, run, actor, source):
    purpose = run["request"]["purpose_ref"]
    if actor.purposes and purpose not in actor.purposes:
        return None
    config = service.autonomy.config.business_review
    return next((item for item in config.grants if item.actor == actor.name and item.purpose == purpose
                 and item.source == source), None)


def authorized_fields(service, run, grant):
    return {field for field in grant.fields if f"{grant.source}.{field}" not in service.restricted
            and field in run["autonomy_schemas"][grant.source]["fields"]}


def original_access(service, run, grant):
    # Raw bytes can contain projection-excluded columns, headers and comments. Require the separate file grant.
    return (grant.original_file and grant.source in run["optimization"]["business_review"]["originals"]
            and set(run["autonomy_schemas"][grant.source]["fields"]) <= authorized_fields(service, run, grant)
            and not any(ref.startswith(grant.source + ".") for ref in service.restricted))


def operational_cards(run, base, draft, service):
    work = run["optimization"]
    needed = dependencies(draft.plan)
    inputs = run["inputs"]
    cards = {}
    for question in draft.questions:
        if question.source not in inputs:
            continue
        fields = [field for field in dict.fromkeys(question.fields)
                  if field in base.snapshots[question.source].fields and f"{question.source}.{field}" not in service.restricted]
        required = {"variable:" + f"{question.source}.{field}" for field in fields
                    if f"{question.source}.{field}" in needed}
        if not fields or not required or (question.audience == "fact" and required <= work["accepted"].keys()):
            continue
        if question.audience == "choice" and any(choice in base.snapshots[question.source].fields for choice in question.choices):
            continue
        key = digest([question.source, inputs[question.source], question.audience, sorted(fields), question.question])
        source = base.snapshots[question.source]
        cards[key] = {**document(question), "id": key, "fields": fields, "snapshot": inputs[question.source],
                      "resource": source.resource, "connector": source.connector}
    covered = {f'{item["source"]}.{field}' for item in cards.values() for field in item["fields"]}
    unchecked = [ref for ref in sorted(needed - service.restricted - covered)
                 if "variable:" + ref not in work["accepted"]]
    for source in inputs:
        remaining = [ref.split(".", 1)[1] for ref in unchecked if ref.startswith(source + ".")]
        if remaining and not any(item["source"] == source and item["audience"] == "fact" for item in cards.values()):
            key = digest([source, inputs[source], remaining, "source_operation"])
            cards[key] = {"id": key, "snapshot": inputs[source], "source": source, "fields": remaining,
                          "resource": base.snapshots[source].resource, "connector": base.snapshots[source].connector,
                          "audience": "fact", "choices": [],
                          "question": "现场如何产生和核对这些记录？请结合来源说说对应的凭证、时间或数值有什么含义。",
                          "impact": "这些说明决定选取哪些记录、如何解释结果，并用于核对交付内容。"}
    # Keep the question a reply referred to even when reads/replanning produce a different question.
    work["business_review"]["card_history"].update(cards)
    return list(cards)


def authorized_replies(service, run):
    work = run["optimization"]["business_review"]
    current = {}
    for item in work["answers"]:
        current[(item["actor"], item["question"])] = item
    grants = {(grant.actor, grant.source, grant.purpose): grant
              for grant in service.autonomy.config.business_review.grants}
    purpose = run["request"]["purpose_ref"]
    eligible = []
    for item in current.values():
        grant = grants.get((item["actor"], item["source"], purpose))
        if (item["disposition"] != "answer" or not item["for_model"] or item["applicability"] == "limited"
                or item["scope"] or item["exceptions"] or item["snapshot"] != run["inputs"].get(item["source"])
                or not grant or not set(item["fields"]) <= set(grant.fields)
                or item["applicability"] == "this_source" and grant.authority != "steward"
                or any(f'{item["source"]}.{field}' in service.restricted for field in item["fields"])):
            continue
        eligible.append(item)
    conflicts = []
    for index, item in enumerate(eligible):
        for other in eligible[index + 1:]:
            if (item["source"] == other["source"] and item["audience"] == other["audience"]
                    and set(item["fields"]) & set(other["fields"]) and item["text"] != other["text"]):
                conflicts.append({"code": "overlapping_business_replies_need_reconciliation",
                                  "replies": [item["id"], other["id"]]})
    return eligible, conflicts


def persist_candidate(service, run, definition, plan, known, actor, action):
    prepare = lambda record, db: persist_optimization(service.catalog, record, definition, plan, known, None, db)
    return service.store.save(run, {"actor": actor.name, "action": action, "result": run["state"]}, prepare=prepare)


def checkpoint_planning(service, run, action, attempt):
    review = run["optimization"]["business_review"]
    review.update(state="running", started=now())
    saved = service.store.save(run, {"actor": run["owner"], "action": action,
                                    "request": attempt["request"], "attempt": attempt["number"]})
    run["revision"] = saved["revision"]


def reserve_model_attempt(service, run, log, *, size, context, signature, tool):
    rounds = run["optimization"]["business_review"]["rounds"]
    calls = [entry for item in rounds for entry in item["attempts"] if entry.get("sent", True)]
    eligible = next((entry for entry in reversed(calls) if entry.get("request") == signature
                     and entry.get("status") == "response_saved"), None)
    if eligible:
        eligible.update(resumed_from_checkpoint=True)
        return eligible
    if len(calls) >= service.autonomy.config.business_review.max_model_calls:
        raise ModelError("任务的模型调用预算已用完，已保留来源和答复。", code="workflow_model_budget_exhausted")
    attempt = {"number": len(calls) + 1, "status": "reserved", "sent": True, "input_bytes": size,
               "request": signature, "context_digest": digest(context), "wire": "pi_tool" if tool else "json"}
    log["attempts"].append(attempt)
    checkpoint_planning(service, run, "business_model_reserved", attempt)
    return attempt


def focused_resume(service, run, evidence):
    if not evidence or not run.get("active_plan") or any(item["audience"] == "choice" for item in evidence):
        return False
    review = run["optimization"]["business_review"]
    return (not review.get("candidate_unresolved") and service.autonomy.config.bind_output_keys
            and any(item.get("key_preparation") for item in run["active_plan"].get("associations", ())))


def progress_business(service, run, base, actor, *, interpret_existing=False):
    work = run["optimization"]
    review = work["business_review"]
    known = known_definitions(service.catalog, run)
    evidence, conflicts = authorized_replies(service, run)
    plan = None
    definition = Definition()
    review["state"] = "paused"
    review["issues"] = conflicts
    if run.get("pending"):
        review["previous_pending"] = run["pending"]
    work["attestations"] = {}
    work["plan_confirmations"] = {}
    work["task_business_definitions"] = []
    if conflicts:
        run["state"] = "needs_definition_review"
        run["pending"] = [{"id": "business:reply_conflict", "stage": "semantics", "hard": False,
                           "reason": "overlapping_business_replies_need_reconciliation"}]
        return service.store.save(run, {"actor": actor.name, "action": "business_reply_conflict"})
    focused = not interpret_existing and focused_resume(service, run, evidence)
    choose = interpret_existing_candidate if interpret_existing or focused else model_candidate
    candidate, measured, technical = choose(service, run, base, known, evidence)
    if focused and not candidate and all(item["code"] not in {
            "model_request_denied", "model_export_not_authorized", "workflow_model_budget_exhausted"} for item in technical):
        candidate, measured, technical = model_candidate(service, run, base, known, evidence)
    if candidate and evidence and not technical:
        technical.extend(requested_root_issues(service, base, candidate, evidence))
        if not technical:
            fixed = focused or interpret_existing
            projection_log = {} if fixed else review["rounds"][-1]
            revised, projection_issues = repair_witnessed_copy(service, base, candidate, evidence, projection_log)
            if revised is not candidate:
                if fixed:
                    technical.append({"code": "requested_copy_needs_safe_projection", "node": "mappings"})
                else:
                    technical, measured = plan_issue_codes(service, base, revised)
                    candidate = revised
            technical.extend(projection_issues)
    review["state"] = "paused"
    review["issues"] = list(technical)
    if candidate:
        definition, roles, meaning_issues = definition_from_candidate(service, run, base, candidate, known, evidence)
        meaning_issues.extend(relationship_scope_conflicts(candidate.plan, base.request, roles))
        if not (evidence or technical or candidate.unresolved) and meaning_issues and all(
                item["code"] == "conflicting_model_interpretations" for item in meaning_issues):
            # No conflicting interpretation becomes a definition. Keep the structurally valid plan and
            # continue with the fields that still need source evidence or an existing qualified definition.
            review["rounds"][-1]["discarded_field_interpretations"] = meaning_issues
            meaning_issues = []
        review["issues"] += meaning_issues
        review["issues"] += [{"code": issue} for issue in candidate.unresolved]
        can_investigate = (not technical and not meaning_issues and candidate.unresolved
                           and set(candidate.unresolved) <= {"business_conflict", "unsupported_operation"})
        if not review["issues"] or can_investigate:
            if can_investigate:
                question = ("需要核实计算或适用条件，技术方案已保留供核对。" if "unsupported_operation" in candidate.unresolved
                            else "现有依据有多种业务解释，请补充现场做法或本次口径。")
                definition = definition.model_copy(update={"uncertainties": (question,)})
            if not (focused or interpret_existing):
                candidate, unit_repairs = bind_attested_calculation_units(candidate, definition, roles)
                if unit_repairs:
                    review["rounds"][-1]["unit_repairs"] = unit_repairs
            certify_supported_parts(service, run, base, definition, candidate, roles, known)
            previous = run.get("active_plan")
            plan = service.finish(run, base, definition, known, plan=candidate.plan)
            review["candidate_grain"] = candidate.grain
            review["candidate_unresolved"] = list(candidate.unresolved)
            if previous and plan:
                from .optimization_api import impact
                touched = {f'{item["source"]}.{field}' for item in evidence for field in item["fields"]}
                from .autonomy_contracts import AutonomyPlan
                review["impact"] = impact(AutonomyPlan.model_validate(previous), plan, touched)
            definition = Definition.model_validate(work["definition"])
            review["open"] = operational_cards(run, base, candidate, service)
            review["state"] = ("resolved" if run["state"] == "awaiting_release" else
                               "awaiting_answer" if review["open"] else "paused")
            return persist_candidate(service, run, definition, plan, known, actor, "business_progress_validated")
    if measured:
        from .autonomy_planning import shareable
        run["assessment"] = shareable(measured)
    business_conflict = bool(candidate and "business_conflict" in candidate.unresolved)
    run["state"] = "needs_definition_review" if business_conflict and not technical else "needs_mapping_review"
    if business_conflict:
        work.setdefault("accepted", {})
        cards = operational_cards(run, base, candidate, service)
        if cards:
            review.update(open=cards, state="awaiting_answer")
    run["pending"] = []
    for entry in review["issues"]:
        blocker(run["pending"], "business:" + digest(entry)[:24], "dataset", entry["code"], hard=True)
    # A technical failure leaves the previous candidate and already submitted answers available for retry.
    work["definition_digest"] = digest([run["inputs"], review["answers"], review["rounds"]])
    return service.store.save(run, {"actor": actor.name, "action": "business_progress_paused", "result": run["state"]})


def start_business(service, run, base, originals, actor):
    review = {"originals": originals, "answers": [], "open": [], "rounds": [], "card_history": {},
              "issues": [], "state": "running", "started": now()}
    run["optimization"]["business_review"] = review
    run["state"] = "needs_mapping_review"
    if run["request"].get("business_facts_first"):
        run["state"] = "needs_definition_review"
        cards = {}
        for grant in service.autonomy.config.business_review.grants:
            if grant.purpose != run["request"]["purpose_ref"] or grant.source not in base.snapshots:
                continue
            source = base.snapshots[grant.source]
            snapshot = run["inputs"][grant.source]
            fields = sorted(authorized_fields(service, run, grant))
            for index in range(0, len(fields), 12):
                group = fields[index:index + 12]
                key = digest(["initial_source_fact", grant.source, snapshot, group])
                cards[key] = {"id": key, "snapshot": snapshot, "source": grant.source, "fields": group,
                              "resource": source.resource, "connector": source.connector, "audience": "fact",
                              "choices": [], "question": "请说明这批记录怎样产生、凭证在哪个范围有效，以及必要的计量或取值口径。",
                              "impact": "生成计划时，系统将据此核对字段、关联和计算。"}
        review.update(state="awaiting_answer", collecting_facts=True, open=list(cards), card_history=cards)
        if not cards:
            review["issues"] = [{"code": "no_authorized_fact_source"}]
        return service.store.save(run, {"actor": actor.name, "action": "business_fact_intake_opened",
                                        "inputs": digest(run["inputs"])})
    frozen = service.store.save(run, {"actor": actor.name, "action": "business_inputs_frozen", "inputs": digest(run["inputs"])})
    return progress_business(service, frozen, base, actor)


def original_path(service, metadata):
    path = service.store.blobs / "source-originals" / metadata["sha256"]
    expected = metadata["sha256"]
    if not path.is_file() or path.stat().st_size > FILE_LIMIT or sha256(path.read_bytes()).hexdigest() != expected:
        raise HTTPException(409, "任务冻结的原文件已不可验证。")
    return path


def original_page(service, metadata, offset, snapshot, anchor):
    format = metadata["format"]
    if format not in {"csv", "tsv", "ndjson"}:
        raise HTTPException(422, "该格式可打开原始文件，内嵌预览使用冻结后的记录。")
    try:
        with original_path(service, metadata).open(encoding="utf-8-sig", newline="") as stream:
            if format == "ndjson":
                records = [{"line": line, "cells": [text.rstrip("\r\n")]}
                           for line, text in enumerate(stream, 1) if text.strip()]
                headers = ["原始 JSON 记录"]
            else:
                reader = csv.reader(stream, delimiter="\t" if format == "tsv" else ",")
                headers = next(reader, [])
                records = []
                while True:
                    start_line = reader.line_num + 1
                    try:
                        cells = next(reader)
                    except StopIteration:
                        break
                    records.append({"line": start_line, "cells": cells})
    except UnicodeError:
        raise HTTPException(422, "该原文件不是 UTF-8 文本，请使用原文件打开入口。") from None
    if len(records) == len(snapshot.records):
        for index, (row, frozen) in enumerate(zip(records, snapshot.records, strict=True)):
            aligned = (dict(zip(headers, row["cells"])) == frozen["data"] if format != "ndjson" else False)
            if aligned:
                row["record"] = frozen["ref"]
            if anchor and anchor == row.get("record"):
                offset = max(0, min(index - 2, len(records) - PAGE_SIZE))
    return {"kind": "original", "headers": headers, "rows": records[offset:offset + PAGE_SIZE],
            "total": len(records), "original": metadata, "offset": offset, "page_size": PAGE_SIZE, "selected": anchor}


def view_snapshot(service, run, card, grant, offset, record):
    snapshot = service.store.snapshot(card["snapshot"])
    columns = [field for field in snapshot.fields if field in authorized_fields(service, run, grant)]
    if record is not None:
        pos = next((i for i, item in enumerate(snapshot.records) if item["ref"] == record), None)
        if pos is None:
            raise HTTPException(404, "这条记录不在当前任务快照中。")
        offset = max(0, min(pos - 2, len(snapshot.records) - PAGE_SIZE))
    rows = [{"record": item["ref"], "cells": [record_value(item, snapshot.fields[field]) for field in columns]}
            for item in snapshot.records[offset:offset + PAGE_SIZE]]
    path_by_column = {column: snapshot.fields[column].path for column in columns}
    return {"kind": "task_snapshot", "connector": snapshot.connector, "resource": snapshot.resource,
            "snapshot": card["snapshot"], "focus": card["fields"], "columns": columns, "physical_paths": path_by_column,
            "rows": rows, "total": len(snapshot.records), "offset": offset, "page_size": PAGE_SIZE, "selected": record}


def install_business(app, service, identity):
    from .optimization_api import public, restore_session

    Identity = Annotated[object, Depends(identity)]
    prefix = "/v1/optimization/workflows/{run_id}/business"
    config = service.autonomy.config.business_review

    @app.get("/business", include_in_schema=False)
    def business_page():
        return FileResponse(Path(__file__).with_name("web") / "business.html", headers=NO_CACHE)

    def load(run_id):
        run = service.store.get(str(run_id))
        if (not run or run.get("autonomy_organization") != service.catalog.organization
                or "business_review" not in run.get("optimization", {})):
            raise HTTPException(404, "该确认任务不存在。")
        return run

    def owner(run, actor):
        return actor.role == "requester" and run["owner"] == actor.name and run["request"]["purpose_ref"] in actor.purposes

    def card_access(run, review, question, actor):
        card = review["card_history"].get(question)
        grant = business_grant(service, run, actor, card["source"]) if card else None
        if (not grant or not set(card["fields"]) <= authorized_fields(service, run, grant)
                or (card["audience"] == "choice" and not owner(run, actor))):
            raise HTTPException(404, "该业务问题不存在或超出你的数据查看范围。")
        return card, grant

    def running(review):
        return (review["state"] == "running" and
                datetime.fromisoformat(review["started"]) + timedelta(minutes=3) > datetime.now(timezone.utc))

    def findings(run, actor, card):
        measured = run.get("assessment", {}).get("associations", {})
        result = []
        for raw in (run.get("active_plan") or {}).get("associations", ()):
            link = Association.model_validate(raw)
            if card["source"] not in (link.left.source, link.right.source):
                continue
            refs = association_refs(link)
            allowed = {}
            for source in {item.split(".", 1)[0] for item in refs}:
                grant = business_grant(service, run, actor, source)
                allowed[source] = authorized_fields(service, run, grant) if grant else set()
            if any(field not in allowed[source] for source, field in (ref.split(".", 1) for ref in refs)):
                continue
            check = measured.get(relation_key(link), {})
            if "left_records" not in check:
                continue
            result.append({"primary": link.use_for_delivery, "method": link.method, "matched": check.get("matches", 0),
                           "records": check["left_records"], "competing": len(check.get("alternatives", ()))})
        return result[:4]

    def view(run, actor):
        review = run["optimization"]["business_review"]
        cards = []
        for key in dict.fromkeys([*review["open"], *(item["question"] for item in review["answers"]
                                                   if item["actor"] == actor.name)]):
            try:
                card, grant = card_access(run, review, key, actor)
            except HTTPException:
                continue
            originals = review["originals"]
            card = {**card, "open": key in review["open"], "authority": grant.authority, "original":
                    originals[grant.source] if original_access(service, run, grant) else None}
            card["findings"] = findings(run, actor, card)
            cards.append(card)
        if not cards and not owner(run, actor):
            return None
        answers = [item for item in review["answers"] if item["actor"] == actor.name]
        in_progress = running(review)
        continuation = "paused" if review["state"] == "running" and not in_progress else review["state"]
        collecting = review.get("collecting_facts", False)
        can_start = not collecting or bool(authorized_replies(service, run)[0])
        return {"id": run["id"], "requirement": run["request"]["requirement"], "state": run["state"],
                "continuation": continuation, "revision": run["revision"], "cards": cards, "answers": answers,
                "collecting_facts": collecting,
                "can_resume": can_start and owner(run, actor) and not in_progress and run["state"] in
                {"needs_definition_review", "needs_mapping_review"},
                "can_interpret_existing": bool(owner(run, actor) and run.get("active_plan") and authorized_replies(service, run)[0]),
                "issues": [{k: v for k, v in item.items() if k == "code"} for item in review["issues"]] if owner(run, actor) else [],
                "impact": review.get("impact") if owner(run, actor) else None}

    @app.get("/v1/business/assignments")
    def assignments(purpose_ref: Name, actor: Identity):
        if actor.purposes and purpose_ref not in actor.purposes:
            raise HTTPException(403, "当前访问用途尚未授权。")
        if not any(item.actor == actor.name and item.purpose == purpose_ref for item in config.grants):
            return []
        return [{"id": run["id"], "requirement": run["request"]["requirement"], "open": len(current["cards"])}
                for run in service.store.recent(None, 100)
                if run.get("autonomy_organization") == service.catalog.organization
                and run["request"].get("purpose_ref") == purpose_ref and "business_review" in run.get("optimization", {})
                and (current := view(run, actor)) and current["cards"]]

    @app.get(prefix)
    def get(run_id: UUID, actor: Identity, response: Response):
        response.headers.update(NO_CACHE)
        current = view(load(run_id), actor)
        if current is None:
            raise HTTPException(404, "该确认任务不存在。")
        return current

    @app.get(prefix + "/questions/{question}/source")
    def backend_source(run_id: UUID, question: Digest, actor: Identity, response: Response,
                       offset: Annotated[int, Query(ge=0)] = 0, record: str | None = None,
                       original: bool = False):
        run = load(run_id)
        response.headers.update(NO_CACHE)
        review = run["optimization"]["business_review"]
        card, grant = card_access(run, review, question, actor)
        if original:
            if not original_access(service, run, grant):
                raise HTTPException(403, "当前账号没有这个原文件的查看权。")
            snapshot = service.store.snapshot(card["snapshot"])
            page = original_page(service, review["originals"][grant.source], offset, snapshot, record)
            page["focus"] = [snapshot.fields[field].path[0] for field in card["fields"]]
        else:
            page = view_snapshot(service, run, card, grant, offset, record)
        service.store.audit(run["id"], {"actor": actor.name, "action": "business_source_viewed", "question": question,
                                       "snapshot": card["snapshot"], "kind": page["kind"], "ref": record})
        return wire(page)

    @app.get(prefix + "/questions/{question}/original")
    def download(run_id: UUID, question: Digest, actor: Identity):
        run = load(run_id)
        review = run["optimization"]["business_review"]
        _, grant = card_access(run, review, question, actor)
        if not original_access(service, run, grant):
            raise HTTPException(403, "当前账号没有这个原文件的打开权。")
        metadata = review["originals"][grant.source]
        service.store.audit(run["id"], {"actor": actor.name, "action": "business_original_opened",
                                       "question": question, "snapshot": metadata["snapshot"], "hash": metadata["sha256"]})
        return FileResponse(original_path(service, metadata), filename=metadata["name"],
                            media_type="application/octet-stream", headers=NO_CACHE)

    def continue_run(run, actor, *, interpret_existing=False):
        review = run["optimization"]["business_review"]
        review.update(state="running", started=now())
        claimed = service.store.save(run, {"actor": actor.name, "action": "business_continuation_claimed"})
        return progress_business(service, claimed, restore_session(claimed, service.store), actor,
                                 interpret_existing=interpret_existing)

    def editable(run, revision):
        review = run["optimization"]["business_review"]
        if (revision != run["revision"] or run.get("successor_id") or run["state"] not in
                {"needs_definition_review", "needs_mapping_review"} or running(review)):
            raise Conflict("任务已变化、正在继续执行或已完成，请刷新后再操作。")
        return review

    @app.post(prefix + "/answers")
    def submit(run_id: UUID, body: BusinessReplies, actor: Identity):
        run = load(run_id)
        review = editable(run, body.revision)
        entries = []
        for reply in body.answers:
            card, grant = card_access(run, review, reply.question, actor)
            if card["snapshot"] != reply.snapshot or reply.question not in review["open"]:
                raise Conflict("当前问题及来源版本已变化，请按新问题回答。")
            if grant.authority != "steward" and reply.applicability == "this_source" or (
                    card["audience"] == "choice" and reply.applicability == "this_source"):
                raise HTTPException(403, "当前授权只允许提供本次任务的事实或口径。")
            if reply.record is not None:
                snapshot = service.store.snapshot(card["snapshot"])
                if not any(item["ref"] == reply.record for item in snapshot.records):
                    raise HTTPException(422, "答复引用的记录不在这个来源版本中。")
            if reply.choice is not None and reply.choice >= len(card["choices"]):
                raise HTTPException(422, "请选择当前问题中的一个选项。")
            if not set(reply.related_fields) <= authorized_fields(service, run, grant):
                raise HTTPException(403, "其中有字段不在当前来源查看范围内。")
            option = card["choices"][reply.choice] if reply.choice is not None else None
            text = "\n".join(part for part in (option, reply.text) if part)
            entry = {**document(reply), "actor": actor.name, "authority": grant.authority,
                     "audience": card["audience"], "source": card["source"],
                     "fields": list(dict.fromkeys([*card["fields"], *reply.related_fields])), "text": text,
                     "original_text": reply.text, "selected_option": option, "submitted_at": now()}
            snapshot = service.store.snapshot(card["snapshot"])
            entry["positions"] = {field: list(snapshot.fields[field].path) for field in entry["fields"]}
            if original_access(service, run, grant):
                entry["original_sha256"] = review["originals"][grant.source]["sha256"]
            entry["id"] = digest(entry)
            entries.append(entry)
        review["answers"].extend(entries)
        auto_resume = any(item["disposition"] == "answer" and item["for_model"]
                          and item["applicability"] != "limited" and not item["scope"] and not item["exceptions"]
                          for item in entries)
        if review.get("collecting_facts"):
            auto_resume = False
            if authorized_replies(service, run)[0]:
                review["state"] = "paused"
        if auto_resume:
            review.update(state="running", started=now())
        run = service.store.save(run, {"actor": actor.name, "action": "business_replies_saved",
                                       "reply_ids": [entry["id"] for entry in entries], "continuation_claimed": auto_resume})
        if auto_resume:
            run = progress_business(service, run, restore_session(run, service.store), actor)
        return view(run, actor)

    @app.post(prefix + "/resume")
    def resume(run_id: UUID, body: ResumeBusiness, actor: Identity):
        run = load(run_id)
        if not owner(run, actor):
            raise HTTPException(404, "任务不存在或只有需求负责人可以主动重试。")
        review = editable(run, body.revision)
        if review.get("collecting_facts"):
            if body.interpret_existing:
                raise Conflict("请先根据来源说明生成可核对的方案。")
            if not authorized_replies(service, run)[0]:
                raise Conflict("请先保留至少一条授权用于本次任务的来源说明。")
            review["collecting_facts"] = False
        return public(continue_run(run, actor, interpret_existing=body.interpret_existing))
