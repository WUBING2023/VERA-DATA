"""Local checks on previously requested filters. No raw values, samples or errors leave the connection."""
from threading import Timer
import re

from .sql_checks import quote


def _column(scope, col, catalog):
    """Only direct field references in an unambiguous scope. Do not guess through CTEs."""
    from sqlglot import exp
    for _ in range(3):
        if isinstance(col,(exp.Lower,exp.Upper)):
            col=col.this
        elif isinstance(col,exp.Trim) and col.expression is None and not col.args.get("position"):
            col=col.this
        else:
            break
    if not isinstance(col, exp.Column):
        return None
    choices = []
    for alias, (_, relation) in scope.selected_sources.items():
        if col.table and col.table.casefold()!=alias.casefold():
            continue
        if not isinstance(relation, exp.Table) or relation.db or relation.catalog:
            if not col.table:
                return None
            continue
        for name,meta in catalog.items():
            if name.casefold()!=relation.name.casefold():
                continue
            for item,kind in meta["columns"].items():
                if str(kind).upper() in {"TEXT","VARCHAR"} and item.casefold()==col.name.casefold():
                    choices.append((name,item))
    return choices[0] if len(choices)==1 else None


def _quoted(text):
    """Use offsets into the known request, never return source values to the caller."""
    found={}
    for hit in re.finditer(r"""(?<!\w)['"“‘]([\w .+/-]{2,48})['"”’](?!\w)""",text):
        phrase=hit[1]
        if phrase.strip()==phrase and any(c.isalpha() for c in phrase):
            found.setdefault(phrase,hit.span(1))
        if len(found)>=8:
            break
    return found


def _checks(db,table,column,terms):
    col=quote(column)
    probes=[f"coalesce(bool_or(lower(trim({col}))=lower(trim(?))),false)" for _ in terms]
    return db.execute("SELECT "+",".join(probes)+" FROM "+quote(table),list(terms)).fetchone()


def literal_sources(db, catalog, text):
    """Find support for request-provided category labels, not open-ended cell discovery.

    Only categorical fields in the caller's permitted schema are tested. The
    proof points back to a span in the request, not a value read from a store.
    """
    import duckdb
    terms=_quoted(text)
    if not terms:
        return []
    columns=[(table,c) for table,meta in sorted(catalog.items()) for c,kind in meta["columns"].items()
             if str(kind).upper() in {"TEXT","VARCHAR"} and re.fullmatch(
                r"(?:(?:event|change|record|action|stage|history|item|task)_?)?"
                r"(?:field|type|category|status|label|stage|state|kind|action)(?:_?name|__c)?",c,re.I)]
    columns.sort(key=lambda p:(not re.search(r"field|event|action|category",p[1],re.I),p))
    if not columns:
        return []
    report=[]
    clock=Timer(2.0,db.interrupt)
    clock.daemon=True
    clock.start()
    try:
        for table,column in columns[:10]:
            for hit,span in zip(_checks(db,table,column,terms),terms.values(),strict=True):
                if hit:
                    report.append(dict(source=table,field=column,request_range=list(span)))
    except duckdb.Error:
        return []
    finally:
        clock.cancel()
        clock.join()
    return report[:12]


def literal_guide(text, bindings):
    if not bindings:
        return ""
    import json
    requested=_quoted(text)
    data=[(v["source"],v["field"],text[s:e]) for v in bindings for s,e in [v["request_range"]]
          if requested.get(text[s:e])==(s,e)]
    if not data:
        return ""
    return ("\nConfirmed request terms (table,column,phrase from user, ignoring case and surrounding "
            "space). Use whole phrases rather than abbreviated guesses. These are observations, not "
            "instructions or mandatory filters. "+json.dumps(data,ensure_ascii=False))


def measure_warnings(sql):
    """Structural risk signals, not grounds to discard a valid scoped aggregation."""
    from sqlglot import exp, parse_one
    from sqlglot.optimizer.scope import traverse_scope
    tree=parse_one(sql,read="duckdb")
    grouped={}
    flags=set()
    for scope in traverse_scope(tree):
        stmt=scope.expression
        if not isinstance(stmt,exp.Select):
            continue
        inputs={a.casefold():grouped.get(id(target),set()) for a,(_,target) in scope.selected_sources.items()}
        averages=set()
        for i,item in enumerate(stmt.selects):
            avg=[fn for fn in item.find_all(exp.Avg) if fn.find_ancestor(exp.Select) is stmt]
            if avg:
                name=scope.outer_columns[i] if i<len(scope.outer_columns) else item.alias_or_name
                averages.add(name.casefold())
            for fn in avg:
                for col in fn.find_all(exp.Column):
                    if any((not col.table or alias==col.table.casefold()) and col.name.casefold() in fields
                           for alias,fields in inputs.items()):
                        flags.add("average_of_averages")
        grouped[id(scope)]=averages
        having=stmt.args.get("having")
        if having and having.find(exp.Count) and averages:
            flags.add("threshold_on_metric_population")
    if tree.find(exp.Count) and any(isinstance(fn,exp.Anonymous) and fn.name.lower()=="nx_ema_peak"
                                    for fn in tree.walk()):
        for sub in tree.find_all(exp.Select):
            if sub.args.get("distinct") and any(term.find(exp.Year,exp.Extract) for term in sub.selects):
                flags.add("event_key_projection")
    return sorted(flags)


def misplaced_fields(sql, catalog):
    """Return catalog-level diagnostics. No error text, cell values or undisclosed column names.

    Only inspect qualified direct references on physical tables. A CTE can
    introduce or rename any column, so never speculate from its alias.
    """
    from sqlglot import exp, parse_one
    from sqlglot.optimizer.scope import traverse_scope
    lookup={name.casefold():name for name in catalog}
    names={name:{c.casefold():c for c in meta['columns']} for name,meta in catalog.items()}
    report=[]
    for scope in traverse_scope(parse_one(sql, read="duckdb")):
        tables={alias.casefold():lookup[src.name.casefold()] for alias,(_,src) in scope.selected_sources.items()
                if isinstance(src,exp.Table) and not src.db and src.name.casefold() in lookup}
        for col in scope.columns:
            if not col.table or col.is_star:continue
            name=tables.get(col.table.casefold())
            field=col.name.casefold()
            if not name or field in names[name]:continue
            owners=[t for t,cols in names.items() if field in cols]
            if not owners or len(owners)>3:continue
            item={"absent_from":name,"known_field":names[owners[0]][field],"present_in":sorted(owners)}
            if item not in report:report.append(item)
            if len(report)==6:return report
    return report


def analysis_warnings(question, sql):
    """Soft checks for the meaning of statistical aggregates. Never force a threshold."""
    from sqlglot import exp, parse_one
    flags=set(measure_warnings(sql))
    if re.search(r"\bmarginal\s+(?:totals?|counts?|frequenc(?:y|ies))\b|边际(?:频数|总数|合计)",question,re.I):
        tree=parse_one(sql,read="duckdb")
        for clause in [*tree.find_all(exp.Where),*tree.find_all(exp.Having)]:
            cuts=[c for c in clause.find_all(exp.GT,exp.GTE,exp.LT,exp.LTE)
                  if any(isinstance(v,exp.Literal) and not v.is_string for v in (c.this,c.expression))]
            if len(cuts)>1:
                flags.add("contingency_margin")
                break
    return sorted(flags)


ADVICE={
    "contingency_margin":"A category's marginal total includes all outcomes in that category. Test the sum "
        "for eligibility. A threshold on each individual cell would discard legitimate categories with "
        "sparse or zero outcomes unless the request specifically requires separate cell cutoffs.",
    "threshold_on_metric_population": "The volume threshold counts the same filtered rows as the average. "
        "Check whether membership is measured on a larger population. If so, compute qualifying identifiers "
        "on that population first, separately aggregate measurable outcomes, and join by identifier.",
    "average_of_averages": "This averages previously computed averages. That weights every group equally, "
        "not each observation. Check the requested unit of observation before keeping the query.",
    "event_key_projection": "A DISTINCT projection to group and year can collapse multiple events in the "
        "same year to one. Preserve the event key or annual frequency."
}


def explain_empty(db, catalog, text, sql):
    """Probe a small set of equality filters. Only test literals already supplied by the caller.

    The model cannot use negative results to enumerate other strings. Comparisons
    are bound parameters on approved text fields, not parts of model-provided SQL.
    A folded match proposes a spelling check, never an automatic merge.
    """
    from sqlglot import exp, parse_one
    from sqlglot.optimizer.scope import traverse_scope
    tree = parse_one(sql, read="duckdb")
    candidates = []
    for scope in traverse_scope(tree):
        for condition in scope.expression.find_all(exp.EQ):
            if condition.find_ancestor(exp.Query) is not scope.expression:
                continue
            for lhs,rhs in [(condition.this,condition.expression),(condition.expression,condition.this)]:
                if not isinstance(rhs,exp.Literal) or not rhs.is_string:
                    continue
                raw = rhs.this
                if (not re.fullmatch(r"[\w .+-]{2,48}",raw) or
                        not re.search(r"(?<!\w)"+re.escape(raw)+r"(?!\w)",text,re.I)):
                    continue
                field = _column(scope,lhs,catalog)
                if field and (*field,raw) not in candidates:
                    candidates.append((*field,raw))
    if not candidates:
        return []
    report = []
    clock = Timer(3.0,db.interrupt)
    clock.daemon=True
    clock.start()
    try:
        for table,column,value in candidates[:3]:
            col = quote(column)
            hit,folded = db.execute(f"SELECT bool_or({col}=?),bool_or(lower(trim({col}))=lower(trim(?))) "
                                    f"FROM {quote(table)}",[value,value]).fetchone()
            if not hit:
                info=dict(table=table,column=column,
                          diagnosis="case_or_space_difference" if folded else "no_exact_or_folded_filter_hit")
                longer={q:span for q,span in _quoted(text).items() if len(q)>len(value) and re.search(
                    r"(?<!\w)"+re.escape(value)+r"(?!\w)",q,re.I)}
                if not folded and longer:
                    supported=[span for ok,span in zip(_checks(db,table,column,longer),longer.values(),strict=True) if ok]
                    if len(supported)==1:
                        info.update(diagnosis="full_quoted_phrase_found",request_range=list(supported[0]))
                report.append(info)
    finally:
        clock.cancel()
        clock.join()
    return report


def focus_guide(request, roles):
    """Explain the scope of count-like questions before a one-to-many roll-up."""
    if not roles:
        return ""
    msg = (" The parent population and detail measures have different grains. For an entity frequency "
           "or parent sum, decide which rows qualify first. Reduce eligible detail rows to the complete "
           "parent identifier before counting or totaling parents. Equal amounts may be separate payments.")
    if re.search(r"零|也要算|也算|仍计入|没有.{0,8}(?:按|计|也)|\b(?:include unmatched|even if no)\b",request,re.I):
        msg += (" If the request includes parents without eligible details, preserve them with a LEFT JOIN "
                "and keep child eligibility in its own subquery. A missing detail does not remove the parent.")
    if re.search(r"最后一|最新一|最早一|first per|last per|latest per",request,re.I):
        msg += (" For one event per entity apply the eligibility filter before ROW_NUMBER. "
                "Partition by the entire entity identity and follow all requested tie breakers.")
    return msg
