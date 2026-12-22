"""Verify a declared code/display pair on the rows entering a grouping.

No row values, label dictionary, answer templates or patient identifiers are
needed. The two policies are deliberately different: a documented registry
analysis can prefer the lossless finer partition; an ordinary user must decide
when there is a consequential, unspecified business choice. This module never
edits the submitted query. A caller may ask for a corrected plan.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from .sql_checks import checked_select, quote, require


@dataclass(frozen=True)
class Category:
    table: str
    code: str
    display: str
    # Optional columns that define the namespace of a code, never inferred
    # from a database's software version or from overlapping numeric values.
    scope: tuple[str, ...] = ()
    # Only supplied by a host that has checked this key for nulls and
    # uniqueness on the current version of the rows.
    row_key: tuple[str, ...] = ()


def _entity_reduction(scope, col, pair):
    """DISTINCT / GROUP BY retaining a whole measured key can't merge categories.

    Limit this proof to the direct source arm. An identically named key on
    the other side of a join, or half of a compound key, proves nothing.
    """
    if not pair.row_key or not isinstance(col, exp.Column):
        return False
    owner=scope.selected_sources.get(col.table)
    if not owner or not isinstance(owner[1],exp.Table) or owner[1].name.casefold()!=pair.table.casefold():
        return False
    node=scope.expression
    group=node.args.get("group")
    if group:
        if any(v for k,v in group.args.items() if k!="expressions"):
            return False
        projected=group.expressions
    elif node.args.get("distinct") and not node.args["distinct"].args.get("on"):
        projected=[e.unalias() for e in node.selects]
    else:
        return False
    direct={c.name.casefold() for c in projected if isinstance(c,exp.Column) and c.table==col.table}
    return {k.casefold() for k in pair.row_key}<=direct


def _projected(scope, col, pair):
    """Trace simple aliases to one relation, stopping at any unproved reduction."""
    path = []
    preserved = True
    while isinstance(col, exp.Column):
        entry = scope.selected_sources.get(col.table)
        if entry is None:
            return
        _, source = entry
        if isinstance(source, exp.Table):
            if source.name.casefold() != pair.table.casefold():
                return
            return col.name.casefold(), col.table, path, preserved
        node = source.expression
        if (not isinstance(node, exp.Select)
                or any(node.args.get(k) for k in ("qualify", "limit", "offset"))
                or any(e.find(exp.Window) for e in node.selects)):
            return
        candidates = [e for e in node.selects if e.alias_or_name == col.name]
        if len(candidates) != 1:
            return
        direct=candidates[0].unalias()
        reduced=(any(node.args.get(k) for k in ("distinct","group","having"))
                 or any(e.find(exp.AggFunc) for e in node.selects))
        if reduced and not _entity_reduction(source,direct,pair):
            # Keep tracing for ownership only. The outer grouping of this
            # category must not be silently certified by an inner grouping.
            preserved=False
        path.append((node, col.table))
        col = direct
        scope = source


def _probe(tree, scope, key, pair, *, project=False):
    """Build a count-only shadow. Carry missing companions through projection CTEs.

    Only the copied AST is modified. Never inspect an entire table instead
    of a failed scoped probe. Reject shadowing, set operations and non-simple
    projections. All predicates and all joins up to the group stay in place.
    """
    _, alias, path, _ = key
    fields = [pair.code, pair.display, *pair.scope]
    if project:
        fields.extend(pair.row_key)
    names = [f"__nx_pair_{i}" for i in range(len(fields))]
    require(not any(x.name.casefold() in names for x in tree.find_all(exp.Identifier)),
            "category_probe_collision")
    for node, outer in reversed(path):
        for k, projected in zip(fields, names, strict=True):
            source=exp.column(k, table=alias, quoted=True)
            if node.args.get("group"):
                # Every original identifier component is in this grouping.
                # The approved companion is constant across duplicates.
                source=exp.Min(this=source)
            node.append("expressions", exp.alias_(source, projected, quoted=True))
        fields = names
        alias = outer
    cols = [quote(alias) + "." + quote(k) for k in fields]
    measures=([col+" AS "+quote(key) for col,key in zip(cols,names,strict=True)]
              if project else _counts(cols))
    node = scope.expression
    if node is not tree:
        require(not node.args.get("with_") and not scope.is_correlated_subquery, "category_probe_scope")
        # Only preceding top-level CTEs are visible to a CTE being measured.
        owner = node.find_ancestor(exp.CTE)
        if tree.args.get("with_"):
            ctes = []
            for cte in tree.args["with_"].expressions:
                if cte is owner:
                    break
                ctes.append(cte.copy())
            require(owner is None or owner.parent is tree.args["with_"], "category_probe_scope")
            if ctes:
                node.set("with_", exp.With(expressions=ctes))
    for k in ("group", "order", "having", "limit", "offset", "distinct", "windows"):
        node.set(k, None)
    node.set("expressions", parse_one("SELECT "+",".join(measures), read="duckdb").selects)
    return node.sql(dialect="duckdb", comments=False)


def _counts(cols):
    code, display, *namespace = cols
    def valid(field):
        return (f"COALESCE(lower(trim(CAST({field} AS VARCHAR))), '') NOT IN "
                "('', 'unknown', 'n/a', 'na', 'null', 'not available', 'not reported', 'not applicable', "
                "'[unknown]', '[not available]', '[not reported]', '[not applicable]')")
    measures = [
        "count(*) AS observations",
        f"count(DISTINCT {code}) AS codes",
        f"count(DISTINCT {display}) AS displays",
        f"count(DISTINCT ({code},{display})) AS pairs",
        f"count(*) FILTER (WHERE NOT ({valid(code)})) AS missing_codes",
        f"count(*) FILTER (WHERE NOT ({valid(display)})) AS missing_displays",
    ]
    for i, field in enumerate(namespace):
        measures.extend([f"count(DISTINCT {field}) AS scopes_{i}",
                         f"count(*) FILTER (WHERE NOT ({valid(field)})) AS missing_scope_{i}"])
    return measures


def _qualified(sql, catalog):
    checked_select(sql, "duckdb", catalog)
    schema = {k: {f: "VARCHAR" for f in v["columns"]} for k, v in catalog.items()}
    # Use qualification only to locate columns. Never cast source data based on
    # this placeholder type schema; DuckDB reads the original typed values.
    return qualify(parse_one(sql, read="duckdb"), dialect="duckdb", schema=schema)


def _groups(tree,pair):
    candidates = []
    targets = {pair.code.casefold(): "code", pair.display.casefold(): "display"}
    scopes=list(traverse_scope(tree))
    relevant={id(scopes[-1])}
    for scope in reversed(scopes):
        if id(scope) not in relevant:
            continue
        relevant.update(id(owner) for _,owner in scope.selected_sources.values() if not isinstance(owner,exp.Table))
        node = scope.expression
        group = node.args.get("group")
        if not group or not isinstance(node, exp.Select):
            continue
        if node.args.get("qualify") or any(v for k,v in group.args.items() if k != "expressions"):
            continue
        found = []
        for expr in group.expressions:
            key = _projected(scope, expr, pair)
            if key and key[0] in targets and not key[3]:
                return []
            # A directory may have the category code itself as its row key.
            # That is the requested grouping, not an intermediate visit rollup.
            category_key=bool(key and len(pair.row_key)==1 and pair.row_key[0].casefold()==key[0])
            if key and key[0] in targets and (category_key or not _entity_reduction(scope,expr,pair)):
                found.append(key)
        if found:
            if len({(k[1], tuple(alias for _,alias in k[2])) for k in found}) != 1:
                return []
            candidates.append((scope,found[0],sorted({targets[k[0]] for k in found})))
    return candidates


def inspect(sql, catalog, pair, count_row):
    """One pre-aggregation measurement, or None when provenance isn't provable.

    count_row must enforce the host's original SQL access and resource limits.
    """
    require(pair.table in catalog and {pair.code,pair.display,*pair.scope,*pair.row_key}
            <= set(catalog[pair.table]["columns"]), "unknown_category_fields")
    tree = _qualified(sql, catalog)
    if not isinstance(tree, exp.Select) or any(tree.find_all(exp.SetOperation)):
        return
    candidates=_groups(tree,pair)
    if not candidates or len(candidates)>4:
        return
    grouped=sorted({v for _,_,roles in candidates for v in roles})
    if len(candidates)==1:
        scope,key,_=candidates[0]
        query=_probe(tree,scope,key,pair)
    else:
        if not pair.row_key or len(grouped)!=1:
            return
        # A visit count and a delay mean may use different denominators.
        # Check category membership over the union of participating source
        # identities without altering either reduction in the actual query.
        arms=[]
        for index in range(len(candidates)):
            copy=tree.copy()
            scope,key,_=_groups(copy,pair)[index]
            arms.append("("+_probe(copy,scope,key,pair,project=True)+")")
        fields=[quote(f"__nx_pair_{i}") for i in range(2+len(pair.scope))]
        query="SELECT "+",".join(_counts(fields))+" FROM ("+" UNION ".join(arms)+") AS nx_combined"
    checked_select(query, "duckdb", catalog)
    numbers = tuple(int(i) for i in count_row(query))
    require(len(numbers)==6+2*len(pair.scope) and min(numbers)>=0, "invalid_category_measurement")
    rows, codes, displays, pairs, missing_codes, missing_displays, *namespace = numbers
    require(max(codes,displays) <= pairs <= rows and max(missing_codes,missing_displays)<=rows,
            "invalid_category_measurement")
    if not rows:
        return
    nonuniform = [k for i,k in enumerate(pair.scope) if namespace[2*i:2*i+2] != [1,0]]
    if nonuniform:
        relation = "mixed_namespaces"
    elif missing_codes or missing_displays:
        relation = "incomplete"
    elif codes == displays == pairs:
        relation = "one_to_one"
    elif codes == pairs and codes > displays:
        relation = "code_refines_display"
    elif displays == pairs and displays > codes:
        relation = "display_refines_code"
    else:
        relation = "overlap"
    return dict(table=pair.table,code=pair.code,display=pair.display,grouped=grouped,
                branches=len(candidates),population="source_identities" if len(candidates)>1 else "input_rows",
                rows=rows,codes=codes,displays=displays,pairs=pairs,
                missing_codes=missing_codes,missing_displays=missing_displays,
                nonuniform=nonuniform,relation=relation,probe_sha256=sha256(query.encode()).hexdigest())


def decide(check, requested=None, *, prefer_lossless_code=False):
    """A partition test can refute a grouping, but cannot certify its meaning."""
    require(requested in (None, "code", "display"), "invalid_category_role")
    if not check:
        return "category_unverified" if requested else None
    relation = check["relation"]
    if not requested:
        if prefer_lossless_code:
            requested = "code" if relation == "code_refines_display" else "display"
        elif relation == "one_to_one":
            return None
        else:
            return "category_choice_needed"
    if requested == "code" and (check["nonuniform"] or check["missing_codes"]):
        return "category_code_incomplete"
    if check["grouped"] != [requested]:
        return "category_use_"+requested
    return None
