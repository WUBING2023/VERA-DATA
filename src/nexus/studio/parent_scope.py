"""Keep a named population attached to a coverage calculation.

A model may choose the operation, never the population. Bind a single, exact
positive parent category or a label from a directly verified dictionary.
Do not infer membership from a partially recognised expression or from the
number of rows surviving a join.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from ..algorithms.sql_checks import quote, require
from .catalog import Link


def _key(row,fields):
    return tuple(row["data"][k] for k in fields)


@dataclass(frozen=True)
class Selection:
    source: str
    field: str
    label: str
    value: str
    edge: Link|None
    keys: frozenset

    def sql(self,table):
        alias="p" if self.edge is None else "scope_dim"
        joins=""
        if self.edge is not None:
            match=" AND ".join("p."+quote(l)+" = "+alias+"."+quote(r)
                               for l,r in zip(self.edge.left,self.edge.right,strict=True))
            joins=" JOIN "+table(self.source)+" AS "+alias+" ON "+match
        # The literal was found verbatim in a registered text field, matched a
        # bounded category grammar, and is never a SQL expression.
        return joins," WHERE "+alias+"."+quote(self.field)+" = '"+self.value.replace("'","''")+"'"

    def includes(self,row):
        if not self.edge:
            return row["data"][self.field]==self.value
        return _key(row,self.edge.left) in self.keys

    def proof(self):
        return dict(source=self.source,field=self.field,label=self.label,value=self.value,operator="eq")


def _fields(cfg,tables,sources):
    for name in sources:
        src=cfg.sources[name]
        for key,role in src.columns.items():
            if role or key in src.primary or tables[name].fields[key].type!="text":
                continue
            yield name,key,src.labels.get(key,key)


def _values(tables,name,key):
    # Bounded lookup; high-cardinality strings do not define a closed set.
    vals=set()
    for row in tables[name].records:
        v=row["data"][key]
        if isinstance(v,str) and re.fullmatch(r"[\w-]{2,48}",v) and not v.isdecimal():
            vals.add(v)
            if len(vals)>256:
                return set()
    return vals


def _labelled(label,value):
    return {label+op+value for op in ("为","是","等于","=")}|{value+label}


def mentioned(cfg,tables,names,text):
    """Only surface stated label/value pairs, never suggest a hidden category."""
    for name,key,label in _fields(cfg,tables,names):
        title=cfg.sources[name].label or name
        if label not in text and "的"+title not in text:
            continue
        for value in _values(tables,name,key):
            if value in text and any(x in text for x in _labelled(label,value)|{value+"的"+title}):
                yield name,key,value


def check_bound(cfg,tables,text,bound):
    """A literal category should not disappear in a supplied structured plan."""
    text=re.sub(r"[「」“”‘’'\"]","",text)
    for name,key,value in mentioned(cfg,tables,cfg.sources,text):
        require((name,key,value) in bound,"unbound_population")


def _ungroup(cfg,text,by):
    if not by:return text
    table,key=by.split(".")
    captions={cfg.sources[table].labels.get(key,key),key}
    for label in sorted(captions,key=len,reverse=True):
        text=re.sub(r"(?:按(?:照)?|各个?|每个)\s*[「“'\" ]*"+re.escape(label)+r"[」”'\" ]*", "",text)
    return text


def parent_selection(cfg,tables,edges,text,parent,details,*,by=None,strict=False):
    spec=cfg.sources[parent]
    # Negative, disjunctive and child-specific scopes require a separate
    # computation. "only once" specifies a grain, not a row predicate.
    text=re.sub(r"\bonly\s+(?:once|one time)\b|只(?:能)?(?:算|计|统计)(?:一|1)次","",text,flags=re.I)
    require(not re.search(
        r"不含|不包括|不要算|除去|除了|去掉|排除|剔除|不计|不等于|不是|以外|或者|仅当|为零以外|"
        r"\b(?:only|excluding|except|restricted to|limited to|where|other than)\b",text,re.I),
        "unbound_population")
    title=spec.label or parent
    m=re.search("|".join(map(re.escape,sorted({title,parent},key=len,reverse=True))),text,re.I)
    head,tail=(text[:m.start()],text[m.end():]) if m else ("",text)
    tail=_ungroup(cfg,tail,by)
    require(not re.search(r"只(?:取|用|计|看|算|统计|纳入|要|考虑|保留)|仅(?:限|统计|取|看|计|算|纳入)|限定|筛选|[=<>≥≤]",tail),
            "unbound_population")
    directories={e.parent:e for e in edges if e.child==parent and e.parent not in details and e.usable}
    eligible=[parent,*directories]
    require(not any(mentioned(cfg,tables,[*eligible,*details],tail)),"unbound_population")
    for name,field,label in _fields(cfg,tables,[*eligible,*details]):
        if re.search(re.escape(label)+r"(?:为|是|等于|属于|在|不为)",tail):
            raise ValueError("unbound_population")
        for value in _values(tables,name,field):
            if (value in tail and (value not in (cfg.sources[name].label or name))
                    and (strict or any(value+sep+(cfg.sources[n].label or n) in tail
                                       for n in details for sep in ("","的")))):
                raise ValueError("unbound_population")
    head=_ungroup(cfg,head,by)
    # Do not treat a free-form clause before a named object as decoration.
    # Free English text and single-stream event-window questions retain their
    # existing parser, with the explicit predicate checks above and below.
    if not re.search(r"[\u3400-\u9fff]",head):
        require(not any(mentioned(cfg,tables,eligible,head)),"unbound_population")
        return None
    head=re.sub(r"[\s，,、。；：:「」“”'\"!?？！]","",head)
    lead=r"(?:请问|请|帮我|我们|我想|想看|给我|查一下|看一下|看看|查询|核实|统计一下|统计|汇总|核对|计算|列出|显示|查看|分别|分组|了解|分析|回答|对比|对|的|先|把|在|从)"
    head=re.sub(r"^"+lead+r"+","",head)
    if head in {"","所有","所有的","全部","全部的","全部合计","合计","全量","全部范围"}:
        return None
    restricted=re.match(r"^(?:仅限|仅统计|仅看|只统计|只计算|只考虑|只保留|只看|只算|只计|仅|限定)",head)
    if restricted:
        head=head[restricted.end():]
    head=re.sub(r"(?:的|中|内|中的|统计|的统计|范围内的)$","",head)
    choices=[]
    for name,key,label in _fields(cfg,tables,eligible):
        for value in _values(tables,name,key):
            if head==value or head in _labelled(label,value):
                choices.append((name,key,label,value))
    if not choices and not restricted and not strict and not re.search(
            r"只计|仅|不含|[=]|为|属于",head):
        return None
    require(len(choices)==1,"unbound_population")
    name,key,label,value=choices[0]
    edge=directories.get(name)
    keys=frozenset(_key(row,edge.right) for row in tables[name].records if row["data"][key]==value) if edge else frozenset()
    return Selection(name,key,label,value,edge,keys)
