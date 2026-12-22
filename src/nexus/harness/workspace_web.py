"""Opt-in, owner-bound views of the same registered local planner as the CLI.

The host selects files, services and preview scope at startup. A requester can
submit a question, never a path, query, replacement plan or delivery action.
A separately authorized reviewer can decide on existing rule fingerprints.
Zero candidate rows are returned unless explicitly granted.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
import sqlite3
from threading import Lock

from fastapi import HTTPException
from pydantic import Field

from ..contracts import Contract, Name
from ..model import ChatModel
from ..sources import SourceError
from ..store import digest
from .databases import path_below
from .category_roles import GroupingAnswer
from .local import LocalWorkspace
from .workspace_cli import instruction, rule_status
from .rulebook import review


class Registration(Contract):
    id: Name
    title: str = Field(min_length=1,max_length=80)
    config: str = Field(min_length=1,max_length=260)
    owner: Name
    organization: Name
    purpose: Name
    preview_rows: int = Field(default=0,ge=0,le=20,strict=True)
    # Separate opt-in for a few source cells while making a business choice.
    # A result preview by itself never grants this permission.
    clarification_fields: dict[Name,tuple[Name,...]] = Field(default_factory=dict,max_length=32)
    rule_reviewer: Name | None = None
    review_examples: int = Field(default=0,ge=0,le=3,strict=True)


class CalendarAnswer(Contract):
    field: Name
    revision: str = Field(pattern="^[0-9a-f]{64}$")


class Question(Contract):
    requirement: str = Field(min_length=3,max_length=2000)
    revision: str = Field(pattern="^[0-9a-f]{64}$")
    snapshot: str | None = Field(default=None,pattern="^[0-9a-f]{64}$")
    calendar: CalendarAnswer | None = None
    grouping: GroupingAnswer | None = None


class RuleChoice(Contract):
    revision: str = Field(pattern="^[0-9a-f]{64}$")
    decision: Literal["approve","revoke"]
    proposals: tuple[Annotated[str,Field(pattern="^[0-9a-f]{64}$")],...] = Field(min_length=1,max_length=96)


@dataclass(frozen=True)
class Mounted:
    spec: Registration
    file: Path
    workspace: LocalWorkspace
    revision: str

    def allowed(self, actor):
        return (actor.name==self.spec.owner and actor.role=="requester" and self.spec.purpose in actor.purposes)

    def can_review(self, actor):
        return (self.spec.rule_reviewer is not None and actor.name==self.spec.rule_reviewer
                and actor.role=="reviewer" and self.spec.purpose in actor.purposes)

    def info(self):
        cfg=self.workspace
        return {"id":self.spec.id,"title":self.spec.title,"purpose":self.spec.purpose,
                "revision":self.revision,"max_rows":self.spec.preview_rows,
                "sources":[{"name":t,"title":item.label or t,"fields":len(item.columns),
                            "editable":len(cfg.writable.get(t,()))}
                           for t,item in cfg.sources.items()],
                "standards":len(cfg.rulebook.standards) if cfg.rulebook else 0}


def _revision(spec,file):
    grant=spec.model_dump(mode="json")
    if not spec.clarification_fields:
        grant.pop("clarification_fields",None)
    return digest([grant,file.read_text("utf-8-sig")])


def mount(root,spec):
    file=path_below(root,spec.config)
    if file.suffix.lower()!=".json" or file.stat().st_size>262144:
        raise ValueError("Use a small registered workspace configuration.")
    revision=_revision(spec,file)
    workspace=LocalWorkspace.model_validate_json(file.read_text("utf-8-sig"))
    for name,fields in spec.clarification_fields.items():
        if (not spec.preview_rows or name not in workspace.sources
                or not 2<=len(fields)<=16 or len(set(fields))!=len(fields)
                or not set(fields)<=set(workspace.sources[name].columns)
                or workspace.sources[name].event_count):
            raise ValueError("问题样例需要单独登记来源、获准查看的列和预览范围。")
    if ((workspace.organization,workspace.purpose)!=(spec.organization,spec.purpose)
            or (spec.preview_rows or spec.review_examples) and not workspace.allow_row_tables
            or spec.review_examples and not spec.rule_reviewer
            or spec.rule_reviewer and (spec.rule_reviewer==spec.owner or not workspace.rulebook
                                      or "web:"+spec.rule_reviewer not in workspace.rulebook.reviewers)
            or _revision(spec,file)!=revision):
        raise ValueError("工作区的组织、用途或预览范围与登记不一致。")
    return Mounted(spec,file,workspace,revision)


def _cell(value):
    if value is None:
        return "—"
    # String conversion preserves large identifiers across JSON / JavaScript.
    text=str(value)
    return text if len(text)<=250 else text[:249]+"…"


def _preview(mounted, op, data, limit):
    if op=="clean":
        def show(rule):
            source=mounted.workspace.sources[rule["source"]]
            state={"pending":"等审核","preview":"仅建议","approved":"已批准","unavailable":"保留原值"}[rule["state"]]
            return [source.label or rule["source"],source.labels.get(rule["field"],rule["field"]),
                    instruction(mounted.workspace,rule),str(rule["changed"]),state]
        # Only the policy description and counts, never cells in a rule preview.
        return ["表","字段","清理方式","变化项","状态"],[show(r) for r in data["rules"]]
    if op=="seek":
        return ["候选表","字段","重叠键","重复键"],[
            [r["source"],r["column"],r["common"],r["multiple"]] for r in data["candidates"][:10]]
    if op=="curate":
        if data.get("signal_tie"):
            return ["来源","完整问答","不同问题","质量信号（估算）","同分时看完整且不重复的占比"],[
                [r["source"],r["complete"],r["unique_prompts"],round(r["score"],4),
                 f'{r["unique_prompts"]/r["rows"]:.1%}'] for r in data["ranked"]]
        return ["来源","完整问答","不同问题","质量信号（估算）"],[
            [r["source"],r["complete"],r["unique_prompts"],round(r["score"],4)] for r in data["ranked"]]
    if limit and op in {"investigate","query","build"}:
        return data["columns"],data["rows"][:limit]
    if limit and op=="link":
        return ["本批编号","匹配编号"],[[r["left"],r["right"]] for r in data[:limit]]
    if limit and op=="fuse" and data["entities"]:
        keys=list(data["entities"][0]["fields"])
        return ["来源数",*keys],[[len(r["members"]),*(r["fields"][k]["value"] for k in keys)]
                                 for r in data["entities"][:limit]]
    return [],[]


def _safe_result(mounted, result, receipt):
    plan=result.planning
    op=plan.get("selected")
    checks=plan.get("execution",{})
    success=result.status=="candidate"
    cols,rows=_preview(mounted,op,result.value,mounted.spec.preview_rows) if success else ([],[])
    response={"status":result.status,"reason":result.reason,"operation":op,
            "message_id":receipt,"source_writes":0,"published":False,
            "counts":result.trace[-1].get("counts",{}) if success and result.trace else {},
            "rules":[{"source":i["source"],"field":i["field"],"changed":i["changed"],
                      "title":mounted.workspace.sources[i["source"]].labels.get(i["field"],i["field"])}
                     for i in plan.get("rules",[])],
            "recheck":[[i["source"],i["field"]] for i in plan.get("recheck",[])],
            "inputs":checks.get("inputs_used",list(plan.get("snapshots",{}))),
            "references":list(plan.get("reference_versions",{})),
            "columns":[_cell(x) for x in cols],"rows":[[_cell(v) for v in row] for row in rows]}
    if result.reason in ("calendar_definition_needed","category_definition_needed"):
        allowed=("question","guidance","context","impact","options","revision","role","source")
        response["clarification"]={k:plan["clarification"][k] for k in allowed}
        if result.reason=="category_definition_needed" and not mounted.spec.preview_rows:
            response["clarification"]["impact"]="按名称和按编码会得到不同的分组，当前权限不显示分组数量。"
        if result.reason=="calendar_definition_needed" and not mounted.spec.preview_rows:
            response["clarification"]["context"]=""
            response["clarification"]["impact"]="不同日期会影响统计范围，当前权限不显示受影响的记录数量。"
    if success and "calendar" in plan:
        response["calendar"]={k:plan["calendar"][k] for k in ("source","role","field","basis")}
    if success and "event_window" in plan:
        response["event_window"]={k:plan["event_window"][k] for k in ("source","anchor","stop_minute","bounds")}
        if cols and "event_measures" in plan and len(plan["event_measures"]["labels"])==len(cols):
            response["display_columns"]=plan["event_measures"]["labels"]
    if success and "grouping" in plan:
        response["grouping"]={k:plan["grouping"][k] for k in ("source","role","basis","verified","relation")}
        if plan["grouping"].get("by_scope"):
            response["grouping"]["scoped"]=True
    return response


def install(settings, store):
    spaces={s.spec.id:s for s in settings.local_workspaces}
    if not spaces:
        return {},None,None
    if (len(spaces)!=len(settings.local_workspaces) or not isinstance(settings.model,ChatModel)
            or settings.model.host not in {"localhost","127.0.0.1","::1"}):
        raise ValueError("登记工作区须使用本机模型与独立代号。")
    for slot in spaces.values():
        owners=[a for a in settings.actors.values() if a.name==slot.spec.owner]
        if len(owners)!=1 or not slot.allowed(owners[0]):
            raise ValueError("必须登记唯一且具备用途权限的需求人。")
        if slot.spec.rule_reviewer:
            reviewers=[a for a in settings.actors.values() if a.name==slot.spec.rule_reviewer]
            if len(reviewers)!=1 or not slot.can_review(reviewers[0]):
                raise ValueError("清洗规则须由登记的复核人独立确认。")
        if settings.autonomy and slot.spec.organization!=settings.autonomy.organization:
            raise ValueError("不能跨组织登记工作区。")
    guard=Lock()

    def ask(key,body,actor):
        from .agent import LocalPlanner
        from .databases import load_tables
        from .local import _local_scope
        from .ordinary import run,Transport
        from uuid import uuid4
        slot=spaces.get(key)
        if not slot or not slot.allowed(actor):
            raise HTTPException(404,"未登记这个工作区。")
        if not guard.acquire(blocking=False):
            raise HTTPException(409,"本机仍在核验上一项请求，请稍后再试。")
        receipt=uuid4().hex
        event=dict(actor=actor.name,workspace=key,question_hash=digest(body.requirement),
                   purpose=slot.spec.purpose,organization=slot.spec.organization,revision=slot.revision,
                   published=False,preview_limit=slot.spec.preview_rows)
        try:
            if body.revision!=slot.revision or _revision(slot.spec,slot.file)!=slot.revision:
                raise HTTPException(409,"登记信息已变化，请核对权限后重新加载工作区。")
            cfg=slot.workspace
            if body.snapshot:
                from ..studio.catalog import read_snapshot,fingerprint
                tables,versions,snapshot=read_snapshot(slot)
                if snapshot!=body.snapshot:
                    raise HTTPException(409,"来源或规则有更新，请刷新数据关系再重新提问。")
            else:
                tables=load_tables(cfg,slot.file.parent)
            transport=Transport(LocalPlanner(settings.model),cfg.max_steps)
            result=run(cfg,slot.file.parent,tables,_local_scope(cfg),body.requirement,transport,
                       clock_answer=body.calendar,grouping_answer=body.grouping)
            if body.snapshot:
                from ..studio.session import summarize
                if fingerprint(slot,versions)!=snapshot:
                    raise HTTPException(409,"权限或规则已变化，结果未展示。")
                response=summarize(slot,result,receipt)
                response.update(snapshot=snapshot,versions={k:versions[k][:12] for k in response["inputs"]
                                                            if k in versions and slot.spec.preview_rows})
                event["map_snapshot"]=snapshot
            else:
                response=_safe_result(slot,result,receipt)
            if "clarification" in response and slot.spec.clarification_fields:
                from .clarification_samples import examples
                evidence=examples(slot,result,tables,body.requirement)
                if evidence:
                    response["clarification"]["examples"]=evidence
                    event["clarification_samples"]=dict(snapshot=evidence["snapshot"],
                            rows=len(evidence["rows"]),content_hash=digest(evidence))
            store.audit("workspace-"+receipt,dict(event,status=result.status,reason=result.reason,
                         operation=result.planning.get("selected"),result_hash=digest(response),
                         snapshots=result.planning.get("snapshots",{}),projections=result.planning.get("rules",[]),
                         reference_versions=result.planning.get("reference_versions",{}),
                         calendar=response.get("calendar"),
                         event_window=result.planning.get("event_window"),
                         grouping=response.get("grouping"),
                         grouping_revision=body.grouping.revision if body.grouping else None,
                         clarification=body.calendar.revision if body.calendar else None,
                         calls=len(transport.receipts)))
            return response
        except (OSError,sqlite3.Error,SourceError,ValueError,TypeError,KeyError) as error:
            store.audit("workspace-"+receipt,dict(event,status="blocked",reason=type(error).__name__))
            raise HTTPException(409,"来源、授权列或本机模型不可用，请核对登记。") from None
        finally:
            guard.release()
    def rules(key,revision,actor,decision=None):
        from uuid import uuid4
        slot=spaces.get(key)
        if not slot or not slot.can_review(actor):
            raise HTTPException(404,"未登记这个工作区。")
        if not guard.acquire(blocking=False):
            raise HTTPException(409,"上一项操作尚未结束。")
        try:
            if revision!=slot.revision or _revision(slot.spec,slot.file)!=slot.revision:
                raise HTTPException(409,"工作区已变更，请重新加载登记。")
            cfg=slot.workspace
            folder=slot.file.parent
            receipt=uuid4().hex
            # Recompute approved and pending items from current, permitted
            # data. Never let a browser submit a replacement rule or actor.
            items=rule_status(cfg,folder,web_actor=actor.name)
            if decision:
                revoke=decision.decision=="revoke"
                states={"active","needs_review"} if revoke else {"pending"}
                allowed={row["id"] for row in items if row["state"] in states}
                if not set(decision.proposals)<=allowed:
                    raise HTTPException(409,"待审版本已变更，请刷新后重新核对。")
                action=review(cfg,folder,decision.proposals,revoke=revoke,web_actor=actor.name)
                store.audit("workspace-"+receipt,dict(actor=actor.name,workspace=key,
                            purpose=slot.spec.purpose,revision=slot.revision,action=action["action"],
                            rules=action["rules"],published=False))
                return action
            output=[]
            for item in items:
                source=cfg.sources[item["source"]]
                examples=[]
                if item["state"]=="pending":
                    for row in item.get("preview",[])[:slot.spec.review_examples]:
                        scope="、".join(source.labels.get(c,c)+" "+_cell(v)
                                        for c,v in row.get("partition",{}).items())
                        examples.append([(scope+" · " if scope else "")+_cell(row["before"]),_cell(row["after"])])
                output.append(dict(id=item["id"],state=item["state"],table=source.label or item["source"],
                              field=source.labels.get(item["field"],item["field"]),
                              rule=instruction(cfg,item) if item["state"]!="needs_review" else "原规则与当前数据不符，需重新分析",
                              changed=item["changed"],rows=item["rows"],
                              examples=examples))
            store.audit("workspace-"+receipt,dict(actor=actor.name,workspace=key,purpose=slot.spec.purpose,
                        revision=slot.revision,action="review_preview",preview_limit=slot.spec.review_examples,
                        rules=[row["id"] for row in items],published=False))
            return {"items":output}
        except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,SourceError):
            raise HTTPException(409,"规则、数据版本或审核权限已变化，请核实登记。") from None
        finally:
            guard.release()
    return spaces,ask,rules
