"""Local, typed presence-only checklist. Never certify a purchase or a policy."""
from collections import defaultdict
from typing import Literal

from ..algorithms.inclusions import Catalogue,compare
from ..algorithms.sql_checks import require
from ..contracts import Contract,Name
from ..harness.rulebook import apply_approved
from ..harness.runtime import Result
from .catalog import links


class Checklist(Contract):
    # All four sources are explicit. A line is an entry in a list, not a
    # quantity or a credit; do not claim to compute net or active quantities.
    documents: Name
    lines: Name
    catalogue: Name
    item_name: Name
    policies: Name
    clause: Name
    scope: Literal["listed_items"]


def check(slot,tables,plan):
    cfg=slot.workspace
    names=[plan.documents,plan.lines,plan.catalogue,plan.policies]
    require(cfg.allow_row_tables and slot.spec.preview_rows,"row_table_denied")
    require(len(set(names))==4 and set(names)<=set(tables) and
            not any(cfg.sources[name].event_count for name in names),"invalid_sources")
    tables,rules,invalid=apply_approved(cfg,slot.file.parent,tables,sources=set(names))
    require(not invalid,"approved_rule_needs_recheck")
    lookup=[e for e in links(cfg,tables) if e.child==plan.lines and e.usable]
    def edge(parent):
        match=[e for e in lookup if e.parent==parent]
        require(len(match)==1,"relationship_incomplete")
        return match[0]
    document,item=edge(plan.documents),edge(plan.catalogue)
    policy=cfg.sources[plan.policies]
    require(len(item.right)==1 and len(policy.primary)==1 and
            not set(document.left).intersection(item.left),"unsupported_checklist_key")
    for source,key in ((plan.catalogue,plan.item_name),(plan.policies,plan.clause)):
        require(key in tables[source].fields and key not in cfg.sources[source].primary
                and tables[source].fields[key].type=="text","invalid_binding")

    def data(name):
        return (record["data"] for record in tables[name].records)
    index=Catalogue((r[item.right[0]],r[plan.item_name]) for r in data(plan.catalogue))
    bucket=defaultdict(set)
    for row in data(plan.lines):
        bucket[tuple(row[k] for k in document.left)].add(str(row[item.left[0]]))
    docs=[(r[policy.primary[0]],r[plan.clause]) for r in data(plan.policies)]
    require(sum(len(s or "") for _,s in docs)<=2_000_000,"large_policy")
    rows,counts=compare(index,docs,bucket)
    counts["documents"]=len(tables[plan.documents].records)
    rows.sort(key=lambda r:r[-1]!="缺少")
    headings=[cfg.sources[plan.documents].labels.get(c,c) for c in document.right]
    headings+=["条款编号","原文行","主项编号","配套编号","是否列出"]
    evidence=dict(scope="listed_items",matched_lines=document.matched,automatic_approval=False,
                  complete_compliance_assessment=False,**counts)
    refs={}
    if rules and cfg.rulebook:
        keys={(r["source"],r["field"]) for r in rules}
        refs={s.reference:True for s in cfg.rulebook.standards if (s.source,s.field) in keys}
    planning=dict(selected="investigate",rules=rules,reference_versions=refs,execution=dict(inputs_used=names),
                  checklist=evidence)
    trace=[dict(method="check_document_inclusions",counts=counts)]
    if not counts["checked_sets"]:
        return Result("review","no_applicable_requirement",trace,None,planning)
    return Result("candidate","listed_item_check",trace,dict(columns=headings,rows=rows),planning)
