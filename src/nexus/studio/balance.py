"""Reconcile gross and net per parent, retaining documents without items.

One declared complete key, a single detail population and an explicit unit
conversion. A successful query is insufficient. A separate record index
reconstructs all amounts and the exact document count from the granted rows.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re
from typing import Annotated, Literal

from pydantic import StringConstraints

from ..algorithms.sql_checks import quote, require
from ..contracts import Contract, Name
from .catalog import links
from .population import needs_calendar


class Equals(Contract):
    field: Name
    value: Annotated[str,StringConstraints(min_length=1,max_length=96)]


class Balance(Contract):
    parent: Name
    detail: Name
    group: Name
    amount: Name
    adjustment: Name
    operation: Literal["subtract","add"]
    unit: Literal["same","hundredths"]
    parent_filter: Equals | None=None
    detail_filter: Equals | None=None


def _operators(text):
    # A list of outputs may be introduced by "plus" in an earlier clause.
    # Remove only a bounded list marker, never an actual addition of fees.
    text=re.sub(r",\s*plus\s+(?:the\s+)?(?:two|three|four|five|\d+)\s+"
                r"(?:columns|outputs|amounts|figures|fields)(?=\s*[.:,;])","",text,flags=re.I)
    minus=bool(re.search(r"减去|减掉|扣掉|扣除|扣减|\b(?:less|subtract(?:ing)?|minus|deduct(?:ing)?)\b",text,re.I))
    plus=bool(re.search(r"加上|加回|加计|\b(?:plus|add(?:ing)?)\b",text,re.I))
    return minus,plus


def _unit(text):
    """Never infer an exchange rate or the direction of a conversion from values."""
    if re.search(r"未定|没定|不确定|不清楚|待确认|尚未|不明|汇率|外币|\b(?:unknown|unspecified|currency exchange)\b",text,re.I):
        return None
    if sum(bool(re.search(pattern,text,re.I)) for pattern in (
            r"美元|美金|\b(?:dollars?|USD)\b",r"欧元|\b(?:euros?|EUR)\b",
            r"人民币|(?<![美欧澳港加新])元|\b(?:yuan|CNY|RMB)\b"))>1:
        return None
    minor=r"(?:分(?:[）)。，、；,;]|$)|\bcents?\b)"
    major=r"(?:元|\b(?:dollars?|yuan|euros?|USD|EUR)\b)"
    same=r"(?:单位(?:相同|一致)|同(?:一|样的?)?单位|(?:都|均)(?:是|为|按|用|以)元|(?:both (?:in )?(?:dollars?|yuan|euros?)|same units?))"
    minor_match=re.search(minor,text,re.I)
    if minor_match:
        prefix=text[:minor_match.start()]
        if re.search(same,prefix,re.I) or re.search(r"单位(?:相同|一致)|同(?:一|样的?)?单位|same units?",text,re.I):
            return None
        if re.search(major,prefix,re.I):
            return "hundredths"
        return None
    return "same" if re.search(same,text,re.I) or len(re.findall(major,text,re.I))==2 else None


def requested(text):
    amounts=re.search(r"金额|价款|净额|应收|总价|退款|款项|费用|扣款|实收|加收|原价|运费|货款|原额|"
                      r"\b(?:amounts?|gross|net|charges?|refunds?|fees?|surcharges?|payments?|credits?|prices?)\b",text,re.I)
    return bool(amounts and (any(_operators(text)) or re.search(r"净额|差额|\bnet (?:amount|total|revenue|balance)\b",text,re.I)))


def guard(text,plan):
    if not isinstance(plan,Balance) and not requested(text):
        return
    unit=_unit(text)
    require(unit,"units_unconfirmed")
    minus,plus=_operators(text)
    require(minus!=plus and not re.search(r"不(?:要|用|应|可)?(?:减去|扣除|加上|加计|扣减)|"
        r"\b(?:not|never|without|don't)\s+(?:subtract|deduct|add)",text,re.I),"ambiguous_adjustment")
    op="subtract" if minus else "add"
    require(isinstance(plan,Balance),"adjustment_plan_needed")
    require(op==plan.operation and unit==plan.unit,"ambiguous_adjustment")
    require(not needs_calendar(text) and not re.search(
        r"截至|起算|\d{4}[-年/]|时间段|首次|最近|\d+天|[<>≥≤]|\b(?:since|until|before|after|between|first|latest)\b",text,re.I),
        "event_window_not_registered")
    require(not re.search(
        r"排除|剔除|不包括|不算|除外|不含|仅有|至少|最多|只(?:要|含|看|算|统计|保留)有|"
        r"只(?:要|含|看|算|统计|保留)没有|百分比|折扣率|均值|平均|占比|\b(?:exclude|except|excluding|only with|at least|average|ratio)\b",
        text,re.I),
        "ambiguous_adjustment")


def _label(spec,key):
    return spec.labels.get(key,key)


def _named(text,label):
    return bool(label and (label.casefold() in text.casefold() if re.search(r"[\u3400-\u9fff]",label)
           else re.search(r"(?<!\w)"+re.escape(label)+r"(?!\w)",text,re.I)))


def _states(table,spec,text):
    # Only small categorical domains. Do not let mentions such as "未成功"
    # or "no posted charges" create an unrequested inclusion predicate.
    for key,column in table.fields.items():
        if column.namespace or key in spec.primary or column.type!="text":
            continue
        if not re.search(r"状态|处理结果|标记|标志|(?:status|state|stage|outcome)$",_label(spec,key),re.I):
            continue
        values={str(r["data"][key]) for r in table.records if r["data"][key] is not None}
        if len(values)>128:
            continue
        for value in values:
            if not value or not _named(text,value):
                continue
            if re.search(r"(?:包括|含)(?:未|不|非)"+re.escape(value),text) and re.search(r"全部|所有",text):
                continue
            require(not re.search(r"(?:排除|除了|未|非|不|not |excluding )"+re.escape(value),text,re.I),
                    "ambiguous_adjustment")
            yield key,value


def _validate_filter(table,spec,test,text):
    if test:
        require(test.field in table.fields and table.fields[test.field].type=="text"
                and not table.fields[test.field].namespace and test.field not in spec.primary,"invalid_binding")
        require(_named(text,test.value) and test.value.strip() and not re.search(r"[\000-\037]",test.value)
                and any(row["data"][test.field]==test.value for row in table.records),"ambiguous_adjustment")
    states=set(_states(table,spec,text))
    if states:
        require(test is not None and states=={(test.field,test.value)},"ambiguous_adjustment")


def _matches(data,condition):
    return condition is None or data[condition.field]==condition.value


def _filtered(text):
    """An instruction about counting grain carries no population predicate."""
    eligibility=re.sub(r"\bonly\s+(?:once|one\s+time)\b|只(?:算|计|计算|计入|统计)(?:一|1)次","",text,flags=re.I)
    return bool(re.search(r"只(?:算|看|保留|计)|仅限|仅统计|\bonly\b",eligibility,re.I))


def _money(table,spec,field,minor=False):
    require(field in table.fields and field not in spec.primary and not table.fields[field].namespace,"invalid_binding")
    pattern=re.compile(r"[0-9]{1,15}" if minor else r"[0-9]{1,15}(?:\.[0-9]{1,2})?")
    require(all(pattern.fullmatch(str(r["data"][field])) for r in table.records),"invalid_money")


class BoundBalance:
    roles=["group_label","documents","gross","adjustments","net"]

    def __init__(self,cfg,tables,question,plan):
        guard(question,plan)
        self.sources=[plan.parent,plan.detail]
        self.plan=plan
        self.tables=tables
        require(plan.parent!=plan.detail and set(self.sources)<=set(tables),"invalid_sources")
        pair=[e for e in links(cfg,tables) if e.parent==plan.parent and e.child==plan.detail]
        require(len(pair)==1,"missing_path")
        self.edge=pair[0]
        require(self.edge.usable,"relationship_incomplete")
        p,d=(cfg.sources[name] for name in self.sources)
        header,items=(tables[name] for name in self.sources)
        require(not p.event_count and not d.event_count,"projected_events")
        require(d.primary,"adjustment_id_missing")
        keys={tuple(r["data"][k] for k in d.primary) for r in items.records}
        require(len(keys)==len(items.records) and all(
            all(v is not None and str(v).strip() for v in key) for key in keys),"adjustment_id_missing")
        require(plan.group in header.fields and plan.group!=plan.amount and
                all(r["data"][plan.group] is not None and str(r["data"][plan.group]).strip()
                    for r in header.records),"unverified_dimension")
        for spec,key in ((p,plan.group),(p,plan.amount),(d,plan.adjustment)):
            require(_named(question,_label(spec,key)) or _named(question,key),"invalid_binding")
        # If two possible grouping attributes are mentioned, eligibility must
        # come from an explicit "by" rather than a coincidentally named column.
        named=[field for field in header.fields if
               any(re.search(r"(?:按照?|以|每个|各个|\bby\s+|\bper\s+|\bfor each\s+)[「“‘'\" ]*"
                             +re.escape(label)+r"(?![a-z0-9_])",question,re.I)
                   for label in (_label(p,field),field))]
        require(not named or named==[plan.group],"unverified_dimension")
        _money(header,p,plan.amount)
        _money(items,d,plan.adjustment,plan.unit=="hundredths")
        _validate_filter(header,p,plan.parent_filter,question)
        _validate_filter(items,d,plan.detail_filter,question)
        require(plan.parent_filter or plan.detail_filter or not _filtered(question),"ambiguous_adjustment")
        self.labels=[_label(p,plan.group),"单数",_label(p,plan.amount),
                     "扣减额" if plan.operation=="subtract" else "追加额",
                     "净额" if plan.operation=="subtract" else "合计"]

    def task(self):
        return dict(action="investigate",sources=self.sources)

    def compile(self,observed):
        def table(name):
            alias=name if name in observed else "nx_"+name
            require(alias in observed,"source_projection_changed")
            return quote(alias)
        def where(alias,test):
            if test is None:
                return ""
            return " WHERE "+alias+"."+quote(test.field)+" = '"+test.value.replace("'","''")+"'"
        def fresh(name):
            while name.casefold() in taken:
                name+="_"
            return quote(name)
        p=self.plan
        taken={k.casefold() for k in (*self.edge.left,*observed)}
        by_item=", ".join("d."+quote(k) for k in self.edge.left)
        grouping="p."+quote(p.group)
        gross="CAST(p."+quote(p.amount)+" AS DECIMAL(24,2))"
        delta="CAST(d."+quote(p.adjustment)+" AS DECIMAL(24,2))"
        if p.unit=="hundredths":
            delta+=" * 0.01"
        per_key=fresh("nx_per_document")
        total=fresh("nx_adjustment")
        join=" AND ".join("p."+quote(r)+" = c."+quote(l) for l,r in zip(
            self.edge.left,self.edge.right,strict=True))
        op="-" if p.operation=="subtract" else "+"
        applied=f"COALESCE(c.{total},0)"
        return (f"WITH {per_key} AS (SELECT {by_item}, SUM({delta}) AS {total} "
                f"FROM {table(p.detail)} AS d{where('d',p.detail_filter)} GROUP BY {by_item}) "
                f"SELECT {grouping} AS group_label, COUNT(*) AS documents, SUM({gross}) AS gross, "
                f"SUM({applied}) AS adjustments, SUM({gross} {op} {applied}) AS net "
                f"FROM {table(p.parent)} AS p LEFT JOIN {per_key} AS c ON {join}"
                f"{where('p',p.parent_filter)} GROUP BY {grouping} ORDER BY group_label")

    def verify(self,value):
        # Do not rely on SQL order, arithmetic or the presence of a row per group.
        p=self.plan
        header,items=(self.tables[name] for name in self.sources)
        selected={}
        for row in header.records:
            data=row["data"]
            key=tuple(data[k] for k in self.edge.right)
            if _matches(data,p.parent_filter):
                require(key not in selected,"duplicate_parent")
                selected[key]=[str(data[p.group]),int(Decimal(str(data[p.amount]))*100),0,0]
        for row in items.records:
            data=row["data"]
            key=tuple(data[k] for k in self.edge.left)
            if key in selected and _matches(data,p.detail_filter):
                selected[key][2]+=int(Decimal(str(data[p.adjustment]))*(1 if p.unit=="hundredths" else 100))
                selected[key][3]+=1
        groups=defaultdict(lambda:[0,0,0])
        for label,face,amount,_ in selected.values():
            groups[label][0]+=1
            groups[label][1]+=face
            groups[label][2]+=amount
        require(list(value["columns"])==self.roles and len(value["rows"])==len(groups),"headings_changed")
        seen=set()
        for label,n,gross,delta,net in value["rows"]:
            key=str(label)
            require(key in groups and key not in seen,"mismatched_group")
            seen.add(key)
            count,x,y=groups[key]
            require(Decimal(str(n))==count and Decimal(str(gross))*100==x and
                    Decimal(str(delta))*100==y and Decimal(str(net))*100==x+(-y if p.operation=="subtract" else y),
                    "mismatched_metric")
        return dict(input_rows=len(header.records),accepted=len(selected),groups=len(groups),
                    cells=len(groups)*len(self.roles),method="ledger_index",labels=self.labels,
                    base=p.parent,detail=p.detail,unit=p.unit,operation=p.operation,includes_zeros=True,
                    zero_detail=sum(not row[3] for row in selected.values()),
                    entries=sum(row[3] for row in selected.values()),keys=len(self.edge.left))
