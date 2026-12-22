"""Closed plans for the offline browser and host agents.

The input is a typed aggregate over registered columns. Clients cannot provide
a join expression, file path, SQL fragment, replacement heading or arbitrary function.
The compiled statement goes through the ordinary Nexus SQL checker and a second
group-by implementation over the original Python records.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import math
import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from ..algorithms.sql_checks import quote, require
from ..contracts import Contract, Name
from .catalog import route

Column = Annotated[str,StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}\.[A-Za-z][A-Za-z0-9_-]{0,63}$")]
LABELS={"count":"记录数","distinct":"去重数","sum":"合计","avg":"平均值","min":"最小值","max":"最大值"}


class Filter(Contract):
    field: Column
    op: Literal["eq","ne","ge","gt","lt","le"]
    value: Annotated[str, StringConstraints(min_length=1,max_length=128)] | int | float


class Measure(Contract):
    base: Name
    by: tuple[Column,...]=Field(default=(),max_length=3)
    function: Literal["count","distinct","sum","avg","min","max"]="count"
    field: Column | None=None
    filters: tuple[Filter,...]=Field(default=(),max_length=5)
    as_dataset: bool=False

    @model_validator(mode="after")
    def consistent(self):
        if (self.function=="count") != (self.field is None) or len(set(self.by))!=len(self.by):
            raise ValueError("invalid_metric")
        if self.field and self.field.split(".")[0]!=self.base:
            raise ValueError("measure_must_belong_to_base")
        if self.as_dataset and not self.by:
            raise ValueError("dataset_grain_required")
        return self


def _label(cfg, key):
    name,field=key.split(".")
    return cfg.sources[name].labels.get(field,field)


def _numeric(values):
    present=False
    for value in values:
        if value is None:
            continue
        if (isinstance(value,bool) or
            not re.fullmatch(r"-?(?:0|[1-9]\d{0,17})(?:\.\d{1,8})?",str(value),re.ASCII)):
            return False
        present=True
    return present


def quantitative(tables, name, field):
    table=tables[name]
    if table.fields[field].namespace:
        return False
    if table.fields[field].type in {"number","integer"}:
        return True
    return _numeric(r["data"][field] for r in table.records)


def dimension_fields(cfg,tables,base,edges):
    for name,src in cfg.sources.items():
        try:
            route(edges,base,[name])
        except ValueError:
            continue
        for col,kind in tables[name].fields.items():
            if col in src.primary or kind.namespace or kind.type not in {"text","boolean"}:
                continue
            vals={r["data"][col] for r in tables[name].records}
            if (1<len(vals)<=30 and (base!=name or len(vals)<len(tables[name].records))
                    and not quantitative(tables,name,col)):
                yield f"{name}.{col}"


def suggestions(cfg,tables,edges):
    """Construct questions from the current catalogue, never from saved results."""
    from .cohorts import suggestion
    options=[]
    for base in sorted(tables,key=lambda t:-len(tables[t].records)):
        src=cfg.sources[base]
        if not tables[base].records:
            continue
        if src.event_count:
            continue
        dims=list(dimension_fields(cfg,tables,base,edges))
        dims.sort(key=lambda col:(col.startswith(base+"."),-len(tables[col.split(".")[0]].records)))
        for dim in dims[:2]:
            label=_label(cfg,dim)
            title=src.label or base
            options.append(f"按{label}统计{title}条数")
            for field in src.columns:
                if field not in src.primary and quantitative(tables,base,field):
                    options.append(f"按{label}计算{title}的平均{_label(cfg,base+'.'+field)}")
                    break
        options.append(f"{src.label or base}有多少条记录")
    result=[]
    seen=set()
    for q in options:
        if len(q)>110 or q in seen:
            continue
        seen.add(q)
        try:
            command=understand(cfg,tables,q,edges)
        except ValueError:
            continue
        result.append((command,q))
    # Prefer distinct tasks and include a multi-hop example when present.
    result.sort(key=lambda pair:(not pair[0].by,-len(tables[pair[0].base].records),
                                 pair[0].function!="count"))
    unique=[]
    groups=set()
    for plan,q in result:
        signature=(plan.base,plan.function)
        if signature not in groups:
            groups.add(signature)
            unique.append(q)
    for e in sorted(edges,key=lambda link:-len(tables[link.parent].records)):
        if not e.usable or cfg.sources[e.parent].event_count:
            continue
        if not (e.many or cfg.sources[e.child].event_count):
            continue
        line=suggestion(cfg,e)
        if len(line)<=110:
            unique.insert(1,line)
            break
    from .coverage import example
    if pair:=example(cfg,edges):
        unique.insert(2,pair)
    return unique[:6]


def understand(cfg,tables,question,edges):
    """Recognize complete, small requests. Do not execute a partial interpretation."""
    from .population import named_count
    explicit=named_count(cfg,tables,question)
    if explicit is not None:
        return explicit
    text=re.sub(r"\s+","",question.strip().strip("。?？!！")).casefold()
    text=re.sub(r"^(?:请(?:帮我)?|帮我|想看|看下|看看)","",text)
    options={}
    def forms(*names):
        return {re.sub(r"\s+","",x).casefold() for x in names if x}
    def accept(command,*variants):
        if text in forms(*variants):
            options[command.model_dump_json()]=command
    for base,src in cfg.sources.items():
        titles=forms(src.label,base)
        prefixes=[("",())]
        for name,others in cfg.sources.items():
            for field in others.columns:
                for label in forms(others.labels.get(field),field):
                    if not label or label not in text:
                        continue
                    try:
                        route(edges,base,[name])
                    except ValueError:
                        continue
                    prefixes += [(f"按{label}",(f"{name}.{field}",)),(f"每个{label}",(f"{name}.{field}",))]
        for prefix,by in prefixes:
            for title in titles:
                if title not in text:
                    continue
                accept(Measure(base=base,by=by), *(f"{prefix}{verb}{title}{suffix}"
                         for verb in ("","统计","汇总","查看") for suffix in
                         ("条数","总条数","记录数","总数","有多少条","有几条","有多少条记录","有多少行","有几条记录","的记录数")))
                if not by:
                    accept(Measure(base=base),f"count{title}",f"howmanyrowsin{title}",f"统计{title}共多少条")
                for col in src.columns:
                    key=f"{base}.{col}"
                    for caption in forms(src.labels.get(col),col):
                        if caption not in text:
                            continue
                        for fn,words in {"avg":("平均","平均值"),"sum":("合计","总和"),"distinct":("去重数","不同值数量"),
                                         "min":("最小","最小值"),"max":("最大","最大值")}.items():
                            accept(Measure(base=base,by=by,field=key,function=fn),
                                   *(f"{prefix}{verb}{title}{sep}{expr}"
                                     for verb in ("","统计","计算","汇总") for sep in ("的","")
                                     for word in words for expr in (word+caption,caption+word,caption+"的"+word)))
    require(len(options)==1,"ambiguous_question" if options else "agent_needed")
    return next(iter(options.values()))


OPS={"eq":"=","ne":"<>","ge":">=","le":"<=","lt":"<","gt":">"}

class BoundMeasure:
    def __init__(self,cfg,tables,edges,plan: Measure):
        self.plan=plan
        self.cfg=cfg
        self.tables=tables
        require(plan.base in tables,"invalid_sources")
        refs=[*plan.by,*[f.field for f in plan.filters]]+([plan.field] if plan.field else [])
        for key in refs:
            name,field=key.split(".")
            require(name in tables and field in tables[name].fields,"invalid_binding")
        self.paths=[]
        self.edges=route(edges,plan.base,[key.split(".")[0] for key in refs],evidence=self.paths)
        self.sources=[plan.base,*[x.parent for x in self.edges]]
        self.aliases={k:f"t{i}" for i,k in enumerate(self.sources)}
        self.labels=[_label(cfg,c) for c in plan.by]+[LABELS[plan.function]+
                         ((" · "+_label(cfg,plan.field)) if plan.field else "")]
        self.headings=[f"dimension_{i+1}" for i in range(len(plan.by))]
        self.numeric=set()
        projection=cfg.sources[plan.base].event_count
        if projection and (plan.function!="sum" or plan.field!=plan.base+"."+projection.output):
            raise ValueError("projected_events")
        if plan.field and plan.function!="distinct":
            name,col=plan.field.split(".")
            require(col not in cfg.sources[name].primary and quantitative(tables,name,col),"not_a_measure")
            self.numeric.add(plan.field)
        for test in plan.filters:
            name,col=test.field.split(".")
            require(type(test.value) in {int,float,str} and "\0" not in str(test.value),"invalid_filter")
            if type(test.value) in (int,float):
                require(quantitative(tables,name,col) and _numeric([test.value]),"filter_type")
                self.numeric.add(test.field)
            else:
                require(tables[name].fields[col].type=="text" and test.op in ("eq","ne"),"filter_type")
        require(not any(t.field in self.numeric and type(t.value) is str for t in plan.filters),"filter_type")

    def task(self):
        if self.plan.as_dataset:
            return dict(action="build",sources=self.sources,columns=[*self.headings,"metric"],
                        grain=self.headings,required=["metric"])
        return dict(action="investigate" if len(self.sources)>1 else "query",sources=self.sources)

    def compile(self, observed):
        p=self.plan
        def source(n):
            name=n if n in observed else "nx_"+n
            require(name in observed,"source_projection_changed")
            return f"{quote(name)} AS {self.aliases[n]}"
        def expr(key,numeric=False):
            name,field=key.split(".")
            raw=self.aliases[name]+"."+quote(field)
            if numeric and self.tables[name].fields[field].type=="text":
                return f"CAST({raw} AS DECIMAL(30,8))"
            return raw
        def literal(v):
            return "'"+v.replace("'","''")+"'" if type(v) is str else str(v)
        field=expr(p.field,p.function!="distinct") if p.field else None
        measure=("COUNT(*)" if field is None else
                 f"COUNT(DISTINCT {field})" if p.function=="distinct" else f"{p.function.upper()}({field})")
        columns=[f"{expr(key)} AS {label}" for key,label in zip(p.by,self.headings,strict=True)]
        sql="SELECT "+", ".join(columns+[measure+" AS metric"])+" FROM "+source(p.base)
        for edge in self.edges:
            keys=[f"{expr(edge.child+'.'+a)} = {expr(edge.parent+'.'+b)}"
                  for a,b in zip(edge.left,edge.right,strict=True)]
            sql+=" LEFT JOIN "+source(edge.parent)+" ON "+" AND ".join(keys)
        if p.filters:
            sql+=" WHERE "+" AND ".join(f"{expr(t.field,t.field in self.numeric)} {OPS[t.op]} {literal(t.value)}"
                                         for t in p.filters)
        if columns:
            sql+=" GROUP BY "+", ".join(expr(c) for c in p.by)+" ORDER BY "+", ".join(self.headings)
        return sql

    def verify(self,value):
        """Reconstruct all groups with Python indexes. Never trust a rendered preview."""
        from operator import eq,ne,le,lt,ge,gt
        p=self.plan
        operator={"eq":eq,"ne":ne,"lt":lt,"le":le,"gt":gt,"ge":ge}
        indexes={e.parent:{tuple(r["data"][k] for k in e.right):r["data"]
                           for r in self.tables[e.parent].records} for e in self.edges}
        groups=defaultdict(list)
        if not p.by:
            groups[()]=[]
        accepted=0
        for record in self.tables[p.base].records:
            row={p.base:record["data"]}
            for e in self.edges:
                row[e.parent]=indexes[e.parent][tuple(row[e.child][k] for k in e.left)]
            def get(key):
                name,field=key.split(".")
                return row[name][field]
            def match(test):
                v=get(test.field)
                if v is None:
                    return False
                if test.field in self.numeric:
                    return operator[test.op](Decimal(str(v)),Decimal(str(test.value)))
                return operator[test.op](v,test.value)
            if all(match(t) for t in p.filters):
                accepted+=1
                k=tuple(get(c) for c in p.by)
                groups[k].append(get(p.field) if p.field else 1)
        require(list(value["columns"])==[*self.headings,"metric"],"headings_changed")
        require(len(value["rows"])==len(groups),"wrong_group_count")
        def normalized(k):
            return tuple(str(t) if type(t) is int and abs(t)>=2**53 else t for t in k)
        groups2={normalized(k):v for k,v in groups.items()}
        require(len(groups2)==len(groups),"group_collision")
        for *key,metric in value["rows"]:
            values=groups2.pop(tuple(key),None)
            require(values is not None,"unknown_group")
            vals=[v for v in values if v is not None]
            if p.function in ("count","distinct"):
                expected=len(vals) if p.function=="count" else len(set(vals))
            elif not vals:
                expected=None
            else:
                dec=[Decimal(str(v)) for v in vals]
                expected={"sum":sum,"avg":lambda a:sum(a)/len(a),"min":min,"max":max}[p.function](dec)
            if expected is None:
                require(metric is None,"unexpected_value")
            elif p.function=="avg" or type(metric) is float:
                require(metric is not None and math.isclose(float(expected),float(metric),rel_tol=1e-12,abs_tol=1e-12),
                        "mismatched_metric")
            else:
                require(metric is not None and Decimal(str(metric))==expected,"mismatched_metric")
        require(not groups2,"missing_group")
        extra={}
        if len(p.filters)==1 and p.filters[0].op=="eq":
            item=p.filters[0]
            name,key=item.field.split(".")
            extra["population_filter"]=dict(source=name,field=key,label=_label(self.cfg,item.field),
                                            operator="eq",value=item.value)
        return dict(accepted=accepted,input_rows=len(self.tables[p.base].records),groups=len(groups),function=p.function,
                    base=p.base,dimensions=list(p.by),filter_fields=[c.field for c in p.filters],
                    cells=len(groups)*(len(p.by)+1),method="python_index",labels=self.labels,
                    **extra,**({"paths":self.paths} if self.paths else {}))
