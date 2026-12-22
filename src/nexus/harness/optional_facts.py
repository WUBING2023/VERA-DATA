"""Verify the counting units of a candidate optional detail join before planning.

The reader still checks the model's complete statement. This module neither
grants a relationship nor chooses a business filter. Never send raw values or
the result of a count probe as a candidate answer.
"""
from dataclasses import dataclass

from ..algorithms.sql_checks import quote
from ..store import canonical, digest


@dataclass(frozen=True)
class GrainCheck:
    fragment: str
    unique_parent: str
    observed_child: str
    local: dict

    def description(self):
        evidence = dict(join=self.fragment, count_parents=self.unique_parent,
                        count_details=self.observed_child)
        return (
            "\nA locally tested candidate for keeping parents without eligible details: "
            + canonical(evidence)
            + ". This is a structural check, not a business definition. If these roles fit, "
              "use a single LEFT JOIN at detail grain. Apply parent eligibility to p only. "
              "Add detail eligibility with AND in ON, not WHERE. Count parents by the whole "
              "distinct tuple, details by a non-null detail key. For an average per detail "
              "use AVG on the eligible detail values directly; the unmatched case is NULL, "
              "not a zero measurement. Use a prior per-parent rollup instead for parent "
              "amounts or an explicitly equal-weighted mean of parent averages.")


def measure_optional(db, observed, pairs, metadata, sizes, *, validate, guard, run):
    """Prove both grains under the actual SQL equalities, including null extension.

    Caller passes only previously established scoped_pairs. No relationship is
    selected by a scoring heuristic. Any uncertainty leaves the normal path intact.
    """
    import duckdb
    from sqlglot.errors import SqlglotError
    if len(observed) != 2 or len(pairs) != 1:
        return None
    pair = pairs[0]
    parent, child, keys = pair["parent"], pair["detail"], pair["keys"]
    if ({parent,child} != set(observed) or set(sizes) != set(observed)
            or not 2 <= len(keys) <= 6 or not pair["repeated_keys"]):
        return None
    p_cols, d_cols = observed[parent]["columns"], observed[child]["columns"]
    if any(a not in p_cols or b not in d_cols or p_cols[a] != d_cols[b] for a,b in keys):
        return None
    left = ["p." + quote(a) for a,_ in keys]
    right = ["d." + quote(b) for _,b in keys]
    on = " AND ".join(a+" = "+b for a,b in zip(left,right))
    join = f"FROM {quote(parent)} AS p LEFT JOIN {quote(child)} AS d ON {on}"
    unique = "COUNT(DISTINCT (" + ", ".join(left) + "))"
    observed_count = "COUNT(" + right[0] + ")"
    probe = f"SELECT {unique} AS parents, {observed_count} AS details, COUNT(*) AS joined_rows {join}"
    try:
        sql, refs = guard(db,probe,observed,aggregate_only=True)
        if {n.casefold() for n in refs} != {parent.casefold(),child.casefold()}:
            return None
        validate(sql,metadata)
        _, rows = run(db,sql)
    except (ValueError, SqlglotError, duckdb.Error):
        return None
    parents, details, expanded = rows[0]
    if (parents != sizes[parent] or details != sizes[child] or
            not 1 < pair["covered_keys"] <= parents or
            expanded != parents - pair["covered_keys"] + details):
        return None
    return GrainCheck(join,unique,observed_count,
                      dict(parent=parent,detail=child,parents=parents,details=details,
                           unmatched_parents=expanded-details,joined=expanded,
                           probe_sha256=digest(sql)))


def counted_detail(sql, detail, primary):
    """Identify a complete child PK counted through one nullable join.

    DuckDB treats (NULL,NULL) as a non-null tuple. A distinct count then
    includes a phantom detail in any group with an unmatched parent. Match
    only direct, complete key projections, never a grouping category or an
    expression chosen by the business. Require one named output and no
    population filters after aggregation.
    """
    if len(primary)<2 or "DISTINCT" not in sql or "LEFT" not in sql:
        return None
    from sqlglot import exp, parse_one
    from sqlglot.optimizer.scope import traverse_scope
    tree=parse_one(sql,read="duckdb")
    if (not isinstance(tree,exp.Select) or any(tree.args.get(k) for k in
            ("limit","offset","having","qualify","distinct")) or tree.find(exp.Window)):
        return None
    joins=list(tree.find_all(exp.Join))
    if len(joins)!=1 or joins[0].side!="LEFT":
        return None
    target={x.casefold() for x in primary}
    exports={}
    matches=[]
    for level in traverse_scope(tree):
        node=level.expression
        if not isinstance(node,exp.Select) or any(item.is_star for item in node.selects):
            return None
        right={j.this.alias_or_name.casefold() for j in node.args.get("joins",[]) if j.side=="LEFT"}
        refs={}
        for alias,(_,source) in level.selected_sources.items():
            alias=alias.casefold()
            if isinstance(source,exp.Table):
                cols=({x:(x,False) for x in target} if source.name.casefold()==detail.casefold() else {})
            else:
                cols=exports.get(id(source),{})
            refs[alias]={c:(field,nullable or alias in right) for c,(field,nullable) in cols.items()}

        def direct(column):
            if not isinstance(column,exp.Column) or column.is_star:
                return None
            name=column.table.casefold()
            if not name and len(refs)==1:
                name=next(iter(refs))
            return refs.get(name,{}).get(column.name.casefold())

        output={}
        for index,item in enumerate(node.selects):
            expr=item.unalias()
            binding=direct(expr)
            if binding:
                key=level.outer_columns[index] if index<len(level.outer_columns) else item.alias_or_name
                if key.casefold() in output:
                    return None
                output[key.casefold()]=binding
            if (node is not tree or not isinstance(item,exp.Alias) or not isinstance(expr,exp.Count)
                    or not isinstance(expr.this,exp.Distinct) or len(expr.this.expressions)!=1):
                continue
            key=expr.this.expressions[0]
            if not isinstance(key,exp.Tuple) or len(key.expressions)!=len(primary):
                continue
            if {direct(c) for c in key.expressions}=={(k,True) for k in target}:
                matches.append((index,expr,key.expressions[0]))
        exports[id(level)]=output
    if len(matches)!=1:
        return None
    idx,call,first=matches[0]
    where=exp.not_(exp.Is(this=first.copy(),expression=exp.Null()))
    call.replace(exp.Filter(this=call.copy(),expression=exp.Where(this=where)))
    return idx,tree.sql(dialect="duckdb",comments=False)


def verify_delta(before, after, index):
    """The only permissible change is removing at most one null key per group."""
    from collections import defaultdict
    from ..algorithms.sql_checks import require
    def groups(rows):
        by=defaultdict(list)
        for row in rows:
            by[tuple(x for i,x in enumerate(row) if i!=index)].append(row[index])
        return by
    old,new=groups(before),groups(after)
    require(len(before)==len(after) and old.keys()==new.keys(),"identity_scope")
    changed=0
    for key,counts in old.items():
        require(len(counts)==len(new[key]),"identity_scope")
        for a,b in zip(sorted(counts),sorted(new[key])):
            require(type(a)==type(b)==int and 0<=a-b<=1,"identity_scope")
            changed+=a-b
    return changed
