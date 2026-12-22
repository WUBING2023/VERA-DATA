"""Bind literal scoped count requests before executing any proposed plan.

This grammar accepts only a single, positive, explicitly named population,
an exact recorded category, and optional labelled dimensions. It never maps
a synonym to a status, uses a count as evidence for intent, or turns a
partial parse into a computation. Declarations and keys remain necessary.
"""
from __future__ import annotations

import re

from ..algorithms.sql_checks import require
from .catalog import links, route


def needs_calendar(text):
    # A relative interval has no reliable anchor in a static category filter.
    return bool(re.search(
        r"(?:近|过去|未来|最近|前)\s*[零一二三四五六七八九十两\d]*\s*(?:小时|分钟|天|周|个月|季度|年)"
        r"|(?:本|这|上|下)(?:一|个|一个)?(?:周|月|季度|年度)|昨天|今天|今年|去年|昨日"
        r"|\b(?:last|this|next|previous|past)\s+(?:\d+\s+)?(?:quarter|week|day|hour|month|year)s?\b",text,re.I))


def _aliases(spec,name):
    title=spec.label or name
    # A business object can be named with or without a table suffix. Keep
    # all collisions visible; a shared stem does not establish equivalence.
    for form in (title,re.sub(r"(?:登记表|明细表|清单表|记录表|登记|台账|日志|记录|流水|明细|清单|表)$","",title)):
        if len(form)>=2:
            yield form


def _parse(text):
    text=re.sub(r"\s+","",text.strip().rstrip("。!！?？"))
    if len(text)>160:
        return None
    head=r"(?:请(?:帮我)?|帮我|我想|请问)?(?:统计(?:一下)?|数一下|看看|计算|查询|列出|告诉我|查一下|汇总)?"
    metric=(r"""[「“‘"']?(?P<value>[\w-]{2,24})[」”’"']?"""
            r"的(?P<entity>[\w-]{2,32}?)(?:的)?(?:记录条数|记录数|次数|总条数|条数|行数|总数|数量|数)")
    group=r"(?:按|按照|以)(?P<dims>[^。！？；，,]{2,80}?)(?:进行)?(?:分组|分别统计|统计|汇总|分别列出)"
    # The order is dictated by the user's list; it is not sorted by source.
    ordered=r"(?:[。；，,](?:这|将这|把这)?[一二三两123]列(?:按顺序|依次)?(?:放在|显示在)(?:次数|数量|计数|结果)(?:前面|前))?"
    for pattern in (head+group+"[，,]?"+metric,head+metric+"(?:[，,。；]"+group+ordered+")?"):
        m=re.fullmatch(pattern,text)
        if not m:continue
        value,entity,dims=m.group("value","entity","dims")
        return value,entity,tuple(re.split(r"[、和与]",dims)) if dims else ()
    return None


def named_count(cfg,tables,question):
    """Use only a declared unique base key, a unique state and reachable fields."""
    from .metrics import Measure, Filter
    parsed=_parse(question)
    if parsed is None:
        return None
    value,entity,labels=parsed
    names={n for n,spec in cfg.sources.items() if entity in _aliases(spec,n)}
    if not names:
        return None
    require(not re.search(r"^(?:排除|剔除|除了|不含|不要|别算|无需)|(?:以及|或者|或|且|以上|之前|之后)",value),
            "ambiguous_population")
    require(len(names)==1,"ambiguous_population")
    base,=names
    source=cfg.sources[base]
    require(source.primary and not source.event_count,"ambiguous_population")
    categories=[]
    for field,declared in source.columns.items():
        if declared or field in source.primary or tables[base].fields[field].type!="text":
            continue
        title=source.labels.get(field,field)
        if not re.search(r"(?:状态|结果|标记|类别|类型|阶段|标志|status|state|stage|outcome|category)$",title,re.I):
            continue
        options={row["data"][field] for row in tables[base].records}
        if 1<=len(options)<=64 and value in options:
            categories.append(f"{base}.{field}")
    edges=links(cfg,tables)
    if not categories:
        # A named dimension can appear as a qualifier rather than a group,
        # including when its label lives on a separate verified directory.
        from .parent_scope import parent_selection
        try:
            selected=parent_selection(cfg,tables,edges,value+"的"+(source.label or base),base,[],strict=True)
        except ValueError:
            selected=None
        require(selected is not None,"ambiguous_population")
        categories=[f"{selected.source}.{selected.field}"]
        value=selected.value
    require(len(categories)==1,"ambiguous_population")
    by=[]
    require(len(labels)<=3,"ambiguous_population")
    for label in labels:
        matches=[]
        for name,other in cfg.sources.items():
            for field in other.columns:
                if other.labels.get(field,field)!=label:
                    continue
                # A same-named field at a second source needs a decision.
                matches.append((name,field))
        require(len(matches)==1,"ambiguous_population")
        name,field=matches[0]
        route(edges,base,[name])
        by.append(f"{name}.{field}")
    require(len(set(by))==len(by),"ambiguous_population")
    return Measure(base=base,by=by,filters=[Filter(field=categories[0],op="eq",value=value)])


def align(cfg,tables,question,plan):
    require(not needs_calendar(question),"event_window_not_registered")
    expected=named_count(cfg,tables,question)
    if expected is None:
        return plan,[]
    # Never remove or reinterpret an extra restriction. In particular,
    # do not replace an exclusion, changed date range or distinct measure.
    require(plan.function=="count" and (not plan.filters or plan.filters==expected.filters)
            and set(plan.by)==set(expected.by),"measurement_conflict")
    if plan.base!=expected.base:
        require(plan.base in cfg.sources,"invalid_sources")
        # Only a key-preserving lookup or its inverse can justify switching
        # grain. Do not wander to a disconnected, similarly named source.
        edges=links(cfg,tables)
        if any(e.parent==expected.base and e.child==plan.base for e in edges):
            route(edges,plan.base,[expected.base])
        elif any(e.parent==plan.base and e.child==expected.base for e in edges):
            route(edges,expected.base,[plan.base])
        else:
            raise ValueError("measurement_conflict")
    expected=expected.model_copy(update={"as_dataset":plan.as_dataset})
    if plan==expected:
        return plan,[]
    return expected,[dict(operation="align_named_population",before=plan.base,after=expected.base,
        filter_field=expected.filters[0].field,filter_added=not bool(plan.filters),ordered_by=list(expected.by),
        basis="literal_object_category_and_granted_key")]
