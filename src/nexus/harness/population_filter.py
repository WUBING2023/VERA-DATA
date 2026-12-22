"""Preserve a stated population through table selection and SQL planning.

Only a short positive scope with a registered entity label and a verbatim
category is supported. Nothing in this file grants a table, invents a lookup
or returns an unmentioned cell to the planner.
"""
import re

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope


INSTRUCTION = (
    "The request limits the entire population. Include the owner of this qualifier. "
    "Use a direct equality on the indicated source field and the exact requested value "
    "in WHERE (or INNER JOIN ON) in the SELECT reading that source, before computing "
    "statistics. Preserve all other filters and join on all required identity fields. "
    "A label in SELECT or an unused CTE does not constrain the population. The "
    "filtered population must drive the result. Putting it only on the right of a LEFT "
    "JOIN may create unrequested groups. For grouped results start from the filtered "
    "records and join the requested labels. If the scope cannot be established, abstain."
)
_LABEL = re.compile(r"([\u3400-\u9fff]{2,8}?)(?:类型|种类|类别|品类|状态|等级)")
_SCOPE = re.compile(
    r"(?:^|[。；，、\n])\s*(?:请)?(?:"
    r"在(?P<within>[\u3400-\u9fff]{4,20})(?:当中|中|内)(?=[，、。；,\s])|"
    r"(?:仅统计|只统计|仅看|只看|限于)(?P<only>[\u3400-\u9fff]{4,20}?)(?=的|[，。；,\s]))"
)
_EXCEPTIONS = re.compile(
    r"字面|精确匹配|原样|不含|排除|舍去|对比|相比|相对|分母|例外|除外|分别比较|全量|"
    r"只用|仅用|只使用|仅使用|只从|仅从|不能使用|不得使用|无需关联|不要关联"
)


_STATUS = re.compile(r"([\u3400-\u9fff]{2,9})状态")
_DIFFERENT_SCOPES = re.compile(
    r"字面|原样|精确匹配|原值|编码|是否存在|匹配值|包含.{0,4}字|结尾|开头|"
    r"全量|各状态|每种状态|无论|不论|所有状态|不分状态|不限状态|按状态|状态分布|"
    r"比率|合格率|通过率|达成率|排除|去掉|不计|剔除|占比|所占|比例|完成率|成功率|达标率|取消率|分母|和未|或者|"
    r"分别统计|不包括|不需要|不要求|无需|是否|禁止|全状态|其他状态|允许不|相比|比较|对比|分开统计|以及未|(?:仅|只)(?:使用|用|从)|不得使用|无需关联|不要关联|"
    r"['\"“”‘’「」\x60=]"
)


def _stated_status(request,workspace,tables):
    """Bind one positive event status requested for the entire calculation.

    Inspect approved low-cardinality fields locally. Only echo words actually
    written by the caller. The aspect marker 已 is not necessarily stored.
    Do not infer a synonym, publish an enum or change any approved rule.
    """
    # A question about interval membership does not qualify the earlier,
    # independently stated event status. Keep the veto for disputed statuses.
    check=request
    if re.match(r"^\s*(?:请)?(?:仅|只)(?:统计|看)已?[^。；!?？！]{2,20}[。；]",request):
        check=re.sub(r"((?:日期|时间|当日|时刻|日))是否(?=(?:落在|处于|位于|属于))",r"\1",check)
        check=re.sub(r"((?:日期|时间|日))判断[^\s，。；]{1,10}是否(?=有[^，。；]{1,8}(?:覆盖|保障))",r"\1",check)
    if (_DIFFERENT_SCOPES.search(check)
            or not re.search(r"统计|多少|总数|几笔|几人|合计|求和|总和|总额|均值|平均|笔数",request)):
        return None
    roles=[]
    for name,table in tables.items():
        src=workspace.sources[name]
        for column,label in (getattr(src,"labels",{}) or {}).items():
            match=_STATUS.fullmatch(label.strip())
            field=table.fields.get(column)
            if (not match or not field or field.type!="text" or field.namespace
                    or column in src.primary or match[1] not in request):
                continue
            owner=match[1]
            title=(getattr(src,"label",None) or "").strip()
            if not title or owner not in title:
                continue
            roles.append((name,column,owner,title))
    if len(roles)!=1:
        return None
    name,column,owner,title=roles[0]
    values=set()
    for row in tables[name].records:
        cell=row["data"].get(column)
        if cell is None:continue
        if not isinstance(cell,str) or len(cell)>48:return None
        values.add(cell)
        if len(values)>64:return None
    mentioned=[item for item in values if item and item in request]
    if len(values)<2 or len(mentioned)!=1:
        return None
    word,=mentioned
    if not re.fullmatch(r"[\u3400-\u9fff]{2,8}",word):
        return None
    entity=rf"(?:{re.escape(title)}|{re.escape(owner)})"
    qualifier=rf"(?:已)?{re.escape(word)}"
    # Match an affirmative clause, not an occurrence in another predicate.
    allowed=(
        rf"{entity}(?:的)?状态(?:是|为){qualifier}(?:的?{entity})?"
        rf"|(?:(?<![\u3400-\u9fff])|(?:多少|几)(?:张|笔|次|份|件|个)?)状态(?:是|为){qualifier}的?{entity}"
        rf"|{qualifier}的?{entity}(?!状态)"
        rf"|{qualifier}了(?:多少|几)(?:笔|次|个|张|件){entity}"
        rf"|(?:只看|仅看|只统计|仅统计){qualifier}(?:且|并且|的)"
    )
    matches=list(re.finditer(allowed,request))
    if len(matches)!=1:
        return None
    m,=matches
    if (re.search(r"(?:非|不|未|没|无|未经|没有|不是|不含|不算|不看|以外|不要|除|拒绝|并非|或|和|与)$",
                  request[:m.start()])
            or re.match(r"除外|以外|或|及未|不计|不算|的?比例|与否",request[m.end():])
            or request.count(word)>1):
        return None
    return dict(source=name,field=column,value=word,phrase=m[0])



def _mentioned_codes(source, col, request, *, repeated=False):
    """Candidates for local disambiguation. Never expose values absent from the request."""
    values=set()
    for row in source.records:
        item=row["data"].get(col)
        if item is None:
            continue
        if not isinstance(item,str) or len(item)>48:
            return ()
        values.add(item)
        if len(values)>64:
            return ()
    mentioned={v for v in values if v and v in request}
    if len(mentioned)!=1 or len(values)<2:
        return ()
    value=mentioned.pop()
    return (value,) if re.fullmatch(r"[\u3400-\u9fff]{2,10}",value) and (repeated or request.count(value)==1) else ()


def _positive_code(request, phrase):
    before,_,after=request.partition(phrase)
    return not (re.search(r"[非未不无没和与或]$",before)
                or re.search(r"(?:除了|不是|不为|不含|没有|并非|不包括|不限于|并不|以外|不只|排除)$",before)
                or re.match(r"除外|以外|或|与否|不计|的?比例",after))


def _qualified_noun(request,workspace,tables,*,status):
    """Resolve aspect + activity and category + registered noun, without fuzzy substitution."""
    if (_DIFFERENT_SCOPES.search(request) or _EXCEPTIONS.search(request)
            or not re.search(r"合计|统计|多少|总量|总数|总额|总件数|汇总|求和|均值|平均|有几",request)):
        return
    candidates=[]
    for name,table in tables.items():
        cfg=workspace.sources[name]
        title=(getattr(cfg,"label",None) or "").strip()
        head=re.fullmatch(r"([\u3400-\u9fff]{2,9})(?:目录|档案|清册|清单|字典|名录|台账)",title)
        eligible={col:label.strip() for col,label in (getattr(cfg,'labels',{}) or {}).items() if col in table.fields and
                  table.fields[col].type=="text" and not table.fields[col].namespace and col not in cfg.primary}
        for col,label in eligible.items():
            if status:
                if not _STATUS.fullmatch(label):
                    continue
                others=[code for c,l in eligible.items() if c!=col and re.search("类型|种类|类别|品类|动作|操作|方式",l)
                        for code in _mentioned_codes(table,c,request,repeated=True)]
                if len(others)!=1:
                    continue
                noun=others[0]
            elif head and label in ("类型","种类","类别","品类","分类"):
                noun=head[1]
            else:
                continue
            for term in _mentioned_codes(table,col,request):
                phrase=("已"+term+"的" if status else term)+noun
                if phrase in request and _positive_code(request,phrase):
                    candidates.append(dict(source=name,field=col,value=term,phrase=phrase))
    if len(candidates)==1:
        return candidates[0]


def _event_or_type(request,workspace,tables,*,timed_pair=False):
    """Bind one occurrence or a separately confirmed population and event."""
    from ..algorithms import explicit_categories as codes
    if not codes.eligible(request) or sum(len(t.records) for t in tables.values()) > 150000:
        return
    matches=[]
    for name, data in tables.items():
        src=workspace.sources[name]
        for col,label in (getattr(src,"labels",{}) or {}).items():
            field=data.fields.get(col)
            if (not field or field.type!="text" or field.namespace or col in src.primary
                    or not codes.labels_supported(label)):
                continue
            values=set()
            for row in data.records:
                cell=row["data"].get(col)
                if cell is None:
                    continue
                if not isinstance(cell,str) or len(cell)>48:
                    values.clear()
                    break
                values.add(cell)
                if len(values)>64:
                    break
            candidate=codes.recognize(request,name,col,label,getattr(src,"label",None),values)
            if candidate and (timed_pair or candidate.role in ("occurrence","category")):
                matches.append(candidate)
    if timed_pair:
        owners=[v for v in matches if v.role=="status"]
        events=[v for v in matches if v.role=="occurrence"]
        if len(matches)==2 and len(owners)==len(events)==1:
            left,right=owners[0],events[0]
            if (left.source!=right.source and left.value!=right.value
                    and len(codes.unique(matches))==2):
                return dict(left.facts(),also=[right.facts()])
        return
    if len(matches)==1:
        return matches[0].facts()


def locate(request,workspace,tables):
    """Keep distinct, directly attested constraints on the requested population."""
    if not getattr(workspace,"allow_row_tables",False):
        return None
    from ..algorithms import explicit_categories
    if explicit_categories.timed_count(request):
        paired=_event_or_type(request,workspace,tables,timed_pair=True)
        if paired:
            return paired
    phrases=[m["within"] or m["only"] for m in _SCOPE.finditer(request)]
    status=None
    if not phrases or "状态" in request or re.search(r"只看已|仅看已|^(?:仅|只)统计已",request):
        status=_stated_status(request,workspace,tables)
    if not status and "已" in request:
        status=_qualified_noun(request,workspace,tables,status=True)
    category=_category(request,workspace,tables,phrases)
    if not category and not phrases:
        category=_qualified_noun(request,workspace,tables,status=False)
    if not category and not phrases and not _EXCEPTIONS.search(request):
        category=_event_or_type(request,workspace,tables)
    if not status or not category:
        return status or category
    if (status["source"],status["field"])==(category["source"],category["field"]):
        return status if status["value"]==category["value"] else None
    # Only compose two independently supported, affirmative scopes. An
    # alternative or comparison must not be rewritten as an intersection.
    if re.search(r"或|二选一|任一|分别|对比|而非|以外|除外|否则",request):
        return None
    return dict(category,also=[status])


def conditions(binding):
    """Preserve the original single-filter contract for existing consumers."""
    if not binding:
        return ()
    first={k:v for k,v in binding.items() if k!="also"}
    return (first,*binding.get("also",()))


def _category(request,workspace,tables,phrases):
    if (not phrases or _EXCEPTIONS.search(request)
            or not re.search(r"均值|平均|合计|统计|总数|总量|总额|求和",request)):
        return None
    choices=[]
    for name,source in tables.items():
        config=workspace.sources[name]
        for col,label in (getattr(config,"labels",None) or {}).items():
            match=_LABEL.fullmatch(label.strip())
            field=source.fields.get(col)
            if (not match or field is None or field.type!="text" or field.namespace
                    or col in config.primary):
                continue
            for phrase in phrases:
                if (phrase.endswith(match[1]) and not re.search(
                        "^(?:所有|非|无|未|不|没有|不是)|或|以及|并非|而非|而不",phrase)):
                    value=phrase[:-len(match[1])]
                    if 2<=len(value)<=12:
                        choices.append((name,col,value,phrase))
    # Ambiguity must not be resolved by guessing which matching column was intended.
    if len(choices)!=1:
        return None
    table,col,value,phrase=choices[0]
    values=set()
    for row in tables[table].records:
        cell=row["data"].get(col)
        if cell is None:
            continue
        if not isinstance(cell,str) or len(cell)>48:
            return None
        values.add(cell)
        if len(values)>64:
            return None
    if value not in values or phrase in values or len(values)<2:
        return None
    return dict(source=table,field=col,phrase=phrase,value=value)


def _equalities(term):
    if term is None:
        return
    node=term.unnest()
    if isinstance(node,exp.And):
        yield from _equalities(node.this)
        yield from _equalities(node.expression)
    elif isinstance(node,exp.EQ):
        yield node.this,node.expression
        yield node.expression,node.this


def optional_rollup(statement, binding, scalar, *, negative=None):
    """Return an equivalent required join only when there are no unmatched keys.

    The final filtered rollup must be grouped by its entire plain join
    key. A negative event chain additionally needs independent membership
    verification. The probe has no output values and runs through the same
    restricted aggregate reader. The ordinary relationship, membership and
    metric checks still apply to the candidate after this proof.
    """
    root = parse_one(statement, read="duckdb")
    joins = root.args.get("joins") or []
    if (not isinstance(root, exp.Select) or len(joins) != 1 or joins[0].side != "LEFT"
            or not joins[0].args.get("on") or not isinstance(joins[0].this, exp.Table)
            or not root.args.get("from_") or not isinstance(root.args["from_"].this, exp.Table)
            or any(root.args.get(k) for k in ("where", "qualify", "having", "offset", "limit"))
            or not root.args.get("group") or root.find(exp.Subquery, exp.Window, exp.Unnest)):
        return
    link = joins[0]
    ctes = root.ctes
    if (not ctes or root.args["with_"].args.get("recursive") or any(c.alias_column_names for c in ctes)
            or ctes[-1].alias.casefold() != link.this.name.casefold()):
        return
    rollup = ctes[-1].this
    left = root.args["from_"].this
    origin = binding["source"].casefold()
    if len(ctes) > 1:
        # A chain with an explicitly excluded event is only eligible when
        # the caller also proves the retained parent set and the grouped
        # totals separately. No unfiltered join replacement is accepted.
        if (not negative or negative.parent.casefold() != origin or not 2 <= len(ctes) <= 4
                or negative.amounts.roles["group"][0].casefold() != left.name.casefold()):
            return
        names = {c.alias.casefold() for c in ctes}
        if len(names) != len(ctes) or names & {left.name.casefold(), origin}:
            return
        for cte in ctes[:-1]:
            src = cte.this
            if (not isinstance(src, exp.Select) or not src.args.get("from_")
                    or not isinstance(src.args["from_"].this, exp.Table)
                    or any(src.args.get(k) for k in ("with_", "limit", "offset", "group", "having", "qualify"))
                    or any(not isinstance(col.unalias(), exp.Column) for col in src.selects)):
                return
        origin = ctes[-2].alias.casefold()
    if (not isinstance(rollup, exp.Select) or not rollup.args.get("group")
            or not rollup.args.get("from_") or not isinstance(rollup.args["from_"].this, exp.Table)
            or rollup.args["from_"].this.name.casefold() != origin
            or any(rollup.args.get(k) for k in ("joins", "limit", "offset", "having", "qualify"))
            or left.name.casefold() in {link.this.name.casefold(), binding["source"].casefold()}):
        return
    # A simple GROUP BY must make the right hand side unique before probing.
    group = rollup.args["group"]
    if any(value for k,value in group.args.items() if k != "expressions"):
        return
    if not group.expressions or not all(isinstance(c, exp.Column) for c in group.expressions):
        return
    projected = {c.alias_or_name.casefold(): c.unalias().name.casefold()
                 for c in rollup.selects if isinstance(c.unalias(), exp.Column)}
    a,b = left.alias_or_name.casefold(), link.alias_or_name.casefold()
    if a == b:
        return
    right = []
    on = link.args["on"].unnest()
    for term in (on.flatten() if isinstance(on, exp.And) else [on]):
        if (not isinstance(term, exp.EQ)
                or not all(isinstance(c, exp.Column) for c in (term.this, term.expression))):
            return
        sides = {c.table.casefold(): c for c in (term.this, term.expression)}
        if set(sides) != {a, b}:
            return
        right.append(sides[b])
    if {projected.get(c.name.casefold()) for c in right} != {c.name.casefold() for c in group.expressions}:
        return

    required = root.copy()
    required.args["joins"][0].set("side", None)
    required.args["joins"][0].set("kind", "INNER")
    sql = required.sql(dialect="duckdb", comments=False)
    if not covers(sql, binding):
        return
    # For a plain equality join, every matched right key must be non-null.
    probe = exp.select(exp.Count(this=exp.Star())).from_(left.copy())
    probe.set("with_", root.args["with_"].copy())
    probe.set("joins", [link.copy()])
    probe = probe.where(exp.Is(this=right[0].copy(), expression=exp.Null()))
    unmatched = scalar(probe.sql(dialect="duckdb", comments=False))
    if type(unmatched) is not int or unmatched < 0:
        return
    return (sql if unmatched == 0 else None), unmatched


def covers(statement,binding):
    """Prove a conjunction on the direct source along the result's row path.

    An optional side, a scalar subquery or an unused CTE cannot supply proof.
    Reject branches outside the small supported language rather than blessing a
    column sighting. Existing join guards independently establish relatedness.
    """
    table=binding["source"].casefold()
    field=binding["field"].casefold()
    seen={}
    root=None
    for scope in traverse_scope(parse_one(statement,read="duckdb")):
        stmt=scope.expression
        root=id(scope)
        seen[root]=False
        if not isinstance(stmt,exp.Select):
            return False
        restrictions=[]
        if clause:=stmt.args.get("where"):
            restrictions.extend(_equalities(clause.this))
        joins=stmt.args.get("joins",[])
        nullable=set()
        for join in joins:
            if join.side=="LEFT":
                nullable.add(join.alias_or_name.casefold())
            elif join.side or join.kind not in ("","INNER"):
                return False
            else:
                restrictions.extend(_equalities(join.args.get("on")))
        sources=scope.selected_sources
        for alias,(_,source) in sources.items():
            optional=alias.casefold() in nullable
            if not isinstance(source,exp.Table):
                seen[root] |= not optional and seen.get(id(source),False)
                continue
            if source.name.casefold()!=table:
                continue
            if optional or not any(
                isinstance(col,exp.Column) and col.name.casefold()==field
                and (col.table.casefold()==alias.casefold() if col.table else len(sources)==1)
                and isinstance(lit,exp.Literal) and lit.is_string and lit.this==binding["value"]
                for col,lit in restrictions
            ):
                return False
            seen[root]=True
    return seen.get(root,False)
