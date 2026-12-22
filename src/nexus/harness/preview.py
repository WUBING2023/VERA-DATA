"""Opt-in preview. Never writes a dataset, edits a workflow or returns source values."""
from fastapi import HTTPException

from ..contracts import Snapshot
from ..governance_dag import DagScope
from ..model import ChatModel
from ..sources import at_path
from ..store import digest
from .request import for_goal, select_goal
from .runtime import LocalModelPolicy, Result
from .tables import run_table


def _project(snapshot, columns):
    if not set(columns) <= snapshot.fields.keys():
        raise HTTPException(409, "冻结来源缺少已登记的字段。")
    fields = {k: snapshot.fields[k].model_copy(update={"path": (k,)}) for k in columns}
    records = [{"data": {k: at_path(row["data"], snapshot.fields[k].path) for k in columns}}
               for row in snapshot.records]
    return Snapshot(source=snapshot.source, connector=snapshot.connector, resource="frozen",
                    fields=fields, records=records)


def _snapshots(service, workflow, columns):
    snapshots = {}
    for name, fields in columns.items():
        snapshot = service.store.snapshot(workflow["inputs"][name])
        if snapshot.source != name:
            raise HTTPException(409, "冻结快照与配置的来源不一致。")
        snapshots[name] = _project(snapshot, fields)
    return snapshots


def _local_model(service):
    if not isinstance(service.model, ChatModel) or service.model.host not in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(409, "预览需要已登记的本地模型。")
    return service.model


def _response(service, workflow, actor, name, plan, result, *, agent=False):
    visible_fields = ("tool", "version", "preset", "policy", "decision", "remaining", "alternatives", "usable", "counts")
    if agent:
        visible_fields += ("turn", "stage", "dependencies", "repair", "helper", "automatic", "revised", "deliverable",
                           "method", "origin", "handles", "result_handle", "following")
    steps = [{k: row[k] for k in visible_fields if k in row} for row in result.trace]
    response = {"preview": name, "description": plan.description if plan else None,
                "status": result.status,
                "reason": result.reason, "steps": steps}
    if agent:
        response["planning"] = result.planning
    action = "agent_preview" if agent else "harness_preview"
    service.store.audit(workflow["id"], {"actor": actor.name, "action": action,
                                         "result": result.status, "reason": result.reason,
                                         "preview": name, "trace_digest": digest(result.trace)})
    return response


def _protected(service, workflow):
    work = workflow["optimization"]
    if (workflow["state"] not in {"observed", "awaiting_release", "released"}
            or workflow.get("successor_id") or workflow.get("pending") or not workflow.get("active_plan")
            or not work.get("definition") or not workflow.get("inputs")):
        raise HTTPException(409, "请使用已有明确计划且无需补充确认的当前版本。")
    if digest(workflow["active_plan"]) != workflow.get("plan_digest"):
        raise HTTPException(409, "计划指纹不一致。")
    protected = set(service.restricted)
    for item in work["definition"].get("variables", []):
        if item.get("sensitivity") == "restricted" or item.get("usage") == "exclude":
            ref = item["field"]
            protected.add(f"{ref['source']}.{ref['field']}")
    return protected


def preview(service, workflow, actor, name=None, *, requirement=None):
    config = service.autonomy.config
    purpose = workflow["request"]["purpose_ref"]
    eligible = {key: p for key, p in config.harness_previews.items()
                if purpose == p.purpose and (p.allow_request if requirement is not None else key == name)}
    if (not eligible or actor.role != "requester" or actor.name != workflow["owner"]
            or purpose not in actor.purposes):
        raise HTTPException(404, "没有可用的预览。")
    protected = _protected(service, workflow)
    work = workflow["optimization"]

    def permitted(plan):
        return all(source in workflow["inputs"] and all(f"{source}.{col}" not in protected for col in fields)
                   for source, fields in plan.columns.items())

    menu = {key: p.description for key, p in eligible.items() if permitted(p)}
    if not menu:
        raise HTTPException(403, "当前来源或字段不允许预览。")
    if requirement is not None:
        choice = select_goal(requirement, menu, LocalModelPolicy(_local_model(service)))
        if isinstance(choice, Result):
            return _response(service, workflow, actor, None, None, choice)
        name = choice
    plan = eligible[name]
    policy = for_goal(LocalModelPolicy(_local_model(service)), plan.description) if plan.local_model else None
    scope = DagScope(organization=config.organization, principal=actor.name, purpose=purpose,
                     policy_fingerprint=digest([workflow["id"], work.get("definition_digest"),
                                                plan.model_dump(mode="json"), sorted(protected)]))
    snapshots = _snapshots(service, workflow, plan.columns)
    task = plan.task
    writable = {k for k in (task.date_column, task.lookup.target if task.lookup else None) if k}
    try:
        result = run_table(task, snapshots[plan.base], snapshots.get(plan.reference), scope=scope,
                           allowed=frozenset({"read_frozen", "transform"}), writable=frozenset(writable),
                           policy=policy, max_steps=plan.max_steps)
    except ValueError:
        raise HTTPException(422, "登记任务与当前快照的字段或类型不兼容。") from None
    return _response(service, workflow, actor, name, plan, result)


def agent_preview(service, workflow, actor, requirement):
    """Operate on a purpose-specific projection. No recipe selection or release side effects."""
    from .agent import LocalPlanner, plan_request

    config = service.autonomy.config
    purpose = workflow["request"]["purpose_ref"]
    workspace = config.agent_workspaces.get(purpose)
    if (not workspace or actor.role != "requester" or workflow["owner"] != actor.name
            or purpose not in actor.purposes):
        raise HTTPException(404, "当前用途没有可用的 Agent 工作区。")
    protected = _protected(service, workflow)
    if any(source not in workflow["inputs"] or any(f"{source}.{col}" in protected for col in columns)
           for source, columns in workspace.columns.items()):
        raise HTTPException(403, "工作区包含未授权来源或字段。")
    planner = LocalPlanner(_local_model(service))
    scope = DagScope(organization=config.organization, principal=actor.name, purpose=purpose,
                     policy_fingerprint=digest([workflow["id"], workflow["plan_digest"],
                                                workspace.model_dump(mode="json"), sorted(protected)]))
    snapshots = _snapshots(service, workflow, workspace.columns)
    try:
        result = plan_request(requirement, snapshots, planner=planner, scope=scope,
                              writable=workspace.writable, max_steps=workspace.max_steps, shared_projection=True)
    except ValueError:
        raise HTTPException(422, "工作区与冻结快照不兼容。") from None
    return _response(service, workflow, actor, "agent", None, result, agent=True)
