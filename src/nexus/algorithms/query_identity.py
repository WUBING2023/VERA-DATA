"""R47 entity safeguards shared by the offline and live SQL readers.

Call after syntax, input-policy and execution checks. Only a demonstrated
collapse or overcount on the *same* population can protect an incumbent.
"""
import re

from sqlglot import exp, parse_one


def projected_identity(left, right, n, pos, table, key):
    if (not left or not right or len(left) != n or len({r[pos] for r in left}) != n
            or len(left) <= len(right)):
        return None
    derived = {tuple(v for i, v in enumerate(row) if i != pos) for row in left}
    if right != derived:
        return None
    return dict(table=table, key_column=key, explicit_entities=n, projected_rows=len(right),
                original_keyed_rows=len(left))


def entity_count(population, revised, incumbent, candidate, address):
    if not population or population != revised or any(v[0] is None for v in population):
        return None
    if incumbent != {(len(population),)} or not candidate or len(candidate) != 1:
        return None
    return count_gap(address, len(population), next(iter(candidate))[0])


def count_gap(address, distinct, observed):
    """A row count is not an entity count when a known identifier repeats."""
    if type(observed) is not int or type(distinct) is not int or observed <= distinct:
        return None
    return dict(entity_key=list(address), distinct_entities=distinct, candidate_count=observed)


def _visible_keys(tree,primary):
    """Resolve a direct primary-key projection through ordinary filtered CTEs."""
    from sqlglot.optimizer.scope import traverse_scope
    exported={}
    for scope in traverse_scope(tree):
        inputs={}
        for alias,(_,source) in scope.selected_sources.items():
            if isinstance(source,exp.Table):
                entries={k:(source.name,k) for t,k in primary if t==source.name.casefold()}
            else:
                entries=exported.get(id(source),{})
            inputs[alias.casefold()]=entries
        if scope.expression is tree:
            return inputs
        query=scope.expression
        if (not isinstance(query,exp.Select) or scope.outer_columns or len(inputs)!=1 or
                any(query.args.get(k) for k in ("group","having","qualify","distinct","joins"))):
            continue
        alias,fields=next(iter(inputs.items()))
        columns={}
        for term in query.expressions:
            col=term.unalias()
            if (isinstance(col,exp.Column) and col.name.casefold() in fields and
                    (not col.table or col.table.casefold()==alias)):
                columns[term.alias_or_name.casefold()]=fields[col.name.casefold()]
        exported[id(scope)]=columns
    return {}


def inspect_counts(question, sql, primary, read):
    """Verify flat counts at their actual grouping grain, even without a model revision.

    Never guess which side of a join COUNT(*) refers to. Only compare a measured
    single-column identity or a single input with a verified primary key.
    """
    if not primary:
        return []
    tree=parse_one(sql,read="duckdb")
    if (not isinstance(tree,exp.Select) or any(tree.args.get(k) for k in (
            "distinct","qualify","offset","limit")) or tree.find(exp.Subquery,exp.Window)):
        return []
    tables=_visible_keys(tree,primary)
    checks=[]
    for i,node in enumerate(tree.expressions):
        expr=node.unalias()
        if not isinstance(expr,exp.Count) or expr.expressions:
            continue
        wants_distinct=isinstance(expr.this,exp.Distinct)
        if wants_distinct and len(expr.this.expressions)!=1:
            continue
        key=expr.this.expressions[0] if wants_distinct else expr.this
        if isinstance(key,exp.Star) and len(tables)==1:
            alias,fields=next(iter(tables.items()))
            if len(fields)!=1:
                continue
            key=exp.column(next(iter(fields)),table=alias,quoted=True)
        if not isinstance(key,exp.Column) or not tables or (len(tables)>1 and not key.table):
            continue
        source=tables.get(key.table.casefold() if key.table else next(iter(tables)),{})
        if key.name.casefold() not in source:
            continue
        table,origin=source[key.name.casefold()]
        # Add control aggregates to the same SELECT. This keeps WHERE,
        # grouping positions and HAVING fixed. No per-entity data is returned.
        probe=tree.copy()
        probe.append("expressions",exp.Count(this=key.copy()).as_(f"__nx_n{i}"))
        probe.append("expressions",exp.Count(this=exp.Distinct(expressions=[key.copy()])).as_(f"__nx_u{i}"))
        results=read(probe.sql(dialect="duckdb"))
        gaps=sum(count_gap((table,origin),row[-1],row[-2]) is not None for row in results)
        unique_required=bool(re.search(
            r"去重|不重复|唯一|独立[的个]|不同(?:的)?(?:编号|客户|订单|人|账号|工单)|\b(?:unique|distinct)\b",
            question,re.I))
        checks.append(dict(column=i+1,table=table,identifier=origin,groups=len(results),
                           groups_with_fanout=gaps,count_distinct=wants_distinct,
                           unsafe=bool(gaps and not wants_distinct and unique_required)))
        if len(checks)>=4:
            break
    return checks


def _table_of(column, tree, primary):
    names = [t.name for t in tree.find_all(exp.Table)
             if (not column.table or column.table.casefold() == t.alias_or_name.casefold())
             and (t.name.casefold(), column.name.casefold()) in primary]
    return names[0] if len(names) == 1 else None


def verify_revision(question, original, changed, primary, read):
    """Guard a revision on the same flat join. Subqueries require separate evidence."""
    if not primary or original == changed:
        return None
    first, last = [parse_one(txt, read="duckdb") for txt in (original, changed)]
    if any(not isinstance(t, exp.Select) or any(t.args.get(k) for k in (
            "group", "having", "order", "limit", "offset", "distinct", "with_"))
            or t.find(exp.Subquery) for t in (first, last)):
        return None
    def stripped(t):
        q = t.copy()
        q.set("expressions", [exp.Star()])
        return q
    if stripped(first) != stripped(last):
        return None
    aa, bb = [[e.unalias() for e in t.expressions] for t in (first, last)]
    if len(aa) == len(bb)+1 and bb and not any(e.find(exp.AggFunc) for e in aa+bb):
        for node in first.find_all(exp.In):
            key = node.this
            if not isinstance(key, exp.Column) or not (table := _table_of(key, first, primary)):
                continue
            literals = [x.this for x in node.expressions if isinstance(x, exp.Literal)]
            if not 2 <= len(literals) == len(node.expressions) <= 10 or len(set(literals)) != len(literals):
                continue
            if not all(v in question for v in literals):
                continue
            if aa.count(key) != 1:
                continue
            at = aa.index(key)
            if aa[:at]+aa[at+1:] == bb:
                return projected_identity(read(original), read(changed), len(literals), at, table, key.name)
    if (len(aa) != 1 or len(bb) != 1 or not isinstance(aa[0], exp.Count)
            or not isinstance(bb[0], exp.Count) or not isinstance(aa[0].this, exp.Distinct)
            or isinstance(bb[0].this, exp.Distinct) or len(aa[0].this.expressions) != 1):
        return None
    key = aa[0].this.expressions[0]
    if not isinstance(key, exp.Column) or not (table := _table_of(key, first, primary)):
        return None
    if (not re.search(r"多少|几[名位个家种]|数量|人数|总数|多少|how many|number of|count", question, re.I)
            or re.search(r"行数|次数|记录数|条记录|rows|events|occurrences|records", question, re.I)):
        return None
    population = stripped(first)
    population.set("expressions", [key.copy()])
    population.set("distinct", exp.Distinct())
    members = read(population.sql(dialect="duckdb"))
    # Identical FROM, JOIN and WHERE subtrees already established.
    return entity_count(members, members, read(original), read(changed), [table, key.name])
