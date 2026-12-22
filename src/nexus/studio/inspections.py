"""Reusable, read-only evidence checks on registered aliases and snapshots.

Select a unique documented role set, or accept an explicit field binding
from the local host. No SQL, file paths, raw transcripts or publishing tools.
"""
from __future__ import annotations
from typing import Literal

from pydantic import Field
import re

from ..algorithms import registered_evidence as engine
from ..algorithms.sql_checks import require
from ..contracts import Contract,Name
from ..harness.rulebook import apply_approved
from ..harness.runtime import Result
from .catalog import links
from .inspection_intents import intent


class Inspection(Contract):
    inspection: Literal["conversations","milestones","offers","discounts","funds","desks","workload","desk_shares"]
    source: Name
    fields: dict[Name,Name]=Field(min_length=1,max_length=8)
    group: tuple[Name,...]=Field(default=(),max_length=4)
    document: Name|None=None
    clause: Name|None=None


# Exact registered meanings are preferred to raw spelling variants. No fuzzy
# matching of money, service periods, people or legal-document identifiers.
_ROLES={
 "operator":("handler_id","agent_id","worker_id","employee_id","经办人编号","工号","客服编号","员工编号"),
 "work_item":("ticket_id","case_id","work_item_id","工单编号","工单号","受理单号"),
 "intake":("opened_at","received_at","工单受理日","受理时间","建单时间"),
 "duration":("attributed_seconds","handle_seconds","可归因处理秒数","可计时秒数","独立处理秒数"),
 "speaker":("buyer_name","customer_name","participant","客户姓名","客户称呼","买方姓名"),
 "dialogue":("transcript","dialogue","对话记录","通话转写","沟通原文"),
 "clock":("recorded_at","activity_date","trading_date","price_date","通话时间","记录时间","任务日期","交易日","报价日期"),
 "subject":("subject","task_subject","工作事项","任务主题"),
 "detail":("task_description","task_body","任务说明"),
 "state":("task_status","任务状态"),
 "stage":("registered_stage","current_stage","登记阶段","商机阶段"),
 "message":("staff_message","agent_message","客服原话","客服消息","员工消息"),
 "sent_at":("sent_at","发送时间","承诺日期"),
 "purchased_at":("purchase_date","purchased_at","购买日期","购买日","下单时间"),
 "activated_at":("activation_date","activated_at","deployed_at","激活日","部署日期","启用日期"),
 "gross":("gross_amount","basket_gross","原始总价","折前金额","订单原价"),
 "net":("net_amount","basket_net","实付金额","实付总额","折后金额"),
 "currency":("currency","currency_code","币种"),
 "clause":("clause","policy_text","policy_body","条款正文","制度正文"),
 "price":("close_price","adjusted_close","closing_price","收盘价","复权收盘价"),
 "title":("headline","news_title","新闻标题","文章标题"),
 "lead":("lead","article_lead","新闻导语","文章导语","新闻摘要"),
 "writer":("author_id","writer_code","作者编号","撰稿人编号","记者编号"),
 "region":("branch_id","site_code","organization_id","院区编号","地点编号","机构编号","门店编号"),
 "buyer":("lead_id","buyer_id","customer_id","客户编号","线索编号"),
 "opportunity":("deal_id","opportunity_id","商机编号"),
 "instrument":("index_code","instrument_id","fund_code","标的代码","指数代码","基金代码")
}
# Whole-population operations only. Never silently drop a user filter.
_SPECS={
 "workload":(engine.workload,("work_item","intake","duration"),(),"operator",
             "按经办人列出经手工单数、有计时的工单数和平均处理时长",
             "按经手人和工单去重。转派等无独立计时的工单计入工作量，平均值只计算有可归因时长的工单。"),
 "conversations":(engine.conversations,("speaker","dialogue","clock"),(),"buyer",
               "核对每位客户最后一次沟通中的预算、决策权、需求和时间要求",
               "只核对客户本人说过的话。冲突和未说明的事项仍需核实。"),
 "milestones":(engine.milestones,("subject","clock","state","stage"),("detail",),"opportunity",
               "逐笔核对商机登记阶段与实际任务进展",
               "任务记录只能说明工作进展，不会改写商机登记。"),
 "offers":(engine.offers,("message","sent_at","purchased_at"),("activated_at",),None,
               "逐条核对客服承诺与制度规定的服务期限",
               "按单据关联的条款核对。缺少起算日、口径有歧义或找不到适用条款时，保留复核提示。"),
 "discounts":(engine.discounts,("gross","net","currency"),(),None,
               "逐单核对实际折扣是否达到制度规定的折扣档位",
               "按同币种的折前、实付合计核对。跨档、有例外或币种不一致的记录保留待核。"),
 "funds":(engine.funds,("clock","price"),(),"instrument",
               "按每月最后一次报价计算各标的的等额定投收益率",
               "以各自全部可用月份为区间，每月等额投入，按最后报价估值。中间缺月或同日多价时不计算收益率。"),
 "desks":(engine.desks,("title","lead"),(),None,
               "按新闻标题和导语估算各主题的文章篇数",
               "仅支持英文新闻的国际、体育、商业与科技主题。栏目来自内容估计，未识别的文章另列。"),
 "desk_shares":(engine.desk_shares,("title","lead"),(),"writer",
               "按作者统计各新闻主题的篇数和占比",
               "仅估计英文报道。先从全部标题和导语判断主题，再按作者统计。分母含无法确定主题的稿件，占比按 0 到 1 显示。")
}
_POLICY={"offers","discounts"}


def _norm(s):
    return re.sub(r"[\s_\-，、。？！,.?!]","",str(s or "").casefold())


def _match(spec,role):
    names={_norm(k) for k in _ROLES[role]}
    # A declared role overrides the raw spelling. A generic display name
    # without a semantic role supplies no alternative meaning.
    declared={_norm(k) for values in _ROLES.values() for k in values}
    return [c for c in spec.columns if (_norm(spec.labels.get(c)) in names
            if _norm(spec.labels.get(c)) in declared
            else names.intersection({_norm(c),_norm(spec.headers.get(c))}))]


def _automatic(cfg,name,kind):
    spec=cfg.sources[name]
    if not spec.primary or spec.event_count:
        return
    _,required,optional,group,_,_=_SPECS[kind]
    roles={}
    for key in (*required,*optional):
        found=_match(spec,key)
        if len(found)>1 or not found and key in required:
            return
        if found:
            roles[key]=found[0]
    identity=[]
    if group:
        fields=_match(spec,group)
        where=_match(spec,"region")
        if len(fields)!=1 or len(where)>1:
            return
        identity=where+fields
    if len(set(roles.values())|set(identity))!=len(roles)+len(identity):
        return
    doc=clause=None
    if kind in _POLICY:
        paths=[]
        for k,other in cfg.sources.items():
            if k==name or not other.primary or other.event_count:
                continue
            possible=_match(other,"clause")
            if len(possible)!=1:
                continue
            namespaces=[other.columns[c] for c in other.primary]
            if all(s and list(spec.columns.values()).count(s)==1 for s in namespaces):
                paths.append((k,possible[0]))
        if len(paths)!=1:
            return
        doc,clause=paths[0]
    return Inspection(inspection=kind,source=name,fields=roles,group=tuple(identity),document=doc,clause=clause)


def suggestions(cfg):
    options=[]
    for kind,(_,_,_,_,question,_) in _SPECS.items():
        matches=[p for s in cfg.sources if (p:=_automatic(cfg,s,kind))]
        if len(matches)==1:
            options.append(question)
    return options


def registered_checks(cfg,source):
    """Describe bindings derivable from the authorized catalog only.

    The descriptions contain no examples or record counts. A client may
    propose a binding, but it still has to pass the live scope checks.
    """
    return [plan.model_dump(mode="json",exclude_none=True)
            for kind in _SPECS if (plan:=_automatic(cfg,source,kind))]


def missing_key_hint(cfg,check):
    """Offer the full declared key only when no role or source is ambiguous."""
    if not check or not check.group or check.source not in cfg.sources:
        return
    match=_automatic(cfg,check.source,check.inspection)
    if (match and match.fields==check.fields and match.document==check.document and
            match.clause==check.clause and set(check.group)<set(match.group)):
        return dict(inspection=check.inspection,source=check.source,required_group=list(match.group))


def detect(cfg,request):
    kind=intent(request,_SPECS)
    if kind:
        matches=[p for s in cfg.sources if (p:=_automatic(cfg,s,kind))]
        require(len(matches)==1,"ambiguous_question" if matches else "missing_evidence_fields")
        return matches[0]


def _indexes(workspace,tables,plan):
    if plan.document is None:
        return (),{}
    choices=[e for e in links(workspace,tables) if e.child==plan.source and e.parent==plan.document and e.usable]
    require(len(choices)==1,"relationship_incomplete")
    rel=choices[0]
    parent=tables[plan.document]
    stated=_match(workspace.sources[plan.document],"clause")
    require(not stated or plan.clause in stated,"invalid_binding")
    require(plan.clause in parent.fields and plan.clause not in rel.right
            and parent.fields[plan.clause].type=="text","invalid_binding")
    index={}
    for record in parent.records:
        values=record["data"]
        idx=tuple(values[k] for k in rel.right)
        require(idx not in index,"relationship_incomplete")
        index[idx]=values[plan.clause]
    return rel.left,index


def run(slot,tables,plan,question):
    cfg=slot.workspace
    require(cfg.allow_row_tables and slot.spec.preview_rows,"row_table_denied")
    method,required,optional,group,_,notice=_SPECS[plan.inspection]
    policy=plan.inspection in _POLICY
    require((plan.document is not None)==policy and (plan.clause is not None)==policy,"invalid_binding")
    require(bool(plan.group)==bool(group) and set(required)<=plan.fields.keys()<=set(required+optional),
            "missing_evidence_fields")
    # An agent can bind opaque aliases but cannot suppress scope conditions.
    require(intent(question,_SPECS)==plan.inspection,"unsupported_inspection_scope")
    names=[plan.source]+([plan.document] if plan.document else [])
    require(len(set(names))==len(names) and set(names)<=set(tables) and
            all(cfg.sources[n].primary and not cfg.sources[n].event_count for n in names),"invalid_sources")
    fields=[*plan.fields.values(),*plan.group]
    require(len(set(fields))==len(fields) and set(fields)<=tables[plan.source].fields.keys(),"invalid_binding")
    spec=cfg.sources[plan.source]
    registered={role:set(_match(spec,role)) for role in _ROLES}
    assigned=set().union(*registered.values())
    for role,field in plan.fields.items():
        if registered[role] or field in assigned:
            require(field in registered[role],"invalid_binding")
    for role in optional:
        require(not registered[role] or role in plan.fields,"missing_evidence_fields")
    if group:
        expected=registered["region"] | registered[group]
        if plan.inspection=="desk_shares":
            require(len(registered[group])==1 and len(registered["region"])<=1 and
                    set(plan.group)==expected,"incomplete_evidence_key")
        require(expected<=set(plan.group) and len(plan.group)>len(registered["region"])
                and not (set(plan.group) & (assigned-expected)),"incomplete_evidence_key")
    tables,rules,invalid=apply_approved(cfg,slot.file.parent,tables,sources=set(names))
    require(not invalid,"approved_rule_needs_recheck")
    path,index=_indexes(cfg,tables,plan)
    records=[]
    unique=set()
    total_size=0
    for record in tables[plan.source].records:
        values=record["data"]
        identity=tuple(engine._id(values[k]) for k in spec.primary)
        require(identity not in unique,"incomplete_evidence_key")
        unique.add(identity)
        row={k:values[v] for k,v in plan.fields.items()}
        if path:
            key=tuple(values[k] for k in path)
            require(key in index,"relationship_incomplete")
            row.update(reference=key,clause=index[key])
        if plan.group:
            row.update(group=tuple(values[k] for k in plan.group))
        total_size+=sum(len(x) for x in row.values() if isinstance(x,str))
        require(total_size<=75_000_000 and len(records)<200000,"evidence_size")
        records.append((identity,row))
    require(records,"no_evidence")
    if plan.inspection=="workload":
        from ..algorithms import qualified_average
        criteria=qualified_average.parse(question,require_identifier=False) if re.search(r"截至|截止",question) else None
        require(criteria is not None or not re.search(r"截至|截止",question),"unsupported_inspection_scope")
        headings,rows,details=method(records,criteria)
        if criteria:
            notice+=f"按受理日统计，含 {details['start']}，不含 {details['as_of_exclusive']}。"
            if details["tied"]:
                notice+="并列人员全部保留。"
    else:
        headings,rows,details=method(records)
    if details.get("method_note"):
        notice=details["method_note"]+notice
    if details.get("symmetric_prior"):
        notice+="初始分类数量接近，采用均衡类别假设。若真实栏目比例不均，篇数估计可能偏差较大。"
    headers=[spec.labels.get(c,c) for c in plan.group]
    if plan.inspection in {"conversations","offers","discounts"}:
        headers.extend(spec.labels.get(c,c) for c in spec.primary)
    if path:
        parent=cfg.sources[plan.document]
        headers.extend(parent.labels.get(c,c) for c in parent.primary)
    headings=headers+headings
    require(all(len(row)==len(headings) for row in rows),"independent_check_failed")
    details.update(scope="participation_window" if details.get("start") else "registered_snapshot",
                   source_records=len(records),automatic_approval=False,
                   bindings=plan.model_dump(mode="json",exclude_none=True),notice=notice)
    refs={}
    if rules and cfg.rulebook:
        keys={(r["source"],r["field"]) for r in rules}
        refs={s.reference:True for s in cfg.rulebook.standards if (s.source,s.field) in keys}
    counts=dict(rows=len(rows),unresolved=details["unresolved"])
    plan_record=dict(selected="investigate",rules=rules,reference_versions=refs,
                     inspection=details,execution=dict(inputs_used=names))
    return Result("candidate","evidence_check",[dict(method=details["method"],counts=counts)],
                  dict(columns=headings,rows=rows),plan_record)
