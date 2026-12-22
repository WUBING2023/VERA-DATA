"""Check a split COUNT and SUM for a shared business cohort on a frozen snapshot.

A detail rollup that lost its document number before meeting the eligible
documents cannot be made selective by joining the two totals by site.
We need an explicit shared-cohort request, a unique measured composite
reference and an actual nonzero counterexample. Never infer a new join.
"""
import re

from sqlglot import exp,parse_one
from sqlglot.optimizer.scope import traverse_scope

from .path_evidence import _contained


ADVICE=("A request for the amounts of a selected group of documents must restrict movements to "
        "that same group. A rollup over the whole site can include other documents. When justified "
        "by the roles, aggregate signed lines per complete document key, then join to the eligible "
        "documents by all key parts BEFORE any site totals. Preserve requested zero-movement "
        "documents and do not apply the cohort date to line dates unless asked.")


def requested(text):
    return bool(re.search(
        r"(?:这批|这些|上述|符合条件的|入选的|选中的|该批)[^，。；\n]{0,16}(?:流水|实收|回款|金额|支付|收款|明细|款项|账款|费用)|"
        r"\b(?:payments?|amounts?|line items?|receipts?) (?:for|of|on) "
        r"(?:these|those|the (?:selected|eligible|qualifying))\b",text,re.I)
        and not re.search(r"分别独立|独立统计|不受.{0,8}限制|不论是否|所有单据|全站流水|全站点|"
                          r"\b(?:independent|regardless|all documents|all invoices)\b",text,re.I))


def _branch(scope,fn):
    if isinstance(scope,exp.Table) or len(scope.selected_sources)!=1:
        return
    node=scope.expression
    if (not isinstance(node,exp.Select) or not node.args.get("group")
            or any(node.args.get(k) for k in ("joins","limit","offset","qualify","having","distinct"))
            or node.find(exp.Subquery,exp.Window,exp.Filter,exp.Exists)):
        return
    group=node.args["group"].expressions
    if len(group)!=1 or not isinstance(group[0],exp.Column):
        return
    metrics=[term.unalias() for term in node.selects if isinstance(term.unalias(),fn)]
    if len(metrics)!=1 or len(node.selects)!=2:
        return
    agg=metrics[0]
    if isinstance(agg.this,exp.Distinct):
        return
    name,(_,source)=next(iter(scope.selected_sources.items()))
    return node,name,source,group[0].name,agg.this


def _projection(scope,levels,aliases):
    """Only direct column provenance. A value produced by an expression is not a key."""
    exported={}
    for level in levels:
        inputs={alias.casefold():(aliases.get(t.name.casefold(),{}) if isinstance(t,exp.Table)
                                  else exported.get(id(t),{}))
                for alias,(_,t) in level.selected_sources.items()}
        projected={}
        if isinstance(level.expression,exp.Select):
            for i,term in enumerate(level.expression.selects):
                col=term.unalias()
                if not isinstance(col,exp.Column):
                    continue
                key=col.name.casefold()
                opts=[cols[key] for alias,cols in inputs.items() if
                      key in cols and (not col.table or col.table.casefold()==alias)]
                name=level.outer_columns[i] if i<len(level.outer_columns) else term.alias_or_name
                if len(opts)==1 and name:
                    projected[name.casefold()]=opts[0]
        exported[id(level)]=projected
    return exported.get(id(scope),{})


def inspect(stmt,tables,workspace,aliases,read):
    if not 2<=len(tables)<=8 or sum(len(t.records)*len(t.fields) for t in tables.values())>300000:
        return
    tree=parse_one(stmt,read="duckdb")
    if not isinstance(tree,exp.Select) or len(tree.args.get("joins",[]))!=1:
        return
    levels=traverse_scope(tree)
    root=levels[-1]
    arms=[src for _,src in root.selected_sources.values()]
    if len(arms)!=2:
        return
    totals=[v for s in arms if (v:=_branch(s,exp.Sum))]
    counts=[v for s in arms if (v:=_branch(s,exp.Count))]
    if len(totals)!=1 or len(counts)!=1:
        return
    total,alias,detail,site,amount=totals[0]
    count,_,selection,group,quantity=counts[0]
    if (not isinstance(detail,exp.Table) or isinstance(selection,exp.Table)
            or not isinstance(quantity,exp.Star) or not isinstance(selection.expression,exp.Select)
            or count.args.get("where") or not amount.find(exp.Column)):
        return
    names={t.casefold():k for k,t in aliases.items()}
    child=names.get(detail.name.casefold())
    if not child or len(workspace.sources[child].primary)<3:
        return
    physical={alias.casefold():{k.casefold():(t,k) for k in tables[t].fields}
              for t,alias in aliases.items() if t in tables}
    projected=_projection(selection,levels,physical)
    owner=projected.get(group.casefold())
    if not owner or owner[0]==child:
        return
    parent,field=owner
    pk=workspace.sources[parent].primary
    if len(pk)!=2 or field not in pk or not all((parent,k) in projected.values() for k in pk):
        return
    path=_contained(tables[child],tables[parent],pk)
    if not path or path["records"]<=path["covered_keys"]:
        return
    keys=dict(path["fields"])
    if not set(keys)<=set(workspace.sources[child].primary) or keys.get(site)!=field:
        return
    # Use the candidate's exact count input. A key shadow never contributes to output.
    parents={v[1]:k for k,v in projected.items() if v[0]==parent}
    projected_keys={c:f"nx_parent_key_{i}" for i,c in enumerate(pk)}
    docs=count.copy()
    docs.set("expressions",[exp.column(parents[c],quoted=True).as_(projected_keys[c]) for c in pk])
    docs.set("group",None)
    docs.set("order",None)
    probe=total.copy()
    probe.set("expressions",[exp.Count(this=exp.Star()).as_("outside_rows")])
    probe.set("group",None)
    probe.set("order",None)
    probe.set("with_",tree.args["with_"].copy() if tree.args.get("with_") else None)
    right="nx_cohort_check" if alias.casefold()!="nx_cohort_check" else "nx_eligible_check"
    links=[exp.column(c,table=alias,quoted=True).eq(exp.column(projected_keys[p],table=right,quoted=True))
           for c,p in keys.items()]
    probe=probe.join(docs.subquery(alias=right),on=exp.and_(*links),join_type="LEFT",copy=False)
    probe=probe.where(exp.column(projected_keys[field],table=right,quoted=True).is_(exp.Null()),copy=False)
    probe=probe.where(exp.NEQ(this=exp.Paren(this=amount.copy()),expression=exp.Literal.number(0)),copy=False)
    n=read(probe.sql(dialect="duckdb",comments=False))
    if n:
        return dict(check="outside_cohort",nonzero_lines_outside_cohort=n,detail=aliases[child],
                    parent=aliases[parent],possible_fields=path["fields"],meaning_certified=False)
