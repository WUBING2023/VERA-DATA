"""Bounded AST repairs. Inputs are the current request, its allowed catalog,
and aggregate checks measured on this snapshot. Nothing here executes SQL.
"""
from __future__ import annotations

import re

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope

from .sql_checks import checked_select


def _checked(tree, catalog):
    result=tree.sql(dialect="duckdb")
    checked_select(result,"duckdb",catalog)
    return result


def bind_prefix(sql, catalog):
    """Repair a renderer prefix only on a unique, previously unresolved table.

    Retain the old identifier as an alias for any qualified columns. Never
    cross an explicit schema, resolve a CTE as a table, or widen the catalog.
    """
    if not re.search(r"(?i)(?<!\w)nx_",sql):
        return
    tree=parse_one(sql, read="duckdb")
    visible={k.casefold():k for k in catalog}
    if len(visible)!=len(catalog):
        return
    ctes={w.alias.casefold() for w in tree.find_all(exp.CTE)}
    changes=[]
    for scope in traverse_scope(tree):
        occupied={t.name.casefold() for t in scope.tables}
        for _,table in scope.selected_sources.values():
            if not isinstance(table,exp.Table) or table.name.casefold() in visible:
                continue
            name=table.name.casefold()
            if table.catalog or table.db or not isinstance(table.this,exp.Identifier) or name in ctes:
                return
            stem=name[3:] if name.startswith("nx_") else "nx_"+name
            if stem not in visible or stem in ctes or stem in occupied:
                return
            if not table.args.get("alias"):
                table.set("alias",exp.TableAlias(this=table.this.copy()))
            table.set("this",exp.to_identifier(visible[stem],quoted=True))
            changes.append((name,visible[stem]))
    if changes and len(set(changes))==1:
        return _checked(tree,catalog)


def _conjuncts(x):
    x=x.unnest()
    if isinstance(x,exp.And):
        yield from _conjuncts(x.this)
        yield from _conjuncts(x.expression)
    else:
        yield x


def _description(request, inventory):
    """Only support the descriptive form measured by attribution.purchase_terms."""
    from .attribution import purchase_spans
    spans=purchase_spans(request)
    if not spans or len(inventory)!=1 or not inventory[0]["is_list"]:
        return
    tests=inventory[0]["terms"]
    if [tuple(t["span"]) for t in tests]!=spans:
        return
    observed, absent=set(),set()
    for test,(a,b) in zip(tests,spans,strict=True):
        word=request[a:b]
        if test["present"]:
            observed.add(word.lower())
        else:
            absent.add(word.lower())
    # A vague single common noun cannot identify the merchandise. Reject
    # unsupported material qualifiers and modifiers, including colors, brand
    # names, negations and required properties. A generic category suffix
    # may be implicit in a product's catalog title.
    if not observed or not absent or observed & absent:
        return
    if len(observed)<2 and not any(request[a:b].isupper() and request[a:b].lower() in observed
                                   for a,b in spans):
        return
    if not absent <= set(("device equipment machine appliance tool module unit kit gadget apparatus "
                          "accessory system product computing storage display processing networking "
                          "monitoring charging recording printing measuring interface software hardware").split()):
        return
    if any(request[a:b][0].isupper() and request[a:b].lower() in absent for a,b in spans):
        return
    return observed,absent


def described_purchase(request, sql, catalog, inventory):
    """Retry an empty conjunctive search as *one candidate*, never a certification.

    Each retained product must be unique before any sort/limit or rendering.
    The item key, buyer and time bounds must come from the model's own query.
    No ID, deadline or observed token is rewritten. Decline other SQL shapes.
    """
    words=_description(request,inventory)
    if not words:
        return
    observed,absent=words
    table,field=inventory[0]["table"],inventory[0]["field"]
    if table not in catalog or not re.fullmatch(r"(?i)(?:item|product)_terms",field):
        return
    tree=parse_one(sql,read="duckdb")
    if (not isinstance(tree,exp.Select) or len(tree.expressions)!=1 or
            tree.find(exp.Or,exp.Not,exp.SetOperation,exp.Window,exp.Group,exp.Offset)):
        return
    key=field.split("_")[0].lower()+"_id"
    selected=tree.expressions[0].unalias()
    if not isinstance(selected,exp.Column) or selected.name.lower()!=key:
        return
    base=[t for s in traverse_scope(tree) for _,t in s.selected_sources.values() if isinstance(t,exp.Table)]
    if len(base)!=1 or base[0].name.lower()!=table.lower():
        return
    relation=base[0]
    target=relation.find_ancestor(exp.Select)
    where=target.args.get("where")
    if not where or target.args.get("limit") or target.args.get("qualify"):
        return
    conditions=list(_conjuncts(where.this))
    fields={c.name.lower() for term in conditions for c in term.find_all(exp.Column)}
    if not (fields & {"contact_id","customer_id","buyer_id","client_id"} and
            fields & {"purchased_at","purchase_date","order_date","ordered_at"}):
        return
    tokens={}
    for term in conditions:
        if not isinstance(term,exp.ArrayContains):
            continue
        col,lit=term.this,term.expression
        if (not isinstance(col,exp.Column) or col.name.casefold()!=field.casefold()
            or (col.table and col.table.casefold()!=relation.alias_or_name.casefold())
            or not isinstance(lit,exp.Literal) or not lit.is_string or lit.this in tokens):
            return
        tokens[lit.this]=term
    if tokens.keys()!=observed|absent:
        return
    for word in absent:
        tokens[word].replace(exp.true())
    # Also guard uniqueness at the *source grain*. An outer LIMIT or an
    # arbitrary filter in another CTE cannot hide another possible match.
    if not any(isinstance(c.unalias(),exp.Column) and c.unalias().name.lower()==key
               for c in target.expressions):
        return
    qualified=exp.column(key,table=relation.alias_or_name,quoted=True)
    count=exp.Window(this=exp.Count(this=exp.Distinct(expressions=[qualified.copy()])))
    target.set("qualify",exp.Qualify(this=exp.EQ(this=count,expression=exp.Literal.number(1))))
    return _checked(tree,catalog)


def observed_activity(sql,catalog,measurement):
    """A tied imputed zero is not a measured extremum. Re-evaluate only a
    single ascending activity ranking of the derived dual-role event stream.
    """
    if not measurement or not all(measurement.get(k) for k in
            ("first_metric_tied","leading_value_is_zero","unique_positive_extreme")):
        return
    tree=parse_one(sql,read="duckdb")
    if (not isinstance(tree,exp.Select) or not tree.args.get("order") or
            tree.args["order"].expressions[0].args.get("desc") or
            tree.find(exp.SetOperation,exp.Offset,exp.Window,exp.Or)):
        return
    base=[t for s in traverse_scope(tree) for _,t in s.selected_sources.values() if isinstance(t,exp.Table)]
    if len(base)!=1:
        return
    table=next((k for k in catalog if k.casefold()==base[0].name.casefold()),None)
    if table is None or not {"outgoing","assigned_at","received_case","sent_case","agent_id"} <= set(
            catalog[table]["columns"]):
        return
    actions=[]
    for agg in tree.find_all(exp.Sum,exp.Count):
        arg=agg.this
        if isinstance(arg,exp.Column) and arg.name.casefold()=="outgoing":
            actions.append(agg)
    if len(actions)!=1 or not any(c.name.casefold()=="received_case" for c in tree.find_all(exp.Column)):
        return
    agg=actions[0]
    parent=agg.parent
    if (isinstance(parent,exp.Coalesce) and parent.this is agg and
           len(parent.expressions)==1 and parent.expressions[0]==exp.Literal.number(0)):
        bound=parent
    elif isinstance(agg,exp.Count):
        bound=agg
    else:
        return
    alias=bound.parent
    if not isinstance(alias,exp.Alias):
        return
    order=tree.args["order"].expressions[0].this
    if not isinstance(order,exp.Column) or order.name.casefold()!=alias.alias.casefold():
        return
    if sum(1 for c in tree.find_all(exp.Column) if c.name.casefold()==alias.alias.casefold())!=1:
        return
    # Reject missing observations explicitly, even if every row is inactive.
    owner=agg.find_ancestor(exp.Select)
    if not owner.args.get("group"):
        return
    gate=exp.GT(this=exp.Count(this=agg.this.copy()),expression=exp.Literal.number(0))
    owner.having(gate,append=True,copy=False)
    return _checked(tree,catalog)
