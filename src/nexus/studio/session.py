"""A single read-only service for local users and explicit host-agent grants."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from threading import Lock
from types import SimpleNamespace
from uuid import uuid4

from ..algorithms.sql_checks import require
from ..harness.local import _local_scope
from ..harness.ordinary import Task, Transport, run
from ..harness.rulebook import apply_approved
from ..harness.workspace_web import _cell, _safe_result
from ..sources import SourceError
from ..store import canonical, digest
from . import catalog
from . import inspections
from . import event_pairs
from .metrics import BoundMeasure, Measure, understand
from .cohorts import BoundCohort, Cohort, detect
from .balance import Balance, BoundBalance, guard
from .coverage import Coverage, BoundCoverage, identify, wants_two
from .requirements import Checklist, check

ERRORS={
    "unsupported_pair_scope":"无法把两个时段、两种状态和其他要求全部对应到来源。没有放宽条件计算。",
    "paired_question_required":"请将原问题直接交给 nexus_ask，保留两项时间和状态条件，不能用单表统计代替。",
    "missing_evidence_fields":"无法从当前登记的列中确定全部必要字段。请核对列名、业务名称及主键。",
    "incomplete_evidence_key":"编号不完整或在不同地点重复。请保留完整的业务范围和编号。",
    "evidence_clock":"时间需要使用同一时区的完整日期或时间。请先在来源端核对日期。",
    "evidence_size":"本地证据核验的输入较大。请登记范围更小、可独立核对的快照。",
    "no_evidence":"没有可用于核对的记录。",
    "conflicting_measurements":"同一经办人和工单有不同的受理日或耗时。请先核实源记录。",
    "unsupported_inspection_scope":"此核验覆盖登记快照中的所有记录。请先核对需要筛选的范围。",
    "coverage_roles":"请按原问题出现的先后顺序指定两张明细表，并按要求选择分组。",
    "coverage_pair_needed":"这次需要联合核对两种明细。请使用 nexus_coverage，并保留没有明细的总体记录。",
    "unsupported_coverage":"当前覆盖核对只统计两类明细是否存在。请把时间段、明细条件或金额分开核对。",
    "unbound_population":"无法确认统计范围，已暂停计算。请把一个准确的分类值写在主表名称前，例如“院区为东院区的门诊登记”。多项条件或排除条件请分开核对。",
    "use_seek_on_one_probe":"要找可以关联的表，请仅给出起点表和一个编号。候选列由 Nexus 在获准目录中查找。",
    "separate_identity_from_values":"请把用于识别对象的完整编号和要比较的值分开。未声明的列不能充当编号。",
    "inconsistent_vote_keys":"几张表的完整编号类型或适用范围不同，暂不能认作同一个对象。",
    "invalid_operator_binding":"请检查操作需要几张表、字段是否存在，以及各列的角色是否重复。",
    "adjustment_id_missing":"明细没有独立且唯一的流水号，无法判断是否重复入账。",
    "invalid_money":"有金额缺失、为负或精度与所选单位不符。请核对原始金额。",
    "adjustment_plan_needed":"这次要同时核对主单和明细。请在「选择指标」里选择「核对主单与明细」，或请 Agent 使用 nexus_balance。",
    "units_unconfirmed":"两边的金额单位尚不明确。是相同单位，还是主单用元、明细用分？还需说明明细计入哪些状态。",
    "ambiguous_adjustment":"请确认是否加上或扣除明细、各自的金额单位和要计入的状态。当前不能用单表汇总代替。",
    "projected_events":"这张表按编号预先汇总过。请对事件条数求和，或核对缺少明细的记录。",
    "display_collision":"名称缺失或同名编号不唯一。请说明同名对象是否允许合并，或按编号分别统计。",
    "unverified_dimension":"请求的名称与候选分组无法验证为同一对象，请核对分组依据。",
    "event_window_not_registered":"当前没有登记这个时间范围。未使用全期总数代替。",
    "event_window_not_granted":"这个时长没有开放，请使用已登记的时段。",
    "event_window_empty":"这个时段没有可核验的明细，无法确认总数。",
    "event_window_anchor":"起算时间与来源的登记不符，请核对起点。",
    "event_window_ambiguous":"请指出唯一的起点和时间范围。",
    "measurement_conflict":"结果与要求的统计对象不符，已停止展示。",
    "population_filter_unverified":"未能验证这次统计范围，暂不展示可能混入其他类别的结果。请核对类别的名称和来源。",
    "category_code_incomplete":"分组所需的编号、名称或版本不完整。请检查原始登记。",
    "registration_changed":"工作区登记已改变。请用新配置重新打开，再确认用途和字段范围。",
    "snapshot_changed":"来源数据有更新。刷新后核对新版本，再决定是否重算。",
    "invalid_sources":"这张表没有在本次工作区中登记。",
    "invalid_binding":"字段未获准使用，或列名与当前数据不一致。",
    "row_table_denied":"未获准读取结果。请由本机负责人设置预览范围。",
    "unselected_source":"字段来自未选中的表。",
    "review_required":"请由业务负责人确认后再继续。",
    "relationship_incomplete":"有编号未对上，或两侧字段类型不同。请先检查关联范围。",
    "missing_path":"没有连接这两张表的完整编号。请先登记双方使用的编号和适用范围。",
    "ambiguous_path":"存在多条可能的关联路径。需要先明确本次采用哪条业务关系。",
    "agent_needed":"本地规则无法完整理解这句话。可以用下方的建议问题，或接入 Agent 或本机模型处理更复杂的要求。",
    "ambiguous_question":"多张表或多个字段使用了相同的名称。请把表名和字段一起写明。",
    "ambiguous_population":"无法唯一确定要统计的对象、状态或分组。请用登记时的名称说明要数什么、满足哪个状态。",
    "not_a_measure":"这列包含编号、单位、缺失文本或混合格式，无法直接做数值计算。",
    "measure_must_belong_to_base":"请用记录这项数值的表作为统计起点。",
    "filter_type":"筛选值和字段类型不一致。",
    "unsupported_operation":"当前请求超出本次授权的计算范围。",
    "budget_exhausted":"这次计算的步数已用完。",
    "model_unavailable":"无法连接本机模型。请检查模型服务，或先用本地规则。",
    "no_valid_query":"没有找到同时满足全部条件和核验要求的计算方案。请检查来源或统计对象。",
    "approved_rule_needs_recheck":"来源发生变化，已确认的清理规则需要复核。",
    "unresolved_intent":"缺少可核对的字段或业务定义。请补充统计对象、时间范围或所用数据源。",
    "independent_check_failed":"独立复算结果不同，已停止展示候选数据。",
    "agent_plan_incomplete":"当前计划缺少所需的字段或约束。请检查登记结构后重新提案。",
    "workspace_unavailable":"无法读取已登记的来源。请检查文件、字段和只读服务是否可用。",
    "no_applicable_requirement":"没找到能同时确认主项和全部配套项的明确要求。无法据此判断是否合规。",
    "unsupported_checklist_key":"单据可使用联合编号。配套核对需要独立的单列项目编号和条款编号。",
    "invalid_catalogue":"请检查目录内的项目编号与名称是否完整，单次最多 4096 项。",
    "invalid_policy":"条款编号必须唯一且不为空。",
    "large_policy":"条款长度超出本轮支持范围，请使用较小的政策目录。",
    "busy":"上一项请求还在核验，请稍后再试。"
}


class Compiled:
    """Supply a typed operation to the existing binder. No imitation LLM calls."""
    local_compiler=True
    model=SimpleNamespace(model=None)

    def __init__(self,task,bound=None):
        self.task=task
        self.bound=bound
        self.receipts=[]

    def __call__(self,messages):
        if not self.receipts:
            payload=self.task
        elif self.bound is not None and len(self.receipts)==1:
            spec=json.loads(messages[1]["content"])
            require("observed_catalog" in spec,"agent_plan_incomplete")
            payload={"sql":self.bound.compile(spec["observed_catalog"])}
        else:
            raise ValueError("agent_plan_incomplete")
        self.receipts.append(dict(step=len(self.receipts)+1,sha256=digest(payload)))
        return canonical(payload),"stop",len(self.receipts)


def compute(slot,tables,request,*,measurement=None,task=None,planner=None,calendar=None,grouping=None):
    """Both compiler and model enter ordinary.run; the host retains all grants."""
    workspace=slot.workspace
    require(sum(opt is not None for opt in (measurement,task,planner))<=1,"unsupported_operation")
    if isinstance(measurement,inspections.Inspection):
        require(not calendar and not grouping,"unsupported_operation")
        return inspections.run(slot,tables,measurement,request)
    if isinstance(measurement,Checklist):
        require(not calendar and not grouping,"unsupported_operation")
        return check(slot,tables,measurement)
    bound=None
    if planner is not None:
        provider=Transport(planner,workspace.max_steps)
    elif task is not None:
        require(task.action in ("seek","link","fuse","clean","curate"),"unsupported_operation")
        # Rule discovery has a persistent proposal stage. Only the workbench,
        # not an external tool, can initiate that stage.
        require(task.action!="clean" or not workspace.rulebook,"review_required")
        provider=Compiled(task.model_dump(mode="json",exclude_defaults=True))
    else:
        require(workspace.allow_row_tables,"row_table_denied")
        edges=catalog.links(workspace,tables)
        pair=event_pairs.detect(workspace,tables,request,edges)
        if not pair:
            require(not event_pairs.multiple_scopes(request),"unsupported_pair_scope")
            measurement=measurement or detect(workspace,tables,request,edges) or understand(workspace,tables,request,edges)
        if pair:
            require(measurement is None,"paired_question_required")
            bound=pair
        elif isinstance(measurement,Coverage):
            bound=BoundCoverage(workspace,tables,request,measurement)
        elif isinstance(measurement,Balance):
            bound=BoundBalance(workspace,tables,request,measurement)
        elif isinstance(measurement,Cohort):
            bound=BoundCohort(workspace,tables,request,measurement)
        else:
            bound=BoundMeasure(workspace,tables,edges,measurement)
        provider=Compiled(bound.task(),bound)
    result=run(workspace,slot.file.parent,tables,_local_scope(workspace),request,provider,
               clock_answer=calendar,grouping_answer=grouping)
    if isinstance(provider,Compiled):
        result.planning["compiled_steps"]=result.planning.pop("llm",[])
        result.planning["llm"]=[]
    if result.status=="candidate" and bound:
        try:
            actual,active,stale=apply_approved(workspace,slot.file.parent,tables,sources=bound.sources)
            require(not stale,"stale_rules")
            # Recompute on the same authorized normalized rows. A partial link,
            # an injected time condition or an unaccounted change must fail.
            if isinstance(bound,event_pairs.BoundEvents):
                checked=event_pairs.detect(workspace,actual,request,catalog.links(workspace,actual))
                require(checked is not None,"independent_check_failed")
            elif isinstance(measurement,Coverage):
                checked=BoundCoverage(workspace,actual,request,measurement)
            elif isinstance(measurement,Balance):
                checked=BoundBalance(workspace,actual,request,measurement)
            elif isinstance(measurement,Cohort):
                checked=BoundCohort(workspace,actual,request,measurement)
            else:
                from ..harness.event_windows import select
                workspace,actual,_=select(workspace,actual,request)
                checked=BoundMeasure(workspace,actual,catalog.links(workspace,actual),measurement)
            require(set(bound.sources)==set(result.value["sources"]),"unmatched_sources")
            result.planning["proof"]=checked.verify(result.value)
        except (TypeError,KeyError,ValueError,ArithmeticError,IndexError,OverflowError):
            raise ValueError("independent_check_failed") from None
    if result.status=="candidate" and result.planning.get("selected")=="fuse":
        from .votes import evidence
        require(workspace.allow_row_tables and slot.spec.preview_rows,"row_table_denied")
        try:
            actual,_,stale=apply_approved(workspace,slot.file.parent,tables,
                                        sources=list(result.planning["vote_identity"]))
            require(not stale,"stale_rules")
            summary,rows=evidence(actual,result.planning,result.value,slot.spec.preview_rows)
            result.planning["vote_proof"]=summary
            result.planning["vote_lineage"]=rows
        except (TypeError,KeyError,ValueError,ArithmeticError,IndexError,OverflowError) as exc:
            if str(exc)=="inconsistent_vote_keys":
                raise
            raise ValueError("independent_check_failed") from None
    return result


def _exact_sum_cells(rows):
    """Remove DuckDB's display padding only on the verified final aggregate.

    Group labels, codes, source text and all other operations are untouched.
    Use strings rather than passing long decimals through a machine float.
    """
    import re
    formatted=[]
    for row in rows:
        cell=row[-1]
        if isinstance(cell,str) and re.fullmatch(r"-?\d+\.\d+",cell):
            cell=cell.rstrip("0").rstrip(".")
        formatted.append([*row[:-1],cell])
    return formatted


def summarize(slot,result,receipt):
    response=_safe_result(slot,result,receipt)
    report=result.planning
    response["engine"]="model" if report.get("model") else "local"
    response["model_calls"]=len(report.get("llm",[]))
    response["methods"]=[s["method"] for s in result.trace if s.get("method")]
    response["model"]=report.get("model")
    if "checklist" in report:
        response["checklist"]=report["checklist"]
    if "inspection" in report:
        response["inspection"]=report["inspection"]
        response["message"]=report["inspection"]["notice"]
    if "vote_proof" in report:
        require(len(report["vote_lineage"])==len(response["rows"]),"independent_check_failed")
        response["vote_check"]=report["vote_proof"]
        response["lineage"]=report["vote_lineage"]
    if info:=report.get("proof"):
        response["verification"]={k:v for k,v in info.items() if k!="labels"}
        if response["columns"]:
            response["display_columns"]=info["labels"]
            if info.get("function")=="sum" and info.get("method")=="python_index":
                response["rows"]=_exact_sum_cells(response["rows"])
            if info.get("method")=="ledger_index":
                from decimal import Decimal
                response["rows"]=[[label,n,*[format(Decimal(str(v)),".2f") for v in amounts]]
                                  for label,n,*amounts in response["rows"]]
    feedback=report.get("execution",{}).get("attempts",[])
    if population:=report.get("execution",{}).get("population_filter"):
        response["population_filter"]=population
    if paired:=report.get("execution",{}).get("paired_events"):
        response["paired_events"]=paired
        response["message"]=("已按完整编号逐组复算两段时限和状态，"
            +("排除出现第二类事件的对象，保留没有对应记录的对象。"
              if paired["operation"]=="absent" else "只统计同时满足两项条件的对象，每个对象只计一次。"))
    if feedback:
        response["scope_checks"]=[step["metric_scope"] for step in feedback if step.get("metric_scope")]
        selected=next((s for s in feedback if s.get("selected")),{})
        if selected.get("projection",{}).get("grouped_annual_peak"):
            response["annual_series"]=selected["projection"]
        if selected.get("projection",{}).get("qualified_average"):
            response["qualified_average"]=selected["projection"]
            response["message"]="经手总数和可独立计时的工单数分开计算。按受理日进入窗口，截止日当天不计入。"
        if selected.get("projection",{}).get("handoff_rank"):
            response["handoff_rank"]=selected["projection"]
        if selected.get("projection",{}).get("monthly_comparison"):
            response["monthly_comparison"]=selected["projection"]
            response["message"]="按其他有记录月份的均值和两倍标准差筛查异常，仅作排查线索。"
        if selected.get("projection",{}).get("document_retrieval"):
            response["reference_search"]=selected["projection"]
            response["message"]="只定位到需复核的制度文件。是否违规仍需核实相关条件。"
        if selected.get("applied_repairs"):
            response["repairs"]=selected["applied_repairs"]
            if "unique_descriptive_match" in response["repairs"]:
                response["message"]="完整描述查不到。按购买人、时间和有记录的描述词只找到一个候选，请核实品名。"
            if "observed_activity_only" in response["repairs"]:
                response["message"]="若把没有转出记录的人补成零，会有多人并列。此处只比较实际发生过转出的人。"
                if selected.get("scope_check"):
                    n=selected["scope_check"]["rows"]
                    response["message"]=f"若把没有转出记录的人补成零，会有 {n} 人并列。此处只比较实际发生过转出的人。"
    if result.status!="candidate":
        response["message"]=ERRORS.get(result.reason,"当前证据还不足以出数。请检查字段、编号和统计范围。")
    # Operators report different populations. Never describe a capped preview
    # of matches or fused entities as the entire result.
    key={"link":"matched","fuse":"entities","seek":"candidates",
         "curate":"candidates","clean":"checked"}.get(response["operation"],"rows")
    response["total_rows"]=response["counts"].get(key,len(response["rows"]))
    response["truncated"]=response["total_rows"]>len(response["rows"])
    return response


class Session:
    """One immutable grant per process. No tool can replace a registration."""

    def __init__(self,slot,*,planner=None,sample_rows=0,log=None,agent=False):
        self.slot=slot
        self.planner=planner
        self.sample_rows=sample_rows
        self.log=log
        self.lock=Lock()
        self.agent=agent
        require(0<=sample_rows<=5 and (not sample_rows or slot.spec.preview_rows and not agent),
                "row_table_denied")
        require(not (agent and planner is not None),"unsupported_operation")

    def info(self):
        info=dict(**catalog.describe(self.slot),engine="model" if self.planner else "local",
                  sample_rows=self.sample_rows,agent_host=self.agent)
        if self.slot.spec.preview_rows:
            info["questions"]=inspections.suggestions(self.slot.workspace)+info["questions"]
            if self.agent:
                for table in info["tables"]:
                    checks=inspections.registered_checks(self.slot.workspace,table["name"])
                    if checks:
                        table["registered_checks"]=checks
        return info

    def sample(self,table,snapshot):
        require(not self.agent and self.sample_rows and table in self.slot.workspace.sources,"row_table_denied")
        tables,_,current=catalog.read_snapshot(self.slot)
        require(snapshot==current,"snapshot_changed")
        cols=list(tables[table].fields)
        return dict(snapshot=current,table=table,columns=cols,
                    rows=[[_cell(r["data"][c]) for c in cols]
                          for r in tables[table].records[:self.sample_rows]])

    def ask(self,question,snapshot,*,measurement=None,task=None,calendar=None,grouping=None):
        if not self.lock.acquire(blocking=False):
            raise ValueError("busy")
        try:
            require(isinstance(question,str) and 3<=len(question.strip())<=2000,"agent_needed")
            require(self.slot.spec.preview_rows>0,"row_table_denied")
            tables,hashes,current=catalog.read_snapshot(self.slot)
            require(current==snapshot,"snapshot_changed")
            receipt=uuid4().hex
            adjustments=[]
            if (measurement is not None or task is not None) and event_pairs.multiple_scopes(question):
                # A host-selected single or unconditional measure cannot
                # express two independent event windows. Keep the question.
                raise ValueError("paired_question_required")
            if measurement is None and task is None:
                measurement=inspections.detect(self.slot.workspace,question)
            if wants_two(question) and len(tables)>=3:
                if measurement is None and task is None:
                    cfg=self.slot.workspace
                    measurement=identify(cfg,catalog.links(cfg,tables),question)
                require(isinstance(measurement,Coverage),"coverage_pair_needed")
            elif task is None and "多少" in question and any(w in question for w in ("没有","未出现","没发生过")):
                cfg=self.slot.workspace
                single=detect(cfg,tables,question,catalog.links(cfg,tables))
                if single is not None:
                    if self.agent and isinstance(measurement,Coverage):
                        # A directory qualifier does not create a second event
                        # stream. Only narrow an extra model-proposed input for
                        # a complete, explicitly named ungrouped request.
                        names={measurement.first,measurement.second}
                        require(not measurement.by and measurement.parent==single.parent and
                                len(names)==2 and names<=set(tables) and single.detail in names,
                                "coverage_roles")
                        extra=next(iter(names-{single.detail}))
                        require(extra!=single.parent and all(label.casefold() not in question.casefold()
                                for label in (cfg.sources[extra].label,extra) if label),"coverage_roles")
                        adjustments.append(dict(operation="single_detail_only",parent=single.parent,
                                                detail=single.detail,excluded=extra))
                        measurement=single
                    elif measurement is None:
                        measurement=single
                    else:
                        require(measurement==single,"measurement_conflict")
            if self.agent or measurement is not None or (self.planner is None and task is None):
                guard(question,measurement)
            if self.agent:
                # Surface the actual structural constraint to the host agent before
                # the ordinary planner requests a correction from a static plan.
                # The host still owns the next proposal. Never drop a key.
                from ..harness.ordinary import _bind, _discovery_request, _vote_contract
                if _vote_contract(question,tables):
                    require(task is not None and task.action=="fuse","separate_identity_from_values")
                elif _discovery_request(question):
                    require(task is not None and task.action=="seek","use_seek_on_one_probe")
                if task is not None:
                    try:
                        _bind(task,tables)
                    except ValueError as exc:
                        if task.action=="seek":
                            raise ValueError("use_seek_on_one_probe") from None
                        if task.action=="fuse" and str(exc) in {"incomplete_identity","invalid_measure"}:
                            raise ValueError("separate_identity_from_values") from None
                        raise ValueError("invalid_operator_binding") from None
            if self.agent and isinstance(measurement,Measure):
                from .projections import bind_output
                from .population import align
                measurement,adjustments=bind_output(self.slot.workspace,tables,question,measurement)
                measurement,changed=align(self.slot.workspace,tables,question,measurement)
                adjustments.extend(changed)
            if isinstance(measurement,(Measure,Balance)):
                from .parent_scope import check_bound
                if isinstance(measurement,Measure):
                    stated={(test.field.split(".")[0],test.field.split(".")[1],test.value)
                            for test in measurement.filters if test.op=="eq"}
                else:
                    stated={(name,test.field,test.value) for name,test in (
                            (measurement.parent,measurement.parent_filter),
                            (measurement.detail,measurement.detail_filter)) if test}
                check_bound(self.slot.workspace,tables,question,stated)
            outcome=compute(self.slot,tables,question,measurement=measurement,task=task,
                            planner=self.planner if measurement is None and task is None else None,
                            calendar=calendar,grouping=grouping)
            require(current==catalog.fingerprint(self.slot,hashes),"snapshot_changed")
            reply=summarize(self.slot,outcome,receipt)
            if adjustments:
                reply["adjustments"]=adjustments
            if len(reply["rows"])>self.slot.spec.preview_rows:
                reply["rows"]=reply["rows"][:self.slot.spec.preview_rows]
                reply["truncated"]=True
            if self.agent:
                reply["rules"]=reply["rules"][:self.slot.spec.preview_rows]
                reply["recheck"]=reply["recheck"][:self.slot.spec.preview_rows]
            reply.update(snapshot=current,versions={n:hashes[n][:12] for n in reply["inputs"]+reply["references"] if n in hashes})
            if self.log:
                # Operators retain fingerprints, never SQL, raw requests, keys or cell content.
                event=dict(timestamp=datetime.now(timezone.utc).isoformat(),request=digest(question),snapshot=current,
                           receipt=receipt,operation=reply["operation"],result=digest(reply),status=outcome.status,
                           owner=self.slot.spec.owner,purpose=self.slot.spec.purpose,published=False,
                           versions=reply["versions"],model_calls=reply["model_calls"])
                self.log(event)
            return reply
        finally:
            self.lock.release()


def failed(error):
    reason=str(error) if isinstance(error,ValueError) and str(error) in ERRORS else "workspace_unavailable"
    return dict(status="blocked" if reason not in ("agent_needed","ambiguous_question","ambiguous_path",
        "missing_path","relationship_incomplete","review_required","not_a_measure","agent_plan_incomplete",
        "unverified_dimension","display_collision","projected_events","ambiguous_population",
        "units_unconfirmed","adjustment_plan_needed","ambiguous_adjustment","invalid_operator_binding",
        "use_seek_on_one_probe","separate_identity_from_values","coverage_roles","coverage_pair_needed",
        "unsupported_coverage","missing_evidence_fields","incomplete_evidence_key","evidence_clock",
        "evidence_size","no_evidence","unsupported_inspection_scope","conflicting_measurements",
        "paired_question_required","unsupported_pair_scope") else "review",
        reason=reason,message=ERRORS[reason],source_writes=0,published=False)


SAFE_ERRORS=(OSError,SourceError,ValueError,sqlite3.Error,KeyError,TypeError,ArithmeticError,RuntimeError)
