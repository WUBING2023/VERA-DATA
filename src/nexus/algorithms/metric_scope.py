"""Portable analytical scope and projection checks.

This module knows no task identifiers, benchmark schemas or source values. It
uses only the request and the syntax of a candidate. A policy or a column
description has to establish the business meaning of a clock or an identifier.
"""
from __future__ import annotations

import re

from sqlglot import exp, parse_one

GUIDE = {
    "detail_and_total": "Return eligible items AND their overall count in the final columns. "
        "Compute COUNT(*) OVER () after selecting distinct items, before any presentation limit. "
        "A count buried in a filter, a list length or an output alias is not an overall count.",
    "child_share": "The denominator is the named child population, not the set of parents. "
        "Restrict eligible parents first. Keep the recorded child identity and obtain its optional "
        "content from the actual occurrence or solely by its unique identity, not by a sample parent. "
        "Compute the share as a fraction. Respect explicit exclusions, unknown metadata is not proof of absence.",
    "observed_content": "A property of document text is observable only on actual readable records. "
        "Use the occurrence table with its already linked text and metadata, not sample origins or a separate "
        "parent directory. Use the exact file name or suffix and true group membership. Apply language "
        "exclusions to ALL known languages, never just the primary one. Restrict the denominator to records "
        "whose text is not null BEFORE evaluating the text predicate. This estimates observed prevalence "
        "only. Do not treat unobserved text or missing metadata as a negative.",
    "eligible_entities": "A distinct-entity threshold determines eligible groups. It does not reweight "
        "the measure. Compute AVG directly on all eligible non-null observations within each group, "
        "and use COUNT(DISTINCT entity key) for qualification. Do not average per-entity averages.",
    "all_memberships": "When the question asks for the winning entity's labels or categories, determine "
        "the winning key BEFORE joining or expanding memberships. Keep ALL associated labels, one per "
        "row or an ordered set. Never LIMIT the expanded label rows. Respect explicit single-label rules.",
    "net_advantage": "When ranking by how much one event count exceeds another, rank by their difference "
        "(the signed margin), not either count alone. A positive margin is also the eligibility test. "
        "An explicitly named sort metric overrides this convention.",
    "completion_cohort": "For turnaround measured over a reporting period use cycle COMPLETION in that "
        "period unless the request explicitly defines an opening cohort. Use the policy-defined end "
        "event for eligibility AND elapsed time. Retain complete nonnegative durations. Do not use the "
        "creation date as a period filter or a nominal close field if another closing event is defined.",
    "assignment_window": "Restrict assignment events to the same requested window for both workload and "
        "handoffs. First and incoming assignments count towards handled items for their recipients. "
        "Count outgoing transfers against the previous owner. Distinguish observed transfer actors from "
        "a complete roster with imputed zero counts. Never manufacture a unique minimum by sorting an "
        "arbitrary ID. Apply explicit inclusion of zeros, calendar and tie instructions when given.",
}

# These checks can be made without access to any cells. An ambiguous intent is
# left to the normal planner, including explicit requests for equal weights.
def requirements(request: str) -> tuple[str, ...]:
    headline = re.split(r"(?m)^\s*##", request, maxsplit=1)[0]
    def has(pattern, *, full=False):
        return bool(re.search(pattern, request if full else headline, re.I | re.S))

    flags = []
    rank = has(r"\b(?:top\s*\d+|rank(?:ed|ing)?|highest|lowest|greatest|largest|smallest|most|best|worst|leading)\b|最[高低多少好差]|排名|前\s*\d+")
    if (has(r"\b(?:list|show|enumerate|give|identify|name|display|return)\b|列出|明细|清单|逐项")
            and has(r"\b(?:also|and|including|along with|plus|together with|with)\b.{0,56}?\b(?:total (?:number|count)|overall count|how many (?:such|there|of them))\b|(?:并|以及|同时|附带|和|包含).{0,10}(?:总数|共多少|总条数)")
            and not has(r"\b(?:without|except|exclude|excluding|do not include|only the count|for each|per group)\b|无需|不要|不含|每[组类]")):
        flags.append("detail_and_total")
    if (has(r"\b(?:proportion|share|fraction|percentage|percent)\s+of\s+(?:all\s+)?(?:their|its|these|those)\b|(?:其|它们的).{0,10}(?:占比|比例)")
            and has(r"\b(?:whose|from|among|within|belonging|which|for)\b|其中|所属")):
        flags.append("child_share")
    if (has(r"\b(?:proportion|share|fraction|percentage|percent)\b|占比|比例")
            and has(r"\b(?:files?|documents?|reports?|transcripts?|articles?|messages?)\b|文件|文档|报道|记录")
            and has(r"\b(?:contains?|mentions?|includes?|says?|describes?|matching)\b|包含|提[及到]|写有")
            and not has(r"\b(?:absent|missing|unknown|null|unreadable|unavailable|empty|all records)\b|缺失|缺少|未采集|所有记录|为空|空值|空白|全部计入")):
        flags.append("observed_content")
    if (has(r"\b(?:average|mean)\b|均值|平均")
            and has(r"\b(?:at least|minimum of|no fewer than|over|more than)\s+\d+\s+(?:distinct|unique|different)\b|至少.{0,8}(?:不同|去重)")
            and not has(r"\b(?:per[- ]\w+|unweighted|equal(?:ly)?|average of (?:the )?(?:averages|means)|each)\b|等权|各自|先按|人均|每个",full=True)):
        flags.append("eligible_entities")
    if (rank and has(r"\b(?:categories|category|tags?|labels?|memberships?|groups?)\b|标签|类别|分类")
            and has(r"\b(?:what|which|its|their|with|including|along with)\b.{0,24}(?:categories|category|tags?|labels?|memberships?|groups?)\b|所属|对应|附带")
            and not has(r"\b(?:one (?:label|category)|primary|main category|first category|single label)\b|首个|主分类|第一类")):
        # A category being ranked is a dimension, not a secondary label.
        if not has(r"\b(?:which|what)\s+(?:[\w-]+\s+){0,2}(?:categor(?:y|ies)|labels?|tags?|groups?)\s+(?:has|have|is|are|had|received)\b|(?:哪个|哪些)(?:分组|类别|分类)"):
            flags.append("all_memberships")
    if (rank and has(r"\b(?:more|fewer)\s+[\w-]+(?:\s+[\w-]+)?\s+than\s+[\w-]+\s+(?:days|events|visits|games|tickets|cases|orders|items|calls)\b|净(?:胜|增|流入)|差额")
            and not has(r"\b(?:sort(?:ed)?|rank(?:ed)?) by\b|\btop\s*\d+\s+by\b|按.{1,10}排")):
        flags.append("net_advantage")
    if (has(r"\b(?:turnaround|cycle time|time to (?:finish|completion|resolve|close))\b|周转(?:时长|时间)|办理周期")
            and has(r"\b(?:during|in|over|last|between|quarter|month|year)\b|\d+[年月季]")
            and not has(r"\b(?:created|opened|started|initiated|filed|intake)\s+(?:during|in|on|since|from|between|last|this|cohort)|(?:按|以).{0,5}(?:开立|申请|创建|受理)|(?:月|季度|年)(?:份)?(?:新建|发起|开始|申请|受理)",full=True)):
        flags.append("completion_cohort")
    if (has(r"\b(?:transfer|handoff|reassignment)s?\b|转派|交接")
            and has(r"\b(?:handled|managed|assigned|worked on)\b|经手|受理")
            and has(r"\b(?:last|past|during|quarter|month|year|between)\b|最近|过去")
            and not has(r"\b(?:all[- ]time|lifetime|at any time|rolling)\b|不限时间|历史累计",full=True)):
        flags.append("assignment_window")
    return tuple(flags)


def inspect(flags, sql):
    """Detect a limited set of structural contradictions; never infer an answer."""
    if not flags:
        return ()
    tree = parse_one(sql, read="duckdb")
    if not isinstance(tree, exp.Select):
        return ()
    errors = []
    if "detail_and_total" in flags:
        if not tree.find(exp.Count, exp.CountIf, exp.Sum) and not any(
            isinstance(x.unalias(),exp.Star) or re.search(r"count|total|总数|合计", x.alias_or_name, re.I)
            for x in tree.selects
        ):
            errors.append("detail_and_total")
    if "eligible_entities" in flags:
        from .probe_feedback import measure_warnings
        if "average_of_averages" in measure_warnings(sql):
            errors.append("eligible_entities")
    if "all_memberships" in flags:
        # An outer LIMIT after an ordinary join or numbering after fan-out
        # loses memberships. A set aggregate over all labels is safe.
        for sel in tree.find_all(exp.Select):
            if not sel.args.get("joins") or sel.args.get("group"):
                continue
            if not (sel.args.get("limit") or sel.find(exp.RowNumber)):
                continue
            if any(re.search(r"categor|label|membership|(?:^|_)tags?$|类别|标签|分类",c.name,re.I)
                   for c in sel.find_all(exp.Column) if c.find_ancestor(exp.Select) is sel):
                if not sel.find(exp.GroupConcat, exp.ArrayAgg):
                    errors.append("all_memberships")
                    break
    if "net_advantage" in flags:
        order = tree.args.get("order")
        if order and order.expressions:
            first = order.expressions[0].this
            if (isinstance(first,exp.Column) and not re.search(r"net|delta|margin|diff|gap|净|差",first.name,re.I)
                    and re.search(r"days|events|visits|cases|_count|(^|_)(?:name|title|id)$|次数|天数|名称",first.name,re.I)):
                errors.append("net_advantage")
    return tuple(errors)
