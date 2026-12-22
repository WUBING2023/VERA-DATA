"""A COUNT(DISTINCT ...) cannot generally be added across groups.

Prove on the exact eligible groups that a declared global identifier is
present and single-valued before carrying it to a coarser grain. No new
join or identifier namespace is inferred. Do not export the member column.
"""
from collections import Counter
import re

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope

from ..store import digest
from .nested_counts import global_id


ADVICE = ("Distinct counts over different groups may contain the same entity. "
          "Keep the requested entity identifier through the eligibility calculation and count it "
          "distinctly at the requested final grain. Do not sum counts of distinct members from smaller "
          "groups. Preserve eligibility and all other measures. Do not change the scope of local numbers.")


def _origin(scope,column):
    """Require a direct unmodified physical field through every projection."""
    while isinstance(column,exp.Column):
        choices=[ref for name,(_,ref) in scope.selected_sources.items()
                 if not column.table or column.table.casefold()==name.casefold()]
        if len(choices)!=1:
            return
        source,=choices
        if isinstance(source,exp.Table):
            return (source.name.casefold(),column.name.casefold())
        if source.outer_columns or not isinstance(source.expression,exp.Select):
            return
        selected=[x for x in source.expression.selects
                  if x.alias_or_name.casefold()==column.name.casefold()]
        if len(selected)!=1:
            return
        scope,column=source,selected[0].unalias()


def _named_distinct(request,output):
    if not output:
        return False
    label=re.escape(output)
    return bool(re.search(r"(?:去重|独立|不重复|不同|唯一)[\u3400-\u9fff]{0,12}\s*(?:为|写作|记为|AS)?\s*"
                          +label+r"(?![A-Za-z0-9_])|\b(?:distinct|unique)\s+(?:\w+\s+){0,4}"+label+r"\b",
                          request,re.I) or (output in request and re.fullmatch(r"(?:去重|不重复|独立|唯一).{1,20}",output)))


def correct(request,statement,names,rows,tables,workspace,aliases,read):
    """read must enforce the original SQL, physical source, join and execution guards."""
    if (not rows or not re.search(r"去重|独立|不重复|不同|唯一|\b(?:distinct|unique)\b",request,re.I)
            or re.search(r"分别去重.{0,15}(?:合计|之和|相加|求和)|去重.{0,15}(?:之和|相加|求和)|"
                         r"\bsum of (?:the )?(?:distinct|unique)\b",request,re.I)
            or not re.search(r"\bSUM\s*\(",statement,re.I)
            or not re.search(r"\bCOUNT\s*\(\s*DISTINCT\b",statement,re.I)):
        return
    globals_={(aliases[t].casefold(),c.casefold()) for t,data in tables.items() for c,f in data.fields.items()
              if f.namespace and f.type in ("text","integer")
              and global_id(getattr(workspace.sources[t],"labels",{}).get(c,""))}
    root=parse_one(statement,read="duckdb")
    if not isinstance(root,exp.Select) or any(root.args.get(k) for k in
            ("where","having","limit","offset","joins","qualify","distinct")) or root.find(exp.Window):
        return
    scopes=list(traverse_scope(root))
    if not scopes or len(scopes[-1].selected_sources)!=1:
        return
    _,source=next(iter(scopes[-1].selected_sources.values()))
    if isinstance(source,exp.Table) or source.outer_columns or not isinstance(source.expression,exp.Select):
        return
    inner=source.expression
    if not inner.args.get("group") or any(inner.args.get(k) for k in ("distinct","limit","offset","qualify")):
        return
    if any(k and k!="expressions" and v for k,v in inner.args["group"].args.items()):
        return
    candidates=[]
    for i,term in enumerate(root.expressions):
        agg=term.unalias()
        if not (isinstance(agg,exp.Sum) and isinstance(agg.this,exp.Column)
                and isinstance(term,exp.Alias) and _named_distinct(request,term.alias)):
            continue
        selected=[x.unalias() for x in inner.selects if x.alias_or_name.casefold()==agg.this.name.casefold()]
        if len(selected)!=1:
            continue
        counter,=selected
        if not (isinstance(counter,exp.Count) and isinstance(counter.this,exp.Distinct)
                and len(counter.this.expressions)==1):
            continue
        identifier=counter.this.expressions[0]
        origin=_origin(source,identifier)
        candidates.append((i,agg,identifier,origin))
    if not candidates:
        return
    if len(candidates)!=1 or candidates[0][-1] not in globals_ or any(
            term in statement.casefold() for term in ("__nx_once","__nx_empty","__nx_bad","__nx_unioned")):
        # A suspected double count is not proof of global identity. Never resolve
        # a local ID collision by silently treating it as a global patient ID.
        return None,{"problem":"unproven_group_membership"}
    idx,agg,identifier,origin=candidates[0]
    # Preserve the original eligibility (including HAVING) and group cardinality.
    # The extra column is only consumed by a DISTINCT aggregate, never by the user.
    inner.append("expressions",exp.Min(this=identifier.copy()).as_("__nx_once"))
    distinct=exp.Count(this=exp.Distinct(expressions=[exp.column("__nx_once")]))
    probe=root.copy()
    before=list(traverse_scope(probe))[-1]
    _,child=next(iter(before.selected_sources.values()))
    text=exp.cast(identifier.copy(),"VARCHAR")
    usable=exp.and_(exp.NEQ(this=text.copy(),expression=exp.Literal.string("")),
                    exp.EQ(this=text.copy(),expression=exp.Trim(this=text)))
    invalid=exp.Case().when(usable,exp.Literal.number(0)).else_(exp.Literal.number(1))
    child.expression.append("expressions",exp.Sum(this=invalid).as_("__nx_empty"))
    valid=exp.and_(exp.EQ(this=agg.this.copy(),expression=exp.Literal.number(1)),
                   exp.EQ(this=exp.column("__nx_empty"),expression=exp.Literal.number(0)))
    failure=exp.Case().when(valid,exp.Literal.number(0)).else_(exp.Literal.number(1))
    probe.append("expressions",exp.Sum(this=failure).as_("__nx_bad"))
    probe.append("expressions",distinct.copy().as_("__nx_unioned"))
    cols,test=read(probe.sql(dialect="duckdb"))
    proof={"field":names[idx],"origin":list(origin),"before":digest(statement),"groups":len(rows)}
    if (list(cols[:-2])!=list(names) or Counter(r[:-2] for r in test)!=Counter(rows)
            or any(r[-2]!=0 or r[idx] is None or r[-1]>r[idx] for r in test)):
        return None,{**proof,"problem":"unproven_group_membership"}
    changed=sum(r[-1]!=r[idx] for r in test)
    proof.update(groups_with_overlap=changed,overcount=sum(r[idx]-r[-1] for r in test))
    if not changed:
        return (statement,names,rows),proof
    agg.replace(distinct)
    revision=root.sql(dialect="duckdb")
    new_names,revised=read(revision)
    expected=Counter(r[:idx]+(r[-1],)+r[idx+1:-2] for r in test)
    if list(new_names)!=list(names) or Counter(revised)!=expected:
        return None,{**proof,"problem":"changed_other_measures"}
    return (revision,new_names,revised),{**proof,"after":digest(revision)}
