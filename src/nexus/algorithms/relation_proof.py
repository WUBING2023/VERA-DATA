"""Bounded checks over declared identities. No task names, row values or benchmark dependencies."""
from collections import Counter, defaultdict
import re
from decimal import Decimal, InvalidOperation
from itertools import combinations

from sqlglot import exp, parse_one

from .sql_checks import checked_select,quote,require


def repeated_filter(sql, catalog, scalar):
    """Detect a multiplying inner join back to the same fact.

    A filter-only CTE's keys all exist on the unrestricted side by
    construction. Probe those keys instead of executing the expansion.
    Do not infer repetition from equal amounts or unrelated relations.
    """
    from sqlglot.optimizer.scope import traverse_scope
    if "join" not in sql.casefold() or not re.search(r"\b(?:sum|avg)\s*\(",sql,re.I):
        return
    tree=parse_one(sql,read="duckdb")
    for scope in traverse_scope(tree):
        stmt=scope.expression
        joins=stmt.args.get("joins",[])
        if (not isinstance(stmt,exp.Select) or not stmt.args.get("from_") or len(joins)!=1
                or stmt.args.get("where") or stmt.args.get("qualify")):
            continue
        link=joins[0]
        left=stmt.args["from_"].this
        if (not isinstance(left,exp.Table) or link.side or link.kind not in ("","INNER")
                or not isinstance(link.this,exp.Table) or not link.args.get("on")):
            continue
        a,b=left.alias_or_name,link.alias_or_name
        l=scope.selected_sources.get(a,(None,None))[1]
        r=scope.selected_sources.get(b,(None,None))[1]
        # The filtered projection can be on EITHER side of an inner join.
        # Normalize the roles, not the original SQL. A derived measure on both
        # sides (or two different relations) is outside this proof.
        if isinstance(r,exp.Table) and l is not None and not isinstance(l,exp.Table):
            a,b,l,r=b,a,r,l
        if not isinstance(l,exp.Table) or r is None or isinstance(r,exp.Table):
            continue
        filtered=r.expression
        if (not isinstance(filtered,exp.Select) or len(r.selected_sources)!=1 or not filtered.args.get("where")
                or any(filtered.args.get(k) for k in ("joins","group","limit","offset","qualify","having"))
                or filtered.find(exp.Window,exp.Unnest,exp.Subquery)):
            continue
        origin=next(iter(r.selected_sources.values()))[1]
        if not isinstance(origin,exp.Table) or origin.name.casefold()!=l.name.casefold():
            continue
        if not any(isinstance(f.this,exp.Column) and f.this.table.casefold()==a.casefold()
                   and f.find_ancestor(exp.Select) is stmt for f in stmt.find_all(exp.Sum,exp.Avg)):
            continue
        direct={s.alias_or_name.casefold():s.unalias().name.casefold() for s in filtered.selects
                if isinstance(s.unalias(),exp.Column)}
        on=link.args["on"].unnest()
        parts=list(on.flatten()) if isinstance(on,exp.And) else [on]
        keys=[]
        for part in parts:
            if not isinstance(part,exp.EQ) or not all(isinstance(c,exp.Column) for c in (part.this,part.expression)):
                break
            pair={c.table.casefold():c.name for c in (part.this,part.expression)}
            if (set(pair)!={a.casefold(),b.casefold()}
                    or direct.get(pair[b.casefold()].casefold())!=pair[a.casefold()].casefold()):
                break
            keys.append(pair[b.casefold()])
        if len(keys)!=len(parts) or not keys:
            continue
        # A dimension projected by the filter can legitimately allocate the
        # same fact to different groups. A duplicate only counts as a
        # counterexample within the same key AND group. Reject no pairwise
        # computations or expressions involving values from the second side.
        dimensions=[]
        direct_usage=True
        for col in stmt.find_all(exp.Column):
            if (col.table.casefold()!=b.casefold() or col.find_ancestor(exp.Select) is not stmt
                    or col.find_ancestor(exp.Join) is link):
                continue
            if not (col.parent is stmt or
                    (isinstance(col.parent,exp.Alias) and col.parent.parent is stmt)
                    or (isinstance(col.parent,exp.Group) and col.parent.parent is stmt)
                    or (isinstance(col.parent,exp.Ordered) and isinstance(col.parent.parent,exp.Order)
                        and col.parent.parent.parent is stmt)):
                direct_usage=False
                break
            if col.name.casefold() not in {k.casefold() for k in keys+dimensions}:
                dimensions.append(col.name)
        if not direct_usage or any(d.casefold() not in direct for d in dimensions):
            continue
        fields=", ".join(quote(k) for k in keys+dimensions)
        guard=" AND ".join(quote(k)+" IS NOT NULL" for k in keys)
        probe=(f"SELECT count(*) FROM (SELECT {fields} FROM ({filtered.sql(dialect='duckdb',comments=False)}) "
               f"WHERE {guard} GROUP BY {fields} HAVING count(*)>1) AS repeated_keys")
        checked_select(probe,"duckdb",catalog)
        repeats=scalar(probe)
        require(type(repeats) is int and repeats>=0,"invalid_filter_count")
        if repeats:
            observation=dict(source=l.name,filtered_keys=keys,repeated_groups=repeats)
            if dimensions:
                observation["within_group"]=dimensions
            return observation


def repeated_membership(request, sql, catalog, scalar):
    """A unique parent counted twice *after* the requested event filters.

    Only inspect a bare count of members grouped by direct parent attributes.
    An unrelated DISTINCT in another CTE is no protection. Follow the actual
    count input and keep all time bounds and event predicates in the probe.
    """
    if not (re.search(r"\bjoin\b", sql, re.I) and re.search(r"\bcount\s*\(", sql, re.I)
            and re.search(
                r"(?:多少|几|统计|计算)[^。！？\n]{1,70}(?:出现过|发生过|至少有过|有过|存在至少一|至少一(?:次|条|笔|个))"
                r"|(?:how many|number of|count)\b.{1,95}\b(?:with|having|that (?:had|have))\s+(?:at least one|one or more)\b",
                request, re.I)):
        return
    # Do not reinterpret counts of detail occurrences or multiple measures.
    if re.search(r"(?:按|每)(?:条|笔|次).{0,8}(?:计数|计入|都算)|重复.{0,5}(?:也算|也计|照计)"
                 r"|(?:include|count)\s+(?:all\s+)?(?:duplicates|every occurrence)", request, re.I):
        return
    from sqlglot.optimizer.scope import build_scope
    root = build_scope(parse_one(sql, read="duckdb"))
    if not root or not isinstance(root.expression, exp.Select):
        return
    stmt = root.expression
    group = stmt.args.get("group")
    if not group or not group.expressions or any(v for k,v in group.args.items() if k != "expressions"):
        return
    cols = [e.unalias() for e in stmt.selects]
    counts = [c for c in cols if isinstance(c, exp.Count)]
    dims = [c for c in cols if isinstance(c, exp.Column)]
    if (len(counts) != 1 or not dims or len(cols) != len(dims)+1
            or not isinstance(counts[0].this, exp.Star) or counts[0].expressions
            or any(stmt.args.get(k) for k in ("distinct", "having", "qualify", "limit", "offset"))
            or {c.sql() for c in group.expressions} != {c.sql() for c in dims}):
        return
    source = root
    if not stmt.args.get("joins"):
        if len(root.selected_sources) != 1 or stmt.args.get("where"):
            return
        relation, source = next(iter(root.selected_sources.values()))
        if isinstance(source, exp.Table) or relation.alias_column_names:
            return
        inner = source.expression
        if (not isinstance(inner, exp.Select) or inner.args.get("group")
                or isinstance(inner.parent, exp.CTE) and inner.parent.alias_column_names
                or any(not isinstance(e.unalias(), exp.Column) for e in inner.selects)):
            return
        by_name = {e.alias_or_name.casefold():e.unalias() for e in inner.selects}
        if len(by_name) != len(inner.selects) or any(c.name.casefold() not in by_name for c in dims):
            return
        dims = [by_name[c.name.casefold()] for c in dims]
    base = source.expression
    joins = base.args.get("joins") or []
    if (len(joins) != 1 or len(source.selected_sources) != 2 or not base.args.get("from_")
            or any(base.args.get(k) for k in ("distinct", "having", "limit", "offset", "qualify", "sample"))
            or source.subquery_scopes or any(not isinstance(t, exp.Table) for _,t in source.selected_sources.values())):
        return
    left, edge = base.args["from_"].this, joins[0]
    if edge.side or edge.kind not in ("", "INNER") or not edge.args.get("on"):
        return
    a, b = left.alias_or_name.casefold(), edge.this.alias_or_name.casefold()
    if not a or not b or a == b or any(c.table.casefold() != a for c in dims):
        return
    on = edge.args["on"].unnest()
    keys = []
    for term in (on.flatten() if isinstance(on, exp.And) else [on]):
        term = term.unnest()
        if (not isinstance(term, exp.EQ)
                or not all(isinstance(c, exp.Column) for c in (term.this, term.expression))):
            return
        pair = {c.table.casefold(): c for c in (term.this, term.expression)}
        if set(pair) != {a,b}:
            return
        keys.append(pair[a])
    if not 1 <= len(keys) <= 8:
        return

    def repetitions(joined):
        projection = exp.Select(expressions=[c.copy() for c in keys])
        projection.set("from_", base.args["from_"].copy())
        if joined:
            projection.set("joins", [edge.copy()])
            if base.args.get("where"):
                projection.set("where", base.args["where"].copy())
        fields = ", ".join(c.sql(dialect="duckdb", comments=False) for c in keys)
        query = projection.sql(dialect="duckdb", comments=False)
        probe = (f"SELECT count(*) FROM ({query} GROUP BY {fields} HAVING count(*) > 1) AS duplicated")
        checked_select(probe, "duckdb", catalog)
        value = scalar(probe)
        require(type(value) is int and value >= 0, "invalid_filter_count")
        return value

    if repetitions(False):
        return
    if repeated := repetitions(True):
        return dict(source=left.name, keys=[k.name for k in keys], repeated_groups=repeated)


def scope_facts(tables):
    """Give the planner actual identity roles and multiplicities, never examples or key values."""
    axes = {}
    for name, table in tables.items():
        roles = defaultdict(list)
        for c, f in table.fields.items():
            if f.namespace:
                roles[f.namespace].append(c)
        axes[name] = {k:v[0] for k,v in roles.items() if len(v)==1}
    def counts(name, cols):
        keys = (tuple(row["data"][k] for k in cols) for row in tables[name].records)
        return Counter(k for k in keys if all(v is not None and str(v).strip() for v in k))
    facts=[]
    for left,right in combinations(sorted(tables),2):
        axes_in_common = sorted(axes[left].keys() & axes[right].keys())
        if not axes_in_common:
            continue
        ls,rs = ([axes[t][n] for n in axes_in_common] for t in (left,right))
        a,b = counts(left,ls),counts(right,rs)
        shared = a.keys() & b.keys()
        facts.append(dict(left=left,right=right,paired_columns=list(zip(ls,rs)),
                     common_keys=len(shared),left_multiple=sum(a[k]>1 for k in shared),
                     right_multiple=sum(b[k]>1 for k in shared),
                     joined_rows=sum(a[k]*b[k] for k in shared)))
    return facts


def decimal_scale(sql):
    """DuckDB '/' always yields a float. Keep base-ten scaling exact on integer/decimal operands."""
    tree = parse_one(sql,read="duckdb")
    changes = 0
    for part in list(tree.find_all(exp.Div)):
        bound = part.expression
        if not isinstance(bound,exp.Literal) or bound.is_string or not part.this.find(exp.Column):
            continue
        try:
            divisor = Decimal(bound.this)
        except InvalidOperation:
            continue
        if divisor not in {Decimal(10**n) for n in range(1,9)}:
            continue
        multiplier = exp.Literal.number(format(Decimal(1)/divisor,"f"))
        part.replace(exp.Paren(this=exp.Mul(this=exp.Paren(this=part.this.copy()),expression=multiplier)))
        changes += 1
    return (tree.sql(dialect="duckdb", comments=False) if changes else sql),changes


def _before(select):
    """Only copy visible predecessors. Never rerun a later CTE as an input to its own audit."""
    ctes = []
    child = select
    while child:
        clause = child.args.get("with_")
        if clause:
            ctes[0:0] = [c.copy() for c in clause.expressions]
        owner = child.find_ancestor(exp.CTE)
        if owner is not None:
            visible = owner.parent.expressions
            ctes[0:0] = [c.copy() for c in visible[:next(i for i,c in enumerate(visible) if c is owner)]]
            child = owner.parent.parent
            if child is not None:
                child = child.find_ancestor(exp.CTE)
        else:
            break
    if ctes:
        return exp.With(expressions=ctes)


def missing_identities(db, select, index, left_names, right_name):
    """Compare distinct parent identities before and after the actual ON/WHERE.

    Restrict the comparison to the existing, authorized join prefix. This is
    important even for LEFT JOIN: predicates applied later can discard a
    parent that has only ineligible details. Duplicate detail rows must not
    cancel a missing parent. Only the number of lost identities is returned.
    """
    joins=select.args["joins"]
    join=joins[index]
    keys=[]
    if join.args.get("using") and len(left_names)==1:
        keys=[exp.column(c.name,table=next(iter(left_names)),quoted=True) for c in join.args["using"]]
    on=join.args.get("on")
    if on is not None:
        for item in on.flatten() if isinstance(on,exp.And) else (on,):
            pred=item.unnest()
            if not isinstance(pred,exp.EQ):
                continue
            for a,b in ((pred.this,pred.expression),(pred.expression,pred.this)):
                if (isinstance(a,exp.Column) and isinstance(b,exp.Column)
                        and a.table.casefold() in left_names and b.table.casefold()==right_name):
                    keys.append(a.copy())
    if not keys:
        return None

    def relation(upto, projections):
        statement=exp.Select(expressions=projections)
        statement.set("from_",select.args["from_"].copy())
        statement.set("joins",[j.copy() for j in joins[:upto]])
        return statement

    where=select.args.get("where")
    parents, during=[],[]
    right_fields=None
    if where:
        for term in where.this.flatten() if isinstance(where.this,exp.And) else (where.this,):
            owners={c.table.casefold() for c in term.find_all(exp.Column)}
            if owners - left_names - {right_name,""}:
                # A later join's filter is outside the proof for this edge.
                continue
            uses_detail=right_name in owners
            if "" in owners:
                if right_fields is None:
                    # Resolve bare column references from the same authorized
                    # query prefix. LIMIT 0 exposes schema only.
                    star=exp.Column(this=exp.Star(),table=exp.to_identifier(right_name,quoted=True))
                    probe=relation(index+1,[star]).limit(0)
                    probe.set("with_",_before(select))
                    right_fields={r[0].casefold() for r in db.execute(
                        probe.sql(dialect="duckdb",comments=False)).description}
                uses_detail |= any(not c.table and c.name.casefold() in right_fields
                                   for c in term.find_all(exp.Column))
            if not uses_detail:
                parents.append(term.copy())
            during.append(term.copy())
    if join.side=="LEFT" and len(parents)==len(during):
        return 0
    before=relation(index,[k.copy() for k in keys])
    after=relation(index+1,keys)
    for stmt,filters in ((before,parents),(after,during)):
        if filters:
            stmt.set("where",exp.Where(this=exp.and_(*filters)))
    delta=exp.Except(this=before,expression=after,distinct=True)
    query=exp.select(exp.Count(this=exp.Star())).from_(delta.subquery())
    query.set("with_",_before(select))
    return db.execute(query.sql(dialect="duckdb",comments=False)).fetchone()[0]


def probe_join(db, select, index, left_names, right_name, right_key, shared, observations):
    """Measure duplication before aggregation without sending rows to the planner.

    A SUM from the parent side is unsafe if one parent acquires multiple
    matching children. Count matches with an outer join so omissions do not
    cancel duplicates. Also reject a wholly disconnected declared lookup.
    """
    require(index < 8 and len(observations)<12,"join_complexity")
    joins = select.args["joins"]
    join = joins[index]
    require(join.side not in {"RIGHT","FULL"} and join.kind not in {"ANTI","SEMI"},"join_shape")
    def probe(with_right):
        t = exp.Select(expressions=[exp.Count(this=exp.Star())])
        t.set("from_",select.args["from_"].copy())
        t.set("with_",_before(select))
        chain=[j.copy() for j in joins[:index]]
        if with_right:
            edge = join.copy()
            edge.set("kind",None)
            edge.set("side","LEFT")
            chain.append(edge)
            t.append("expressions",exp.Count(this=exp.column(right_key,table=right_name,quoted=True)))
        t.set("joins",chain)
        return db.execute(t.sql(dialect="duckdb",comments=False)).fetchone()
    (before,) = probe(False)
    joined,matched = probe(True)
    # An aggregate of a value from an earlier relation can multiply even if
    # the final GROUP BY is unique. Conservatively flag unqualified amounts.
    parent_sum = any(
        not c.table or c.table.casefold() in left_names
        for term in select.selects for fn in term.find_all(exp.Sum,exp.Avg)
        if fn.find_ancestor(exp.Select) is select
        for c in fn.find_all(exp.Column))
    observations.append(dict(aliases=sorted(left_names),right=right_name,keys=sorted(shared),
                             before=before,matched_rows=matched,extra_rows=joined-before,
                             unmatched_rows=joined-matched))
    require(not (before and not matched), "empty_identity_join")
    require(not (parent_sum and joined>before), "duplicated_parent_amount")
