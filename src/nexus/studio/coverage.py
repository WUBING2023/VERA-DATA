"""Coverage of two independent detail streams at a common parent grain.

A visit with three tests and two follow-ups contributes one visit, three
tests and two follow-ups. The same invariant applies to shipment lines and
claims, or jobs with labor and part records. No direct detail × detail join.
"""
from __future__ import annotations

from collections import Counter,defaultdict
import re

from ..algorithms.sql_checks import quote,require
from ..contracts import Contract,Name
from .catalog import links
from .metrics import Column
from .population import needs_calendar
from .parent_scope import parent_selection


class Coverage(Contract):
    parent: Name
    first: Name
    second: Name
    by: Column|None=None


def _title(cfg,source):
    return cfg.sources[source].label or source


def _mentions(text,spec,alias):
    labels=[alias]
    if spec.label:
        labels.append(spec.label)
    return min((text.casefold().find(l.casefold()) for l in labels if l.casefold() in text.casefold()),default=-1)


def wants_two(text):
    return bool(re.search(r"两(?:项|者|类|种|边|份)(?:都|均|全)(?:有|无|没有)|两类记录覆盖|"
                         r"\bboth\b.{0,100}\bneither\b|\bneither\b.{0,100}\bboth\b",text,re.I))


def _eligible(cfg,edges):
    groups=defaultdict(list)
    for edge in edges:
        if (edge.usable and not cfg.sources[edge.child].event_count
                and not cfg.sources[edge.parent].event_count):
            groups[edge.parent].append(edge.child)
    return groups


def example(cfg,edges):
    for parent,children in _eligible(cfg,edges).items():
        if len(children)>=2:
            a,b=children[:2]
            titles=[_title(cfg,k) for k in (parent,a,b)]
            if len(set(titles))!=3:
                continue
            text=f"{titles[0]}中，{titles[1]}和{titles[2]}两者都有、两者都没有的各有多少？"
            if len(text)<100:
                return text
    return None


def _group(cfg,edges,p,text):
    candidates=set()
    covered=set()
    sources={p}|{e.parent for e in edges if e.child==p and e.usable}
    for name in sources:
        src=cfg.sources[name]
        for key in src.columns:
            for caption in {src.labels.get(key,key),key}:
                if not caption:
                    continue
                for match in re.finditer(r"(?:按(?:照)?|各个?|每个|(?:\bby|\bper|\bfor each)\s+)[「“'\" ]*"
                                         +re.escape(caption)+r"(?![a-z0-9_]|编码|代码|编号|、|和|及|与)",text,re.I):
                    candidates.add(f"{name}.{key}")
                    covered.add(match.start())
    require(len(candidates)<=1,"ambiguous_population")
    markers=re.finditer(r"按(?!照?(?:这个|此|以下)?顺序)|每个|各个|"
                        r"各(?!自|有|为|占|多少|是)(?=[\u3400-\u9fff]{1,7}(?:的|分别|统计))|"
                        r"\b(?:by|for each|per)\b",text,re.I)
    require(all(m.start() in covered for m in markers),"unverified_dimension")
    return next(iter(candidates),None)


def identify(cfg,edges,text):
    candidates=[]
    for parent,children in _eligible(cfg,edges).items():
        if _mentions(text,cfg.sources[parent],parent)<0:
            continue
        matched=sorted((pos,name) for name in children if (pos:=_mentions(text,cfg.sources[name],name))>=0)
        if len(matched)!=2 or matched[0][0]==matched[1][0]:
            continue
        candidates.append(Coverage(parent=parent,first=matched[0][1],second=matched[1][1],
                                   by=_group(cfg,edges,parent,text)))
    require(len(candidates)==1,"ambiguous_population")
    return candidates[0]


def _key(row,fields):
    return tuple(row["data"][name] for name in fields)


class BoundCoverage:
    def __init__(self,cfg,tables,question,plan):
        self.plan=plan
        self.tables=tables
        self.sources=[plan.parent,plan.first,plan.second]
        require(len(set(self.sources))==3 and set(self.sources)<=set(tables),"invalid_sources")
        require(not needs_calendar(question) and not re.search(
            r"截至|起算|\d+\s*(?:天|月|周|小时|分钟)|\d{4}[-年/]|首次|最近|\b(?:since|before|after|during|latest)\b",
            question,re.I),"event_window_not_registered")
        require(wants_two(question) and not re.search(
            r"筛选|多于|不少于|至少[两二2-9]|大于|少于|"
            r"金额|平均|成功|已完成|率[、，。？]|[<>≥≤]|\b(?:completed|average|rate|at least [2-9])\b",
            question,re.I),"unsupported_coverage")
        edges=links(cfg,tables)
        expected=identify(cfg,edges,question)
        require(plan==expected,"coverage_roles")
        def relation(child,parent):
            matches=[e for e in edges if e.child==child and e.parent==parent]
            require(len(matches)==1 and matches[0].usable,"relationship_incomplete")
            return matches[0]
        self.first=relation(plan.first,plan.parent)
        self.second=relation(plan.second,plan.parent)
        self.dictionary=None
        self.roles=["documents","with_first","with_second","with_both","with_neither","first_rows","second_rows"]
        a,b=(_title(cfg,name) for name in self.sources[1:])
        self.labels=[_title(cfg,plan.parent)+"总数","有"+a,"有"+b,"两者都有","两者都没有",a+"条数",b+"条数"]
        if plan.by:
            table,self.field=plan.by.split(".")
            require(table not in {plan.first,plan.second} and self.field in cfg.sources[table].columns,
                    "unverified_dimension")
            values=[row["data"][self.field] for row in tables[table].records]
            require(all(v is not None and str(v).strip() for v in values),"display_collision")
            if table!=plan.parent:
                self.dictionary=relation(plan.parent,table)
                self.sources.append(table)
                require(len(set(values))==len(values),"display_collision")
            self.roles.insert(0,"bucket")
            self.labels.insert(0,cfg.sources[table].labels.get(self.field,self.field))
        self.scope=parent_selection(cfg,tables,edges,question,plan.parent,[plan.first,plan.second],
                                    by=plan.by,strict=True)
        if self.scope and self.scope.source not in self.sources:
            self.sources.append(self.scope.source)

    def task(self):
        return dict(action="investigate",sources=self.sources)

    def compile(self,observed):
        def table(name):
            key=name if name in observed else "nx_"+name
            require(key in observed,"source_projection_changed")
            return quote(key)
        def join(left,lcols,right,rcols):
            return " AND ".join(f"{left}.{quote(l)} = {right}.{quote(r)}"
                                for l,r in zip(lcols,rcols,strict=True))
        def fresh(word,fields):
            taken={s.casefold() for s in (*fields,*observed)}
            while word.casefold() in taken:
                word+="_"
            return quote(word)
        ctes,joins,tests,counts=[],[],[],[]
        for side,e in (("a",self.first),("b",self.second)):
            group=", ".join("d."+quote(c) for c in e.left)
            table_name=fresh("nx_group_"+side,())
            amount=fresh("nx_quantity",e.left)
            ctes.append(f"{table_name} AS (SELECT {group}, COUNT(*) AS {amount} "
                        f"FROM {table(e.child)} AS d GROUP BY {group})")
            joins.append(f"LEFT JOIN {table_name} AS {side} ON "+join("p",e.right,side,e.left))
            tests.append(f"{side}.{amount}")
            counts.append(f"COALESCE(SUM({side}.{amount}),0)")
        x,y=tests
        values=["COUNT(*)",f"COUNT({x})",f"COUNT({y})",
                f"COUNT(*) FILTER (WHERE {x} IS NOT NULL AND {y} IS NOT NULL)",
                f"COUNT(*) FILTER (WHERE {x} IS NULL AND {y} IS NULL)",*counts]
        suffix=""
        if self.plan.by:
            if self.dictionary:
                dim=self.dictionary
                joins.append(f"LEFT JOIN {table(dim.parent)} AS k ON "+join("p",dim.left,"k",dim.right))
            bucket=("k." if self.dictionary else "p.")+quote(self.field)
            values.insert(0,bucket)
            suffix=f" GROUP BY {bucket} ORDER BY {bucket}"
        columns=", ".join(f"{v} AS {k}" for v,k in zip(values,self.roles,strict=True))
        extra,where=self.scope.sql(table) if self.scope else ("","")
        return ("WITH "+", ".join(ctes)+f" SELECT {columns} FROM {table(self.plan.parent)} AS p "+
                " ".join(joins)+extra+where+suffix)

    def verify(self,value):
        tables=self.tables
        def counts(edge):
            return Counter(_key(row,edge.left) for row in tables[edge.child].records)
        first,second=counts(self.first),counts(self.second)
        if self.dictionary:
            dim=self.dictionary
            lookup={_key(row,dim.right):str(row["data"][self.field]) for row in tables[dim.parent].records}
        groups=defaultdict(lambda:[0]*7)
        parents=tables[self.plan.parent].records
        for row in parents:
            if self.scope and not self.scope.includes(row):
                continue
            key=_key(row,self.first.right)
            n,m=first[key],second[key]
            group=None
            if self.dictionary:
                group=lookup[_key(row,self.dictionary.left)]
            elif self.plan.by:
                group=str(row["data"][self.field])
            contribution=[1,int(n>0),int(m>0),int(bool(n and m)),int(not(n or m)),n,m]
            for i,v in enumerate(contribution):
                groups[group][i]+=v
        require(groups,"unbound_population")
        require(list(value["columns"])==self.roles and len(value["rows"])==len(groups),"headings_changed")
        checked=set()
        for row in value["rows"]:
            label=str(row[0]) if self.plan.by else None
            values=row[1:] if self.plan.by else row
            require(label in groups and label not in checked and
                    all(str(v)==str(exp) for v,exp in zip(values,groups[label],strict=True)),"mismatched_metric")
            checked.add(label)
        accepted=sum(g[0] for g in groups.values())
        return dict(input_rows=len(parents),accepted=accepted,groups=len(groups),cells=len(groups)*len(self.roles),
                    labels=self.labels,method="paired_population_index",base=self.plan.parent,details=self.sources[1:3],
                    includes_zeros=True,detail_rows=[sum(g[i] for g in groups.values()) for i in (-2,-1)],
                    **({"population_filter":self.scope.proof()} if self.scope else {}))
