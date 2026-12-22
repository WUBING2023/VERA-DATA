"""Local consistency tests. Never grant access, assert foreign keys or change approved labels."""
from collections import Counter
from itertools import permutations
import re

from sqlglot import exp, parse_one

from ..algorithms.sql_checks import require


def scoped_pairs(workspace, tables):
    """Recover a veto against losing a whole key component, not an auto-join rule.

    Require independently declared primary keys, explicit unique business labels,
    real local numbering, strict child containment and evidence of revisions.
    Ambiguous roles and existing namespace assignments are never overridden.
    """
    candidates = []
    for a,b in permutations(sorted(tables),2):
        parent,child = (workspace.sources[name] for name in (a,b))
        pk, child_pk = parent.primary, child.primary
        if not 2 <= len(pk) < len(child_pk):
            continue
        labels = [parent.labels.get(c,"").strip() for c in pk]
        if not all(labels) or len(set(labels)) != len(pk):
            continue
        child_labels = [child.labels.get(c,"").strip() for c in child_pk]
        if any(child_labels.count(label)!=1 for label in labels):
            continue
        fk = [child_pk[child_labels.index(label)] for label in labels]
        if any(tables[t].fields[c].namespace for t,cols in ((a,pk),(b,fk)) for c in cols):
            continue
        def values(t,cols):
            return Counter(tuple(record["data"][col] for col in cols) for record in tables[t].records)
        left,right=values(a,pk),values(b,fk)
        if len(right)<2 or not right.keys() <= left.keys() or sum(right.values())==len(right):
            continue
        # A candidate compound identifier is unnecessary if any component
        # is already unique. No inference from labels or coverage alone.
        if any(len({row[i] for row in left}) in (1,len(left)) for i in range(len(pk))):
            continue
        candidates.append(dict(parent=a,detail=b,keys=list(zip(pk,fk)),covered_keys=len(right),
                               repeated_keys=sum(n>1 for n in right.values())))
    incident=Counter(t for p in candidates for t in (p["parent"],p["detail"]))
    return [p for p in candidates if incident[p["parent"]]==incident[p["detail"]]==1]


def scope_guard(metadata, pairs):
    # Add local proof obligations only. The original metadata are unchanged.
    out={t:dict(cols) for t,cols in metadata.items()}
    for i,p in enumerate(pairs):
        for j,(a,b) in enumerate(p["keys"]):
            role=f"measured:{i}:{j}"
            out[p["parent"]][a]=out[p["detail"]][b]=role
    return out


def retain_unmatched(request):
    """Positive inclusion requests. Never infer a business rule from coverage alone."""
    text=re.sub(r"\s+"," ",request.casefold())
    return bool(re.search(
        r"(?<!不)(?<!未)(?:包括|包含|保留|算上|计入|列出).{0,12}(?:没有|未匹配|无匹配|零|为\s*0|为零|无明细)|"
        r"(?:没(?:有)?|为零|为\s*0|无匹配|未匹配|无明细|零).{0,14}(?:也|仍|照样)(?:要|应|须)?(?:算|保留|计入|列出|纳入|显示)|"
        r"(?:无[^\s，。；]{1,9}|未收到|未到账).{0,8}(?:也要算|也算|仍需统计|也保留|记为零|按零|按\s*0)|"
        r"(?:没有|未匹配|无明细).{0,13}(?:按零|按\s*0|记零|算零|计零|视为零|当零)|"
        r"(?<!do not )(?<!not )\b(?:include|retain|keep|count)\b.{0,40}\b(?:zero|unmatched|without|no matching|no related)\b|"
        r"\beven (?:when|if|without)\b.{0,25}\b(?:no|zero|missing|absent|match|matches|none)\b", text))


def check_inclusion(select, index, right, seen, *, required):
    """Validate the original join, not just the LEFT JOIN used for diagnostics."""
    if not required or not seen["unmatched_rows"]:
        return
    join=select.args["joins"][index]
    require(join.side=="LEFT","unmatched_parent_loss")
    where=select.args.get("where")
    if where:
        for pred in where.this.flatten() if isinstance(where.this,exp.And) else [where.this]:
            # Only simple null-rejecting predicates. IS NULL and explicit
            # OR ... IS NULL are common legitimate inclusion conditions.
            pred=pred.unnest()
            if isinstance(pred,(exp.EQ,exp.NEQ,exp.GT,exp.LT,exp.GTE,exp.LTE,exp.In,exp.Between)):
                terms=[pred.this,pred.expression]
                if any(isinstance(c,exp.Column) and c.table.casefold()==right for c in terms):
                    raise ValueError("unmatched_parent_loss")


def inclusion_anchor(scoped,clock,required):
    """Limit directional obligations to one measured pair with an explicit business clock."""
    if required and clock and len(scoped)==1 and scoped[0]["parent"]==clock["requested"][0]:
        return scoped[0]
    return None


def join_role(node,index,anchor):
    """Distinguish the authoritative cohort from a detail-only restriction.

    Recognize a narrow relational shape: P = filtered parent, D = detail
    INNER JOIN P aggregated by key, P LEFT JOIN D. Only the second use of P
    can define the final population. All joins still need their full scoped
    identity, cardinality and collision checks. No derivation by alias text.
    """
    if not anchor or index or not isinstance(node,exp.Select):
        return None
    parent,detail=(anchor[k].casefold() for k in ("parent","detail"))

    def source(q):
        clause=q.args.get("from_")
        return clause.this.name.casefold() if clause and isinstance(clause.this,exp.Table) else None

    def target(edge):
        return edge.this.name.casefold() if isinstance(edge.this,exp.Table) else None

    first=node.args["joins"][0]
    if source(node)!=detail:
        return None
    if target(first)==parent and not node.find_ancestor(exp.CTE):
        return "reversed_anchor"
    stage=node.parent
    if not isinstance(stage,exp.CTE) or not isinstance(stage.parent,exp.With):
        return None
    outer=stage.parent.parent
    if (not isinstance(outer,exp.Select) or outer.parent is not None
            or len(stage.parent.expressions)!=2 or len(outer.args.get("joins",[]))!=1
            or first.side or first.kind not in ("","INNER") or len(node.args["joins"])!=1
            or not node.args.get("group") or node.args.get("with_")):
        return None
    prior,later=stage.parent.expressions
    end=outer.args["joins"][0]
    label=prior.alias_or_name.casefold()
    if (later is not stage or not isinstance(prior.this,exp.Select)
            or prior.this.args.get("joins") or prior.this.args.get("with_")
            or source(prior.this)!=parent or label!=target(first)
            or source(outer)!=label or end.side!="LEFT" or target(end)!=stage.alias_or_name.casefold()
            or any(q.args.get(k) for q in (outer,node) for k in ("having","qualify","limit","offset"))
            or outer.args.get("where")):
        return None
    return "detail_prefilter"


def number_quarters(request, columns):
    if not re.search(r"季度|quarter|\bqtr\b",request,re.I) or re.search(
            r"fiscal|财季|财年|会计季度|yyyy|年季|year.quarter",request,re.I):
        return []
    return [c for c in columns if re.fullmatch(r"(?:quarter|qtr)(?:_?(?:number|num|no))?",c,re.I)]


def _event_then_rank(text,identified,ranking):
    """A single dated event and a different field used only for ordering.

    Require a complete year/half/quarter/month and the registered event verb
    directly after it. Do not transfer a window between different events.
    """
    from .clock_roles import _PERIOD, _window
    if (len(identified)!=2 or not _window(text)
            or re.search(r"截至|截止|同期|同月|同年|期间内|期内|两个日期|仅限|也要在|也在|同时|时段|"
                         r"不按|不以|不计|除外|不限|忽略|[0-9]\s*[-/]\s*[0-9]|(?:另|本|上|下)月",text)):
        return
    period=_PERIOD.search(text)
    if not period or not re.search(r"最[新早晚后]|第一笔|首笔|末笔",text):
        return
    other,=(item for item in identified if item!=ranking)
    if other[0]==ranking[0] or text.count(ranking[3])!=1:
        return
    stem=re.sub(r"(?:日期|时间|日)$","",other[3])
    if not re.fullmatch(r"[\u3400-\u9fff]{2,8}",stem):
        return
    if not re.match(r"\s*(?:内)?\s*"+re.escape(stem)+r"(?=的|、|，|。|；|,|\s)",text[period.end():]):
        return
    if re.search(r"\d+\s*月|\d+\s*日|月末|月底|当天|当日",text[:period.start()]+text[period.end():]):
        return
    return {"requested":list(other[:2]),"roles":[list(x[:3]) for x in identified],
            "order_only":list(ranking[:2])}


def calendar_scope(request, labels, observed):
    """Bind a window only when the user selects a unique registered business clock."""
    text=request.casefold()
    if not re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)|季度|本月|上月|去年|今年|半年|quarter|this month|last month",text):
        return None
    identified=[]
    for table,entry in labels.items():
        for column,label in entry["columns"].items():
            name=label.strip().casefold()
            if (len(name)<3 or not re.search(r"日(?:期)?$|时间$|\b(?:date|time|day|timestamp)$",name)
                    or column not in observed[table]["columns"]):
                continue
            typed="parsed_"+column
            key=typed if typed in observed[table]["columns"] else None
            identified.append((table,column,key,name))
    mentioned=[x for x in identified if x[3] in text]
    if len(mentioned)!=1 or len({x[3] for x in identified})<2:
        return None
    chosen=mentioned[0]
    term=re.escape(chosen[3])
    # "Orders placed in May, latest payment by posting date": ranking
    # by an event date is not a request to use it as the cohort date.
    if re.search(term + r"\s*(?:判断|排序|升序|降序|分组|汇总|取最|选最|最[早晚新]|倒序|正序)|"
                 r"(?:最[早晚新后]|第一笔|首笔|排序|升序|降序|分组|汇总|"
                 r"\b(?:first|last|latest|earliest|order|sort|group)\b)[^。；;.!?]{0,36}?"
                 r"(?:按(?:照)?|以|根据|依据|基于|\bby\b)\s*(?:the\s+)?"+term,text):
        if re.search(r"(?:按(?:照)?|以|根据|依据)\s*"+term+r"\s*(?:判断|排序|降序|升序|倒序|正序|取最)",text):
            return _event_then_rank(text,identified,chosen)
        return None
    if not re.search(r"(?:按(?:照)?|以|根据|依据|基于)\s*"+term+
            r"|"+term+r"\s*(?:为准|筛选|落在|在|介于)|\b(?:by|based on|using|use)\s+(?:the\s+)?"+term+r"\b",text):
        return None
    return {"requested":list(chosen[:2]),"roles":[list(x[:3]) for x in identified]}


def verify_calendar_scope(sql, policy):
    """Follow projections to detect a second, unrequested calendar window.

    Ranking by another date is allowed. A nested period comparison is
    distinct from an ordering, a join against a timestamp or a NULL test.
    """
    if not policy:
        return
    from sqlglot.optimizer.scope import traverse_scope
    sources={}
    for table,column,typed in policy["roles"]:
        m=sources.setdefault(table.casefold(),{})
        for c in (column,typed):
            if c:
                m[c.casefold()]={(table,column)}
    expected=tuple(policy["requested"])
    projected={}
    comparisons=(exp.GT,exp.GTE,exp.LT,exp.LTE,exp.EQ,exp.NEQ,exp.Between,exp.In,exp.Like)
    for scope in traverse_scope(parse_one(sql,read="duckdb")):
        node=scope.expression
        if not isinstance(node, exp.Select):
            continue
        aliases={a.casefold():(sources.get(t.name.casefold(),{}) if isinstance(t,exp.Table)
                               else projected.get(id(t),{})) for a,(_,t) in scope.selected_sources.items()}
        def resolve(c):
            values=[cols[c.name.casefold()] for a,cols in aliases.items()
                    if (not c.table or c.table.casefold()==a) and c.name.casefold() in cols]
            return values[0] if len(values)==1 else set()
        for predicate in node.find_all(*comparisons):
            if predicate.find_ancestor(exp.Select) is not node:
                continue
            # Do not interpret constants in the cast/formatter as a range.
            calendar=any(v.is_string and re.match(r"^(?:19|20)\d\d(?:\D|$)",v.this)
                         for v in predicate.find_all(exp.Literal))
            numeric=any(not v.is_string and re.fullmatch(r"\d{1,4}",v.this) for v in predicate.find_all(exp.Literal))
            if not calendar and not (numeric and predicate.find(exp.Year,exp.Month,exp.Quarter,exp.Extract)):
                continue
            seen=set().union(*(resolve(c) for c in predicate.find_all(exp.Column)))
            require(not seen-{expected},"additional_calendar_window")
        fields={}
        for i,term in enumerate(node.selects):
            if term.find(exp.AggFunc,exp.Window,exp.Case,exp.Predicate):
                continue
            roles=set().union(*(resolve(c) for c in term.find_all(exp.Column)))
            if roles:
                alias=scope.outer_columns[i] if i<len(scope.outer_columns) else term.alias_or_name
                fields[str(alias).casefold()]=roles
        projected[id(scope)]=fields


def calendar_contract(statement, names, rows, wanted, source_columns):
    """An output key can be unique and nevertheless refer to the wrong period."""
    if not wanted:
        return
    from decimal import Decimal, InvalidOperation
    tree=parse_one(statement,read="duckdb")
    native=any(isinstance(term,exp.Quarter) or
               isinstance(term,exp.Extract) and str(term.this).casefold()=="quarter" or
               isinstance(term,exp.Anonymous) and term.name.lower()=="date_part"
               and term.expressions and term.expressions[0].name.lower()=="quarter"
               for term in tree.walk())
    for c in wanted:
        require(c in names, "column_contract")
        if c not in source_columns:
            require(native,"calendar_grain")
        j=names.index(c)
        for row in rows:
            try:
                v=Decimal(str(row[j]))
                require(v.is_finite() and v in (1,2,3,4),"calendar_grain")
            except InvalidOperation as err:
                raise ValueError("calendar_grain") from err
