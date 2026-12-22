"""Evidence for explicitly delimited validity windows on local data.

This check is a veto on incorrect bounds. It cannot choose an entity, a price
or an access policy. Unknown or ambiguous calendars are not normalized here.
"""
import re
from datetime import date

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope


ADVICE = ("The request explicitly specifies the validity window. In one JOIN ON, compare the "
          "event day directly with BOTH registered endpoints using AND and the listed operators. "
          "If counting missing matches keep the event side and test for absence only AFTER that join. "
          "Compare dates, not amounts. Do not use BETWEEN when the upper endpoint is exclusive.")


def _day(value):
    if not isinstance(value,str) or len(value)!=10:
        return False
    try:
        return date.fromisoformat(value).isoformat()==value
    except ValueError:
        return False


def _bounds(request):
    text=re.sub(r"\s+"," ",request.casefold())
    if re.search(r"是否.{0,5}(?:生效日|失效日)|(?:边界|生效日|失效日).{0,8}(?:不清楚|不确定|是否|吗)|如何规定|按月生效",text):
        return
    # Two endpoint labels with one explicit inclusion rule. A second
    # mention, conditional, conflict or question is not an interval contract.
    start=r"(?:生效|起始|开始)日"
    end=r"(?:失效|截止|结束)日"
    both=re.findall(rf"{start}(?:和|与|、|及){end}(?:都|均)(不?)(?:算|计入|包含|包括)(?:在内)?(?=[，,；;。.!！\s]|$)",text)
    if both:
        if (len(both)!=1 or len(re.findall(start,text))!=1 or len(re.findall(end,text))!=1
                or re.search(rf"(?:是否|如果|若|假如|并非|不按|不确定).{{0,5}}{start}|(?:不含|不计|除外|不算)(?:两端|边界|首尾)",text)):
            return
        return (">","<") if both[0] else (">=","<=")
    def polarity(field,eng,first):
        token=rf"{field}(?:当天|当日)?"
        include=rf"(?<![不未包])(?:包含|包括|含){token}|{token}(?:起算|计入|算在内|算有效)|\b(?:including|include) {eng}\b"
        exclude=rf"(?:不包含|不包括|不含|排除){token}|{token}(?:不计|不含|不算|不包括)|\b(?:excluding|exclude) {eng}\b"
        if first:
            include+=rf"|(?:从|自){token}(?:开始|起(?:生效|算)?)"
        else:
            exclude+=rf"|{token}(?:起|就|即|开始|时)?(?:不再|不可|不能再|作废|失效)"
        yes=bool(re.search(include,text))
        no=bool(re.search(exclude,text))
        return yes if yes!=no else None
    lower=polarity("生效日",r"(?:the )?(?:start|effective) date",True)
    upper=polarity("失效日",r"(?:the )?(?:end|expiry|expiration) date",False)
    if lower is not None and upper is not None:
        return (">=" if lower else ">", "<=" if upper else "<")


def _scope_named(request,label):
    if not label or len(label)>60:
        return False
    name=re.sub(r"(?:代码|编号|编码|标识|号码|号)$","",label.strip())
    return len(name)>=2 and name in request


def locate(request,tables,workspace,aliases,observed):
    bounds=_bounds(request)
    if not bounds or not 2<=len(tables)<=8 or sum(len(t.records) for t in tables.values())>150000:
        return
    # Require the same declared identity on the schedule and the events.
    ranges=[]
    for key,t in tables.items():
        cfg=workspace.sources[key]
        fields={c:label.strip().casefold() for c,label in cfg.labels.items()
                if c in observed[aliases[key]]["columns"] and not t.fields[c].namespace}
        lower=[k for k,v in fields.items() if v in ("生效日","起始日","开始日","effective date","valid from","start date")]
        upper=[k for k,v in fields.items() if v in ("失效日","截止日","结束日","expiry date","expiration date","valid to","end date")]
        if len(lower)==len(upper)==1 and cfg.primary:
            ranges.append((key,lower[0],upper[0]))
    if len(ranges)!=1:
        return
    ref,start,end=ranges[0]
    right=tables[ref]
    pk=workspace.sources[ref].primary
    keys=[c for c in pk if c!=start]
    surrogate=start not in pk
    if surrogate:
        # A history row may have its own ID unrelated to the business
        # dimension. Require the authorized, named scope on both sides.
        if len(pk)!=1:
            return
        keys=[c for c,f in right.fields.items() if c not in pk and f.namespace]
        if not keys or len(keys)>4 or not all(_scope_named(request,workspace.sources[ref].labels.get(c,""))
                                               for c in keys):
            return
    ns={right.fields[c].namespace for c in keys}
    if not ns or None in ns or not right.records:
        return
    for row in right.records:
        a,b=(row["data"][k] for k in (start,end))
        if not _day(a) or not _day(b) or a>b:
            return
    events=[]
    for key,t in tables.items():
        if (key==ref or not t.records or
                not ns<={f.namespace for f in t.fields.values()}):
            continue
        for c,label in workspace.sources[key].labels.items():
            if (c in observed[aliases[key]]["columns"] and not t.fields[c].namespace
                    and re.search(r"(?:日|日期|\bdate)$",label.strip(),re.I)
                    and all(_day(row["data"][c]) for row in t.records)):
                events.append((key,c,label.strip()))
    named=[p for p in events if p[2].casefold() in request.casefold()]
    if len(named or events)!=1:
        return
    table,column,_=(named or events)[0]
    if surrogate:
        shared=[c for c,f in tables[table].fields.items() if f.namespace in ns]
        if (len(keys)!=len(ns) or len(shared)!=len(keys) or not named
                or any(f.namespace and f.namespace==right.fields[pk[0]].namespace for f in tables[table].fields.values())
                or not all(_scope_named(request,workspace.sources[table].labels.get(c,"")) for c in shared)):
            return
    return dict(event=[aliases[table],column],start=[aliases[ref],start],end=[aliases[ref],end],
                lower=bounds[0],upper=bounds[1],**({"scope_keys":keys} if surrogate else {}))


def _comparisons(term):
    if term is None:
        return
    t=term.unnest()
    if isinstance(t,exp.And):
        yield from _comparisons(t.this)
        yield from _comparisons(t.expression)
    elif isinstance(t,exp.Or):
        # Both registration endpoints were checked non-null on the raw data.
        # An optional-end idiom is equivalent only for that exact column.
        for nil,branch in ((t.left.unnest(),t.right),(t.right.unnest(),t.left)):
            if isinstance(nil,exp.Is) and isinstance(nil.expression,exp.Null):
                test=branch.unnest()
                if isinstance(test,(exp.LT,exp.LTE,exp.GT,exp.GTE)) and nil.this in (test.this,test.expression):
                    yield from _comparisons(test)
    elif isinstance(t,exp.Between):
        yield t.this,">=",t.args["low"]
        yield t.this,"<=",t.args["high"]
    elif isinstance(t,(exp.LTE,exp.LT,exp.GTE,exp.GT)):
        yield t.this,{exp.LTE:"<=",exp.LT:"<",exp.GTE:">=",exp.GT:">"}[type(t)],t.expression


def covers(stmt,rule):
    """Verify the live path through renames, including reversed comparisons.

    Keep event and schedule provenance separate until their joining edge.
    An unused CTE, a SELECT expression or an OR does not prove a bound.
    """
    sources={}
    for role in ("event","start","end"):
        table,field=rule[role]
        sources.setdefault(table.casefold(),{})[field.casefold()]=role
    reverse={"<":">","<=":">=",">":"<",">=":"<="}
    wanted={("start",rule["lower"]),("end",rule["upper"])}
    projected={}
    state={}
    last=None
    for s in traverse_scope(parse_one(stmt,read="duckdb")):
        node=s.expression
        if not isinstance(node,exp.Select):
            return False
        inputs={}
        legs={}
        for alias,(_,source) in s.selected_sources.items():
            a=alias.casefold()
            if isinstance(source,exp.Table):
                inputs[a]=sources.get(source.name.casefold(),{})
                legs[a]=frozenset(inputs[a].values())
            else:
                inputs[a]=projected.get(id(source),{})
                legs[a]=state.get(id(source),frozenset())
        def origin(term):
            if isinstance(term,exp.Cast) and term.to.is_type("date"):
                term=term.this
            if not isinstance(term,exp.Column):
                return None
            k=term.name.casefold()
            hits=[(a,d[k]) for a,d in inputs.items() if k in d and (not term.table or term.table.casefold()==a)]
            return hits[0] if len(hits)==1 else None
        joined=node.args.get("from_")
        live=set(legs.get(joined.this.alias_or_name.casefold(),())) if joined else set()
        for join in node.args.get("joins",()):
            new=join.alias_or_name.casefold()
            leg=legs.get(new,frozenset())
            if (live & leg) or ("checked" in live and leg) or ("checked" in leg and live):
                return False
            live.update(leg)
            if {"event","start","end"}<=live:
                found=set()
                for lhs,op,rhs in _comparisons(join.args.get("on")):
                    x,y=origin(lhs),origin(rhs)
                    if not x or not y or new not in (x[0],y[0]):
                        continue
                    if y[1]=="event":
                        x,y,op=y,x,reverse[op]
                    if x[1]=="event" and y[1] in ("start","end"):
                        found.add((y[1],op))
                if found!=wanted:
                    return False
                live={"checked"}
        out={}
        for i,term in enumerate(node.selects):
            name=s.outer_columns[i] if i<len(s.outer_columns) else term.alias_or_name
            found=origin(term.unalias())
            if name and found:
                out[name.casefold()]=found[1]
        last=id(s)
        projected[last]=out
        state[last]=frozenset(live)
    return state.get(last)==frozenset({"checked"})
