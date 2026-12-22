"""Recheck a watched delivery when its registered sources report a change."""

import json
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException
from pydantic import Field

from .contracts import Contract, Digest, Name
from .dataset_builder import Candidate, DatasetProposal, compatible_rebase, get_bound_bases, public_builder, secondary_versions
from .foundation_rebinding import approved_rebinding
from .foundation_review import recheck_foundation
from .sources import SourceError
from .store import Conflict, digest, now


class Watch(Contract):
    revision: int = Field(ge=1)
    content_digest: Digest


class SourceChange(Contract):
    source_ref: Name
    event_ref: Name | Digest


def rebuild_on_change(service, prior, actor, event, *, checked=None):
    work = prior["builder"]
    store = service.store
    base, = get_bound_bases(prior, store, service.protected)
    if event.source_ref not in base["inputs"]:
        raise HTTPException(404, "此来源不在当前版本的依赖范围内。")
    attempt = digest([prior["id"], event.source_ref, event.event_ref])

    def remember(status, **proof):
        result = {"status": status, "event": attempt, "model_calls": 0, **proof}
        last = work.get("source_update")
        if last != result:
            work["source_update"] = result
            store.save(prior, {"actor": actor.name, "action": "dataset_source_event", **result})
        return result

    if prior.get("successor_id"):
        successor = store.get(prior["successor_id"])
        return {"status": successor["state"], "successor": successor["id"], "model_calls": 0}
    if checked is None:
        try:
            checked = recheck_foundation(service, base)
        except SourceError:
            return remember("source_unavailable")
    selection = prior["approved_plan"]["selection"]
    same_batch = [item for item in service.available(prior).values() if item["inputs"] == checked["snapshots"]]
    rebound = ([item for item in same_batch if approved_rebinding(base, item, checked.get("schema_digest"))]
               if checked["status"] == "schema_changed" else [])
    if checked["status"] != "technically_verified" and not rebound:
        return remember(checked["status"], snapshots=checked["snapshots"],
                        affected_sources=checked.get("affected_sources", []),
                        relationship_review=[item["id"] for item in checked["relationships"] if item["requires_review"]])
    candidates = rebound or [item for item in same_batch if compatible_rebase(base, item, selection)]
    if not candidates:
        if same_batch:
            return remember("incompatible_authorized_foundation", snapshots=checked["snapshots"],
                            candidate_versions=[item["id"] for item in same_batch])
        return remember("awaiting_authorized_foundation", snapshots=checked["snapshots"])

    authorized = max(candidates, key=lambda item: (item["created_at"], item["id"]))
    proposal = DatasetProposal(candidates=(Candidate(**{**selection, "base_version": authorized["id"]},
                                                    reason="沿用原需求，在核验且已授权的新批次执行。"),))
    run = {"id": str(uuid4()), "owner": prior["owner"], "revision": 1, "created_at": now(), "events": [],
           "state": "needs_dataset_review", "autonomy_organization": prior["autonomy_organization"],
           "request": {**prior["request"], "revises": prior["id"], "semantic_scope": authorized["id"],
                       "refresh_base": authorized["id"]}}
    builder = run["builder"] = {"dataset": prior["version"]["dataset"], "prior": selection, "watch": True,
                                "considered": [authorized["id"]], "question": None,
                                "retained_corrections": prior["approved_plan"].get("corrections", []),
                                "model_receipt": {"mode": "verified_source_change", "model_calls": 0},
                                "source_event": attempt}
    mode = run["request"]["mode"]
    if run["request"]["purpose_ref"] in service.config.strict_purposes:
        mode = run["request"]["mode"] = "strict"
    valid, builder["options"] = service.assess(run, proposal, {authorized["id"]: authorized})
    if not valid:
        return remember("rule_review_needed", snapshots=checked["snapshots"],
                        reason=builder["options"][0].get("issue"))
    if mode == "strict" or mode == "expert" and len(authorized["inputs"]) > 1:
        builder.update(decision="strict_checkpoint" if mode == "strict" else "expert_checkpoint",
                       question="请复核新批次沿用的业务关系和结果差异。")
        builder["impact"] = {"added_fields": [], "removed_fields": []}
    else:
        service.materialize(run, valid[0])
    builder["decision_digest"] = digest([prior["id"], checked["snapshots"], builder["options"], builder["question"]])
    status = {"status": run["state"], "successor": run["id"], "event": attempt, "model_calls": 0}
    work["source_update"] = status
    prepare = service.register_release if run["state"] == "awaiting_release" else lambda record, db: None
    store.fork(prior, run, {"actor": actor.name, "action": "dataset_rebuilt_after_source_change", **status}, prepare=prepare)
    return status


def wake_watched_datasets(service, base, checked, actor):
    if checked["status"] in {"unchanged", "inspection_limit"}:
        return []
    with service.store.connect() as db:
        runs = db.execute("""SELECT document FROM runs
            WHERE json_extract(document, '$.autonomy_organization') = ?
              AND json_extract(document, '$.request.purpose_ref') = ?
              AND json_extract(document, '$.state') = 'released'
              AND json_extract(document, '$.builder.watch') = 1
              AND json_extract(document, '$.approved_plan.selection.base_version') = ?
              AND json_extract(document, '$.successor_id') IS NULL""",
            (base["autonomy_organization"], base["request"]["purpose_ref"], base["id"])).fetchall()
    source = next((name for name, snapshot in base["inputs"].items() if checked["snapshots"].get(name) != snapshot), None)
    if not source:
        return []
    event = SourceChange(source_ref=source, event_ref=digest(checked["snapshots"]))
    status = []
    for (payload,) in runs:
        run = json.loads(payload)
        try:
            result = rebuild_on_change(service, run, actor, event, checked=checked)
        except Conflict:
            result = {"status": "state_changed_during_check"}
        status.append({"dataset_version": run["id"], **result})
    return status


def install_continuity(app, service, identity, visible):
    Identity = Annotated[object, Depends(identity)]
    prefix = "/v1/dataset-builder/{run_id}/continuity"

    @app.post(prefix)
    def watch(run_id: UUID, body: Watch, actor: Identity):
        run = visible(run_id, actor)
        if (actor.role != "requester" or run["state"] != "released"
                or run["release"]["recipient"] != actor.name or run["request"]["purpose_ref"] not in actor.purposes):
            raise HTTPException(403, "只有当前获授权的需求方可设置批次跟踪。")
        if run["revision"] != body.revision or run["version"]["content_digest"] != body.content_digest:
            raise Conflict("请重新打开当前版本后设置跟踪。")
        binding = run["approved_plan"]["selection"]
        if secondary_versions(binding):
            raise HTTPException(422, "当前跟踪需要数据集绑定一个已授权基座。")
        with service.store.connect() as db:
            get_bound_bases(run, service.store, service.protected, connection=db, active=True)
        run["builder"]["watch"] = True
        return public_builder(service.store.save(run, {"actor": actor.name, "action": "dataset_watch_enabled"}))

    @app.post(prefix + "/source-change")
    def source_change(run_id: UUID, body: SourceChange, actor: Identity):
        run = visible(run_id, actor)
        if actor.role != "reviewer" or (actor.purposes and run["request"]["purpose_ref"] not in actor.purposes):
            raise HTTPException(403, "来源事件须使用该用途的复核服务身份。")
        if run["state"] != "released" or not run["builder"].get("watch"):
            raise Conflict("当前授权版本尚未启用来源跟踪。")
        return rebuild_on_change(service, run, actor, body)
