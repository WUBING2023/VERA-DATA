"""Bind an Agent's proposed grouping to a literal business label.

No fallback from a mismatched name to a coincidentally equal set of codes.
Only a full, injective directory can justify eliminating a redundant key.
Do not reinterpret the operator's explicit selections in the local GUI.
"""
from __future__ import annotations

import re

from ..algorithms.sql_checks import require
from .catalog import links, route


def bind_output(workspace,tables,question,plan):
    if not plan.by or plan.base not in tables:
        return plan,[]
    compact=re.sub(r"\s+","",question.casefold())
    named=[]
    for table,spec in workspace.sources.items():
        for field,title in spec.labels.items():
            alias=re.sub(r"\s+","",title.casefold())
            if not alias.endswith(("名称","名字","name","标题")) or len(alias)<3:
                continue
            if re.search(r"(?:按|以|用|每个|各个|groupby|groupedby|by)"+re.escape(alias),compact):
                named.append((table,field))
    if len(named)!=1 or re.search(r"(编号|编码|代码|标识|同时列|同名合并|保留编号|code|identifier|\bids?\b)",compact):
        return plan,[]
    table,field=named[0]
    spec=workspace.sources[table]
    target=f"{table}.{field}"
    if not spec.primary or field in spec.primary:
        return plan,[]
    edges=links(workspace,tables)
    path=route(edges,plan.base,[table])
    keys={table+"."+k for k in spec.primary}
    # Every projected key from an intermediate relation must be the very
    # foreign key leading to this exact directory, never an alternate role.
    for edge in edges:
        if edge.parent==table and edge.usable and edge.right==spec.primary:
            if edge.child==plan.base or any(e.parent==edge.child for e in path):
                keys.update(edge.child+"."+k for k in edge.left)
    proposed=set(plan.by)
    if not proposed<=(keys|{target}) and target not in proposed:
        # A request for an explicitly named display field is not satisfied
        # by an unrelated regional or payment code.
        raise ValueError("unverified_dimension")
    labels=[r["data"][field] for r in tables[table].records]
    require(all(isinstance(x,str) and x.strip() for x in labels) and len(set(labels))==len(labels),
            "display_collision")
    if plan.by==(target,) or not proposed<=(keys|{target}):
        return plan,[]
    # Never discard a partial scope component, e.g. company in a company/site key.
    require(len(spec.primary)==1,"unverified_dimension")
    return plan.model_copy(update={"by":(target,)}),[
        dict(operation="bind_explicit_label",before=list(plan.by),after=[target],
             basis="declared_key_and_one_to_one_label")]
