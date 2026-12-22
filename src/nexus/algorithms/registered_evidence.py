"""Domain evidence over explicitly bound local columns. No network or SQL.

Each operation receives normalized *field roles*, never a benchmark name or
question identifier. It returns proposed evidence: nothing is approved here.
"""
from __future__ import annotations
from collections import Counter,defaultdict
from datetime import datetime
from decimal import Decimal
import re

from . import work_evidence,offer_windows,operating_terms,periodic_investment
from .sql_checks import require

LABELS={"Budget":"预算","Authority":"决策权","Need":"需求","Timeline":"时间要求"}
STATES={"supported":"有依据","opposed":"有反证","unknown":"未说明","conflict":"说法冲突"}
STAGES={"Closed":"结束","Negotiation":"谈判","Quote":"报价","Discovery":"需求调研","Qualification":"资格审查"}
TERMS={"outside_window":"超出条款时段","within_window":"在条款时段内",
       "interpretation_needed":"需确认起效或截止口径","missing_clock":"缺少起算日期","conflict":"条款冲突"}


def _date(text):
    if text is None or not str(text).strip():
        return None
    value=str(text).strip()
    if not re.match(r"^\d{4}-\d\d-\d\d(?:[ T]|$)",value):
        raise ValueError("evidence_clock")
    try:
        d=datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("evidence_clock") from None
    require(d.tzinfo is None,"evidence_clock")
    return d


def _id(value):
    require(isinstance(value,(str,int)) and not isinstance(value,bool) and bool(str(value).strip())
            and len(str(value))<=192,"invalid_binding")
    return value


def _groups(records):
    by=defaultdict(list)
    for identity,row in records:
        key=tuple(_id(v) for v in row['group'])
        by[key].append((identity,row))
    return by


def _text(value):
    require(value is None or isinstance(value,str) and len(value)<=150000,"invalid_binding")
    return value or ""


def conversations(records):
    """A tie for latest or a missing clock makes that subject unresolved."""
    rows=[]
    unresolved=0
    for key,events in _groups(records).items():
        times=[_date(r["clock"]) for identity,r in events]
        latest=None if None in times else max(times)
        eligible=[(identity,r) for d,(identity,r) in zip(times,events) if latest and d==latest]
        if len(eligible)!=1:
            rows.append([*key,*([None]*len(events[0][0])),"全部","无法确定最后一条",None,None])
            unresolved+=1
            continue
        identity,entry=eligible[0]
        hits=work_evidence.buyer_evidence(_text(entry["speaker"]),_text(entry["dialogue"]))
        if not hits:
            unresolved+=1
            rows.append([*key,*identity,"全部","无法确认发言人",None,None])
        for h in hits:
            rows.append([*key,*identity,LABELS[h["factor"]],STATES[h["disposition"]],
                         h["supported_line"],h["opposed_line"]])
            unresolved+=int(h["disposition"] in ("conflict","unknown"))
    return ["事项","客户陈述","支持行","反证行"],rows,dict(unresolved=unresolved,method="buyer_evidence")


def milestones(records):
    rows=[]
    for key,events in _groups(records).items():
        tasks=[]
        saved=set()
        for identity,r in events:
            day=_date(r["clock"])
            tasks.append((identity,day,_text(r["state"]),_text(r["subject"]),_text(r.get("detail"))))
            saved.add(_text(r["stage"]))
        focus=work_evidence.activity_stage(tasks) if len(saved)==1 else None
        rows.append([*key,next(iter(saved)) if len(saved)==1 else "登记不一致",
                     STAGES[focus["task_focus"]] if focus else "证据不足",
                     focus["supporting_tasks"] if focus else 0,focus["last_activity"] if focus else None])
    return ["登记阶段","任务体现的阶段","可核对的任务","最近活动日"],rows,dict(
        unresolved=sum(r[-2]==0 for r in rows),method="activity_stage")


def offers(records):
    rows=[]
    missing=0
    for identity,r in records:
        days=offer_windows.windows(_text(r["clause"]))
        names={c["offer"] for c in days}
        found=offer_windows.proposals(_text(r["message"]),names)
        sent=_date(r["sent_at"])
        order=_date(r["purchased_at"])
        activation=_date(r.get("activated_at"))
        if not found:
            missing+=1
            rows.append([*identity,*r["reference"],None,None,None,None,None,
                         "待核对承诺或条款" if days else "无法确认适用条款"])
        for name,line in found:
            conditions=[c for c in days if c["offer"]==name]
            for hit in offer_windows.check(conditions,sent,order,activation):
                missing+=int(hit['needs_review'])
                state=TERMS[hit['window_status']]
                anchor="购买" if hit["anchor"]=="purchase" else "部署或激活"
                rows.append([*identity,*r["reference"],line,hit["policy_line"],anchor,
                             hit["days"],hit["elapsed_days"],state])
    return ["消息行","条款行","起算点","规定天数","已过天数","核验"],rows,dict(
        unresolved=missing,method="offer_windows.check")


def discounts(records):
    rows=[]
    missing=0
    for identity,r in records:
        clauses=operating_terms.discount_bands(_text(r["clause"]))
        unit={"CNY":"元","RMB":"元","USD":"$","GBP":"£","EUR":"€"}.get(r["currency"],r["currency"])
        if not clauses or any(t["currency"]!=unit for t in clauses):
            rate=None
        else:
            rate=operating_terms.discount_preview(clauses,r["gross"],r["net"])
        if rate is None:
            missing+=1
            rows.append([*identity,*r["reference"],None,None,None,"需确认金额、币种或条款"])
            continue
        gross,net=Decimal(str(r["gross"])),Decimal(str(r["net"]))
        ceiling=gross*(100-rate)/100
        delta=net-ceiling
        rows.append([*identity,*r["reference"],str(rate),format(ceiling,'.2f'),format(delta,'.2f'),
                     "折扣可能不足" if delta>Decimal(".01") else "未发现折扣缺口"])
    return ["减免比例（%）","按条款应付上限","实付减上限","核验"],rows,dict(
        unresolved=missing,method="discount_preview")


def funds(records):
    rows=[]
    for key,events in _groups(records).items():
        data=[]
        for _,r in events:
            day=_date(r["clock"])
            require(day is not None,"evidence_clock")
            data.append((day.date().isoformat(),r["price"]))
        res=periodic_investment.contributions(data)
        if not res:
            rows.append([*key,0,None,None,"有重复日期、缺价或无效价格"])
            continue
        dates=sorted(t for t,p in data)
        first,last=_date(dates[0]),_date(dates[-1])
        gaps=(last.year-first.year)*12+last.month-first.month+1-res["months"]
        rows.append([*key,res["months"],gaps,format(100*res["total_return"],".6f") if not gaps else None,
                     "缺少整月报价" if gaps else "各月最后报价"])
    return ["期数","缺月","等额投入收益率（%）","核验"],rows,dict(
        unresolved=sum(r[-2] is None for r in rows),method="periodic_investment.contributions")


def workload(records,criteria=None):
    from .qualified_average import local_summary
    def feed():
        for _,r in records:
            day=_date(r["intake"])
            require(day is not None,"evidence_clock")
            yield tuple(_id(k) for k in r["group"]),_id(r["work_item"]),day.date(),r["duration"]
    out,proof=local_summary(feed(),criteria)
    require(out,"no_evidence")
    proof.update(method="qualified_average",criteria=criteria,unresolved=sum(row[-1] is None for row in out))
    return ["经手工单数","有计时的工单数","平均处理时长（秒）"],out,proof


def desks(records,*,grouped=False):
    from . import editorial as ed
    data=[(_text(r["title"]),_text(r["lead"])) for _,r in records]
    require(len(data)<=200000 and sum(len(t)+len(b) for t,b in data)<=75000000,"invalid_binding")
    if len(data)>=500:
        try:
            estimates=ed.estimate(data)
        except ImportError:
            estimates=None
    else:
        estimates=None
    if estimates:
        result,meta=estimates
        method=meta["method"]
        samples=meta.get("pair_training",{}).get("synthetic_training_rows",0)
        view_count=len(meta.get("pair_training",{}).get("views",[]))
        explanation=("在当前文本中学习用词，叠加标题与导语的关联证据。" if view_count
                     else "在当前文本中学习用词。有效文本或词汇覆盖不足，未启用标题与导语联合分析。")
    else:
        # Same lexicon as weak supervision, never fabricate an unlabeled
        # category to force every input into a bucket.
        method="topic_vocabulary"
        samples=0
        view_count=0
        explanation="本次只按主题词统计。数据量、词汇覆盖或本机依赖未满足训练要求。"
        result=[]
        for t,b in data:
            corpus=ed.article(t,b)[0]
            votes=[len(p.findall(corpus)) for p in ed._SEEDS]
            result.append(ed.CLASSES[votes.index(max(votes))]
                          if max(votes)>=2 and votes.count(max(votes))==1 else None)
    counts=Counter(result)
    labels=["国际及公共事务","体育","商业","科技","无法确定"]
    inventory=list(zip(labels,[*ed.CLASSES,None],strict=True))
    evidence=dict(unresolved=counts[None],method=method,synthetic_examples=samples,
                  assignment_sha256=meta["assignment_sha256"] if estimates else ed.assignment_hash(data,result),
                  content_views=view_count,method_note=explanation,
                  symmetric_prior=bool(estimates and meta.get("symmetric_prior")))
    if grouped:
        # Segment after classifying the full snapshot. Narrow groups never
        # train the classifier or change how another group is interpreted.
        totals=defaultdict(Counter)
        for (_,row),category in zip(records,result,strict=True):
            key=tuple(_id(x) for x in row["group"])
            require(bool(key),"incomplete_evidence_key")
            totals[key][category]+=1
        rows=[]
        check=Counter()
        for key in sorted(totals,key=lambda k:tuple(map(str,k))):
            group=totals[key]
            size=sum(group.values())
            check.update(group)
            for label,category in inventory:
                fraction=Decimal(group[category])/size
                rows.append([*key,label,group[category],size,format(fraction,".6f")])
        require(check==counts and sum(r[-3] for r in rows)==len(data),"independent_check_failed")
        evidence.update(groups=len(totals),denominator="all_registered_articles_in_group")
        return ["估计主题","篇数","总篇数","占比"],rows,evidence
    rows=[[label,counts[category]] for label,category in inventory]
    require(sum(r[1] for r in rows)==len(data),"independent_check_failed")
    return ["估计主题","篇数"],rows,evidence


def desk_shares(records):
    return desks(records,grouped=True)
