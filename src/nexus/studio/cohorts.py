"""Reconcile a population with zero, one or many events per registered key.

An event row need not be a person, a visit, or even an individual event:
the registration may already expose bounded per-key counts. This projection
is query independent and does not need a model or any reference answers.
"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
import re

from ..algorithms.sql_checks import quote, require
from ..contracts import Contract, Name
from ..harness.event_measures import prepare
from ..harness.event_windows import select
from .catalog import links
from .parent_scope import parent_selection


class Cohort(Contract):
    parent: Name
    detail: Name


def _roles(cfg,edge):
    p=cfg.sources[edge.parent]
    c=cfg.sources[edge.child]
    return p.label or edge.parent,c.label or edge.child


def suggestion(cfg,edge):
    parent,child=_roles(cfg,edge)
    return f"{parent}中有多少条没有{child}？"


def _exact_request(cfg,edge,question):
    """Require the missing-detail question and *all* trailing measures.

    The part before the entity must separately pass parent_selection.
    Do not discard the tail, for example "and net revenue by week".
    """
    from .population import _aliases
    spell=lambda s: re.sub(r"\s+","",s).rstrip("。！!？?").casefold()
    target=spell(question)
    title,events=map(spell,_roles(cfg,edge))
    if title not in target or events not in target:
        return False
    item_names={title,"记录","单据",*map(spell,_aliases(cfg.sources[edge.parent],edge.parent))}
    words="|".join(re.escape(word) for word in sorted(item_names,key=len,reverse=True) if word)
    parent_total=rf"(?:总(?:{words})数|(?:{words})(?:的)?总(?:条)?数|总数|总条数)"
    event_total=re.escape(events)+r"(?:的)?(?:总条数|总数|记录数|总记录数|条数)"
    ending=(r"(?:[，,。；;？?]?(?:同时|还要|并|也|另外|再)?(?:给出|列出|返回|显示|统计|提供|补充)?"
            +parent_total+r"(?:和|与|、|以及|及)"+event_total+r")?")
    pattern=(re.escape(title)+r"(?:中|里|当中)(?:一共|总共)?有多少[条笔张次单个份场项]?"
             r"(?:记录|单据)?(?:没有|未出现|没发生过)(?:对应的?)?"+re.escape(events)+ending+r"\Z")
    return bool(re.search(pattern,target))


def detect(cfg,tables,question,edges):
    """Closed forms only. A loose phrase must never erase an exclusion."""
    candidates=[]
    for edge in edges:
        if cfg.sources[edge.parent].event_count:
            continue
        if _exact_request(cfg,edge,question):
            candidates.append(Cohort(parent=edge.parent,detail=edge.child))
    if len(candidates)>1:
        raise ValueError("ambiguous_question")
    return candidates[0] if candidates else None


class BoundCohort:
    def __init__(self,cfg,tables,question,plan):
        from .population import needs_calendar
        self.plan=plan
        self.sources=[plan.parent,plan.detail]
        require(plan.parent!=plan.detail and set(self.sources)<=set(tables),"invalid_sources")
        self.cfg,self.tables,self.window=select(cfg,tables,question)
        if self.window:
            require(self.window["source"]==plan.detail,"event_window_not_applied")
        elif needs_calendar(question) or re.search(r"\d+\s*(?:小时|分钟|天|周|月|days?|hours?|minutes?)|首次",question,re.I):
            raise ValueError("event_window_not_registered")
        require(not re.search(r"排除|剔除|筛选|分组|每个|至少|多于|[<>\u2265\u2264]|\b(?:excluding|only|per|grouped)\b",question,re.I),
                "unsupported_operation")
        edges=links(self.cfg,self.tables)
        valid=[e for e in edges if e.child==plan.detail and e.parent==plan.parent]
        require(len(valid)==1,"missing_path")
        self.edge=valid[0]
        require(self.edge.usable,"relationship_incomplete")
        self.scope=parent_selection(self.cfg,self.tables,edges,question,plan.parent,[plan.detail],
                                    strict=not self.window and _exact_request(self.cfg,self.edge,question))
        if self.scope:
            require(not self.window,"unbound_population")
            if self.scope.source not in self.sources:
                self.sources.append(self.scope.source)
        parent=self.cfg.sources[plan.parent]
        detail=self.cfg.sources[plan.detail]
        require(not parent.event_count,"unsupported_operation")
        self.field=detail.event_count.output if detail.event_count else None
        unit,child=_roles(self.cfg,self.edge)
        labels=[unit+"总数","没有"+child+"的"+unit+"数",child+"总数"]
        self.roles=["parents","parents_without_events","events"]
        if self.window:
            pair={k:self.tables[k] for k in self.sources}
            measures=prepare(self.cfg,pair,question,self.window)
            if measures:
                labels=list(measures.titles)
                self.roles=list(measures.roles)
        self.labels=labels

    def task(self):
        return dict(action="investigate",sources=self.sources)

    def compile(self,observed):
        def alias(name):
            table=name if name in observed else "nx_"+name
            require(table in observed,"source_projection_changed")
            return quote(table)
        base,detail=map(alias,self.sources[:2])
        groups=", ".join("d."+quote(k) for k in self.edge.left)
        agg="SUM(d."+quote(self.field)+")" if self.field else "COUNT(*)"
        if self.field:
            require(self.field not in self.edge.left,"source_projection_changed")
        taken={name.casefold() for name in (*self.edge.left,*observed)}
        def fresh(k):
            while k.casefold() in taken:
                k+="_"
            return quote(k)
        volume=fresh("nx_events")
        grouped=fresh("nx_per_parent")
        join=" AND ".join("p."+quote(pk)+" = c."+quote(fk)
                           for pk,fk in zip(self.edge.right,self.edge.left,strict=True))
        metrics={"parents":"COUNT(*)",
                 "parents_without_events":f"COUNT(*) FILTER (WHERE c.{volume} IS NULL)",
                 "events":f"COALESCE(SUM(c.{volume}),0)"}
        out=", ".join(f"{metrics[k]} AS {k}" for k in self.roles)
        extra,where=self.scope.sql(alias) if self.scope else ("","")
        return (f"WITH {grouped} AS (SELECT {groups}, {agg} AS {volume} FROM {detail} AS d GROUP BY {groups}) "
                f"SELECT {out} FROM {base} AS p LEFT JOIN {grouped} AS c ON {join}"+extra+where)

    def verify(self,value):
        e=self.edge
        ids={tuple(row["data"][k] for k in e.right) for row in self.tables[e.parent].records}
        counts=Counter()
        for row in self.tables[e.child].records:
            key=tuple(row["data"][k] for k in e.left)
            n=row["data"][self.field] if self.field else 1
            require(key in ids and type(n) is int and n>0,"invalid_projection")
            counts[key]+=n
        accepted=ids
        if self.scope:
            accepted={tuple(row["data"][k] for k in e.right) for row in self.tables[e.parent].records
                      if self.scope.includes(row)}
            require(accepted,"unbound_population")
        result=dict(parents=len(accepted),parents_without_events=len(accepted-counts.keys()),
                    events=sum(counts[k] for k in accepted))
        require(value["columns"] and list(value["columns"])==self.roles and len(value["rows"])==1,
                "headings_changed")
        require(all(Decimal(str(x))==result[k] for k,x in zip(self.roles,value["rows"][0],strict=True)),
                "mismatched_metric")
        return dict(input_rows=len(ids),accepted=len(accepted),groups=1,cells=len(self.roles),method="population_index",
                    labels=self.labels,base=e.parent,detail=e.child,includes_zeros=True,
                    **({"population_filter":self.scope.proof()} if self.scope else {}))
