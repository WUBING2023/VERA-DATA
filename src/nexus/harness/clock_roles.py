"""Ask a bounded, task-local question when two opaque dates change period membership."""
from datetime import date
import re

from ..store import digest

_NAME = r"[a-zA-Z][a-zA-Z0-9_-]{0,63}"
_PERIOD = re.compile(r"(?<!\d)((?:19|20)\d\d)\s*年\s*(?:(1[0-2]|0?[1-9])\s*月|"
                     r"第?\s*([一二三四1-4])\s*季度|([上下])半年)?")
_ROLE = re.compile(r"(?:按(?:照)?|根据|依据|以|基于)\s*([\u4e00-\u9fff]{1,9}?(?:日期|时间|日))")
_OPAQUE = re.compile(r"(?:[a-z]{1,2}|col|column|field|date|day|time|stamp)_?\d{1,4}",re.I)


def _window(request):
    """Limit automatic questions to one unambiguous full year, half, quarter, or month."""
    matches=list(_PERIOD.finditer(request))
    if len(matches)!=1:
        return None
    found=matches[0]
    if re.match(r"\s*(?:[0-9]|到|至|[-~—]|以前|以后|之前|之后|以来|和\d|、\d)",request[found.end():]):
        return None
    year,month,quarter,half=found.groups()
    if month:
        first,size=int(month),1
    elif quarter:
        first=1+3*("一二三四".find(quarter) if not quarter.isdigit() else int(quarter)-1)
        size=3
    elif half:
        first,size=(1 if half=="上" else 7),6
    else:
        first,size=1,12
    start=f"{year}-{first:02}-01"
    end=f"{year}-{first+size:02}-01" if first+size<=12 else f"{int(year)+1}-01-01"
    return start,end


def _role(request):
    roles=set()
    for m in _ROLE.finditer(request):
        if (re.match(r"\s*(?:判断|排序|升序|降序|分组|汇总|取最|选最|最[早晚新]|倒序|正序|和|与|、)",request[m.end():])
                or re.search(r"(?:最[早晚新后]|首笔|排序|升序|降序|分组|汇总)[^。；;，,]{0,24}$",request[:m.start()])):
            continue
        roles.add(m[1])
    return next(iter(roles)) if len(roles)==1 else None


def _dates(table):
    result={}
    for field,meta in table.fields.items():
        if not _OPAQUE.fullmatch(field) or meta.namespace:
            continue
        values=[r["data"].get(field) for r in table.records]
        real={x for x in values if x is not None}
        if len(real)<2:
            continue
        try:
            if all(isinstance(x,str) and len(x)==10 and date.fromisoformat(x).isoformat()==x for x in real):
                result[field]=values
        except ValueError:
            continue
    return result


def date_choice(workspace,tables,request,scope,answer=None):
    """Return a checkable clock, a question or None. Never infer a role from date order.

    A browser answer must correspond to these same authorized records, aliases and
    request. An explicit in-request definition only applies to that invocation.
    """
    role,window=_role(request),_window(request)
    if not role or not window:
        return None
    start,end=window
    competing=[]
    for source,table in tables.items():
        dates=_dates(table)
        if len(dates)<2:
            continue
        changed=sum(len({bool(day and start<=day<end) for day in row})>1
                    for row in zip(*dates.values(),strict=True))
        if changed or (re.search("生效|有效期|当天有效",request) and
                       any(len(set(row))>1 for row in zip(*dates.values(),strict=True))):
            competing.append((source,sorted(dates),changed))
    if not competing:
        return None
    if len(competing)>1:
        raise ValueError('calendar_choice_conflict')
    source,fields,changed=competing[0]
    labels=workspace.sources[source].labels
    registered=[(t,k) for t in tables for k,v in workspace.sources[t].labels.items() if v.strip()==role]
    if registered and len(registered)==1 and registered[0][0]!=source:
        return None
    explicit=[]
    # Only complete declarative clauses. A question, a negation or a qualified
    # exception is not a choice. A bare alias must have a unique owner.
    reference=rf"(?:({_NAME})\.)?({_NAME})"
    business=re.escape(role)
    for clause in re.split(r"[。；;\n]",request):
        heading=r"(?:本次\s*)?"
        match=(re.fullmatch(heading+business+r"\s*(?:是|用|采用|按|就是)\s*"+reference,clause.strip())
               or re.fullmatch(heading+reference+r"\s*(?:是|就是|表示|代表)\s*"+business,clause.strip()))
        if match:
            owner,key=match.groups()
            if not owner and sum(key in v.fields for v in tables.values())!=1:
                raise ValueError("calendar_choice_conflict")
            explicit.append((owner or source,key))
    if explicit and re.search("例外|不确定|不清楚|可能|不一定|不知道|不同情况|有时|仅适用|只适用|除外",request):
        raise ValueError("calendar_choice_conflict")
    if not registered and not explicit and not answer and all(labels.get(k,"").strip() for k in fields):
        return None
    token=digest([scope,request,source,fields,
                  {t:digest(v.model_dump(mode="json")) for t,v in tables.items()},
                  {t:workspace.sources[t].labels for t in tables}])
    event=dict(role=role,source=source,fields=fields,window=list(window),changed=changed,revision=token)
    if answer:
        if answer.revision!=token or answer.field not in fields:
            raise ValueError("calendar_context_changed")
        explicit.append((source,answer.field))
    choices=set(registered+explicit)
    if choices:
        target,field=next(iter(choices))
        if (len(choices)!=1 or target!=source or field not in fields or
                labels.get(field,"").strip() not in ("",role)):
            raise ValueError("calendar_choice_conflict")
        return dict(event,field=field,basis="registered" if registered else "this_request")
    options=[k for k in fields if not labels.get(k,"").strip()]
    if not options:
        return None
    title=workspace.sources[source].label or source
    impact=(f"还没考虑其他条件时，有 {changed} 条记录按一个日期会算进去，按另一个日期会被排除。" if changed and len(fields)==2 else
            f"还没考虑其他条件时，有 {changed} 条记录会因为日期选择而进出统计范围。" if changed else
            "选不同的日期可能会用到不同的生效规则。")
    context=""
    if len(options)==2:
        first,second=options
        dates=_dates(tables[source])
        pairs=[(x,y) for x,y in zip(dates[first],dates[second],strict=True) if x and y]
        earlier=sum(x<y for x,y in pairs)
        later=sum(x>y for x,y in pairs)
        if pairs:
            context=(f"两列都有日期的记录中，{earlier} 条是 {first} 较早，{later} 条是 {second} 较早，"
                     f"{len(pairs)-earlier-later} 条是同一天。")
    return dict(event,options=options,
                replies=[f"本次{role}用 {source}.{k}。" for k in options],
                question=f"「{title}」里的哪一列是“{role}”？",context=context,impact=impact,
                guidance="只用于本次计算。日期早晚无法证明业务含义，请按实际登记方式选择。")


def binding(choice,aliases,observed,prior):
    """Resolve the authorized alias again after preparing local typed views."""
    if not choice:
        return prior
    table=aliases[choice["source"]]
    requested=[table,choice["field"]]
    if prior and prior["requested"]!=requested:
        raise ValueError("calendar_choice_conflict")
    roles=list(prior["roles"]) if prior else []
    for name in choice["fields"]:
        if name not in observed[table]["columns"]:
            raise ValueError("calendar_context_changed")
        typed="parsed_"+name
        info=[table,name,typed if typed in observed[table]["columns"] else None]
        if info not in roles:
            roles.append(info)
    return dict(requested=requested,roles=roles,require_window=True,window=choice["window"])


def typed_window(sql,policy,catalog):
    """Align the selected ISO field with DATE literals, without changing its scope or endpoints."""
    from sqlglot import exp,parse_one
    from sqlglot.optimizer.scope import traverse_scope
    table,name=policy["requested"]
    if catalog[table]["columns"].get(name)!="VARCHAR":
        return sql
    tree=parse_one(sql,read="duckdb")
    changed=False
    for scope in traverse_scope(tree):
        where=scope.expression.args.get("where")
        if not where:
            continue
        for field in list(where.find_all(exp.Column)):
            if field.name.casefold()!=name.casefold() or field.find_ancestor(exp.Select) is not scope.expression:
                continue
            candidates=[t for alias,(_,t) in scope.selected_sources.items()
                        if not field.table or alias.casefold()==field.table.casefold()]
            if len(candidates)!=1 or not isinstance(candidates[0],exp.Table) or candidates[0].name.casefold()!=table.casefold():
                continue
            cmp=field.parent
            if not isinstance(cmp,(exp.LT,exp.LTE,exp.GT,exp.GTE,exp.EQ)):
                continue
            other=cmp.expression if cmp.this is field else cmp.this
            if (isinstance(other,exp.Cast) and other.to.is_type("date")
                    and isinstance(other.this,exp.Literal) and other.this.is_string):
                field.replace(exp.cast(field.copy(),"DATE"))
                changed=True
    return tree.sql(dialect="duckdb",comments=False) if changed else sql


def window_probe(sql,policy):
    """Extract a separate filter over one approved column; caller reparses and guards it.

    Unsupported expressions go back to planning. The probe only counts symmetric
    differences in source membership. It never executes unchecked model text.
    """
    from sqlglot import exp, parse_one
    from sqlglot.optimizer.scope import traverse_scope
    from ..algorithms.sql_checks import quote
    table,field=policy["requested"]
    columns={c.casefold() for t,f,typed in policy["roles"] if (t,f)==(table,field)
             for c in (f,typed) if c}
    def conjuncts(term):
        term=term.unnest()
        if isinstance(term,exp.And):
            yield from conjuncts(term.this)
            yield from conjuncts(term.expression)
        else:
            yield term
    references=[]
    for scope in traverse_scope(parse_one(sql,read="duckdb")):
        for alias,(_,source) in scope.selected_sources.items():
            if isinstance(source,exp.Table) and source.name.casefold()==table.casefold():
                references.append((scope,alias.casefold()))
    if len(references)!=1:
        return None
    scope,name=references[0]
    where=scope.expression.args.get("where")
    if not where:
        return None
    checks=[]
    for term in conjuncts(where.this):
        if term.find(exp.Query,exp.Subquery) is not None:
            continue
        local=term.copy()
        cols=list(local.find_all(exp.Column))
        if not cols or not all(c.name.casefold() in columns and
                (c.table.casefold()==name if c.table else len(scope.selected_sources)==1) for c in cols):
            continue
        for c in cols:
            c.set("table",None)
        checks.append("("+local.sql(dialect="duckdb",comments=False)+")")
    if not checks:
        return None
    start,end=policy["window"]
    day=f"CAST({quote(field)} AS DATE)"
    return (f"SELECT COUNT(*) AS disagreement FROM {quote(table)} WHERE "
            f"COALESCE(({' AND '.join(checks)}),FALSE) <> "
            f"COALESCE(({day}>=DATE '{start}' AND {day}<DATE '{end}'),FALSE)")
