"""Check how sets of observations enter two non-additive measures.

This module can reject a plan and explain the mismatch. It cannot choose
the data, edit the SQL, execute a query or infer missing business policy.
"""
from __future__ import annotations

import re
from sqlglot import exp, parse_one


ADVICE = {
    "fractional_period_year": (
        "The projected year includes part of the period code. DuckDB / is fractional division, "
        "including when the result is cast to text. Extract the first four characters of "
        "the documented digit code, or use integer division // on integers. Use the same "
        "calendar year for grouping. Keep the requested period filter and distinct grain."
    ),
    "extra_equal_weight_level": (
        "The output averages an average of group means. This adds an intermediate "
        "vote the request does not give. Keep one row per complete eligible unit key "
        "after computing its mean, attach the requested reporting label without "
        "aggregating by intermediary IDs, then average those unit means once per "
        "label. Keep filters and do not average over individual events instead."
    ),
    "rollup_scope_loss": (
        "A filtered set of group keys was joined to an all-population aggregate. The omitted "
        "conditions cannot restrict a precomputed count or sum. Remove the rollup. Start from "
        "the authorized detail relation, apply every requested population condition, then "
        "aggregate those rows once per requested group and period. Deduplicate the full "
        "record key before counting. Only then compute any requested time-series measure."
    ),
    "expanded_year_grid": (
        "The execution host does not permit LATERAL or UNNEST. The grouped "
        "nx_ema_peak(year, annual_count, alpha) handles absent intermediate years "
        "as zero internally. Feed it observed annual totals after all requested "
        "restrictions. Remove the calendar grid, not the source conditions."
    ),
    "unseeded_decay": (
        "A sum of counts times powers of decay is an unnormalised weight total. "
        "In a constant series it grows instead of staying constant. Use the "
        "grouped nx_ema_peak(year, annual_count, alpha) over one row per "
        "group/year for a standard peak-year request. Keep all source filters. "
        "Do not generate missing rows. The aggregate fills intervening years with zero."
    ),
    "measured_subset_as_workload": (
        "Your count is restricted to rows with a valid measurement. Workload "
        "eligibility uses ALL participating items, including transfers. A null "
        "duration remains in that count. Group the unfiltered window by actor, "
        "apply HAVING to distinct item count and average the nullable duration "
        "independently. Require at least one observed duration for ranking."
    ),
}


def _unseeded(tree):
    # Do not impose one convention on a normalized ratio, recursion, a
    # correction term for the first observation or a piecewise initialization.
    if any(tree.find(kind) for kind in (exp.Div, exp.Case, exp.If, exp.Union)):
        return False
    if any(fn.name.casefold()=="nx_ema_peak" for fn in tree.find_all(exp.Anonymous)):
        return False
    for power in tree.find_all(exp.Pow):
        total=power.find_ancestor(exp.Sum)
        if total is None or not isinstance(total.this,exp.Mul):
            continue
        if not list(power.expression.find_all(exp.Column)) and not isinstance(power.expression,exp.Column):
            continue
        if len(list(total.this.find_all(exp.Column)))<2:
            continue
        # A complementary sum can carry seed weights or a normalizer.
        owner=total.find_ancestor(exp.Select)
        if (owner and not owner.find(exp.Add) and len(list(tree.find_all(exp.Sum)))==1):
            return True
    return False


def _requires_all_items(text):
    head=re.split(r"(?m)^\s*##",text,1)[0]
    return (re.search(r"\b(?:handle|handling|processing|resolution) (?:time|duration)\b|处理时长|办理时长",head)
            and re.search(r"\b(?:at least|at most|more than|over|fewer than|less than)\s+(?:\d+|\w+)"
                          r"\s+(?:cases?|tickets?|requests?|items?)|(?:至少|超过)\s*\d+\s*(?:个|件|张)",head)
            and re.search(r"\b(?:transfer\w*|reassign\w*|handoffs?)\b|转派|转交",text)
            and re.search(r"\b(?:both|including|include\w*|all participants)\b|包括|计入|包含",text)
            and not re.search(r"\b(?:closed|resolved|completed|non.transferred|untransferred|"
                              r"without transfer|measured|final assignee)\b|已办结|未转派|已关闭",head))


def _narrowed(select,definitions,visited):
    if select is None or id(select) in visited or len(visited)>24:
        return False
    visited.add(id(select))
    where=select.args.get("where")
    if where and not where.find(exp.Or):
        for col in where.find_all(exp.Column):
            if not re.search(r"^(?:(?:handle|processing|resolution|handling|process|service)_"
                             r"(?:seconds|minutes|duration|hours|time)|(?:closed|completed|resolved)_at|"
                             r"(?:transfer|assignment|handoff|reassignment)_(?:events|count|total))$",
                             col.name,re.I):
                continue
            if col.find_ancestor(exp.Select) is not select:
                continue
            test=col.parent
            if isinstance(test,exp.Is):
                if isinstance(test.parent,exp.Not) and isinstance(test.expression,exp.Null):
                    return True
            elif isinstance(test,(exp.GT,exp.GTE,exp.LT,exp.LTE,exp.EQ)):
                return True
    # Deliberately recognise direct, one-input chains only. Joins, unions
    # and qualified nested subqueries require deeper lineage information.
    from_=select.args.get("from_")
    if not from_ or select.args.get("joins"):
        return False
    name=from_.this
    if isinstance(name,exp.Table) and not name.db and not name.catalog:
        parent=definitions.get(name.name.casefold())
    elif isinstance(name,exp.Subquery):
        parent=name.this
    else:
        return False
    return isinstance(parent,exp.Select) and _narrowed(parent,definitions,visited)


def _lost_workload(tree):
    aliases=[s.alias.casefold() for s in tree.find_all(exp.CTE)]
    if len(set(aliases))!=len(aliases):
        return False
    defs={s.alias.casefold():s.this for s in tree.find_all(exp.CTE)}
    counts=[]
    for count in tree.find_all(exp.Count):
        group=count.find_ancestor(exp.Select)
        if (not group or not group.args.get("group") or count.find_ancestor(exp.Window)
                or count.find_ancestor(exp.Filter)):
            continue
        if not (isinstance(count.this,exp.Star) or
                any(re.search(r"(?:^|_)(?:case|ticket|item|request)(?:_id|_key|_number)?$",col.name,re.I)
                    for col in count.find_all(exp.Column))):
            continue
        counts.append(_narrowed(group,defs,set()))
    return bool(counts) and all(counts)



def _crossed_rollup(tree,catalog):
    """A restricted list of group IDs cannot constrain an all-population value.

    Track grain only through live inputs. Compare a grouped measure with the
    predicates on its own base relation, not unrelated tables having similarly
    named fields. Derived query totals use only simple unfiltered one-source
    groups. Registered rollups must declare both their lineage and lost roles.
    """
    from sqlglot.optimizer.scope import traverse_scope
    by_name={k.casefold():v for k,v in catalog.items()}
    frames={}
    for scope in traverse_scope(tree):
        node=scope.expression
        if not isinstance(node,exp.Select):
            continue
        lost=False
        filters=set()
        totals=set()
        inputs={}
        for alias,(_,relation) in scope.selected_sources.items():
            if not isinstance(relation,exp.Table):
                used,atoms,conflict=frames.get(id(relation),(set(),set(),False))
                lost=lost or conflict
                filters.update(used)
                totals.update(atoms)
                continue
            name=relation.name.casefold()
            meta=by_name.get(name,{})
            cols={k.casefold() for k in meta.get("columns",{})}
            inputs[alias.casefold()]=(name,cols)
            spec=meta.get("aggregation",{})
            for base in spec.get("relations",()):
                totals.update((base.casefold(),field.casefold()) for field in spec.get("omitted",()))
        where=node.args.get("where")
        if where:
            for col in where.find_all(exp.Column):
                if col.find_ancestor(exp.Select) is not node:
                    continue
                hits=[base for owner,(base,cols) in inputs.items() if col.name.casefold() in cols
                      and (not col.table or owner==col.table.casefold())]
                if len(hits)==1:
                    filters.add((hits[0],col.name.casefold()))
        group=node.args.get("group")
        if (group and len(inputs)==1 and not where and not node.args.get("joins")
                and all(isinstance(k,exp.Column) for k in group.expressions)
                and any(isinstance(item.unalias(),(exp.Sum,exp.Count,exp.Avg)) for item in node.selects)):
            source,cols=next(iter(inputs.values()))
            grain={k.name.casefold() for k in group.expressions}
            totals.update((source,k) for k in cols-grain)
        lost=lost or bool(node.args.get("joins") and filters & totals)
        frames[id(scope)]=(filters,totals,lost)
        if node is tree:
            return lost
    return False


def _period_factor(text):
    # Only an explicit layout can authorize the extraction advice. Never
    # reinterpret amounts, a fiscal mapping, or arbitrary six-digit IDs.
    if re.search(r"字面|原始编码|年份小数|保持原样|fractional year|decimal year",text):
        return
    if re.search(r"(?<![a-z0-9])yyyymmdd(?![a-z0-9])",text):
        return "10000"
    if re.search(r"(?<![a-z0-9])yyyy(?:mm|qq)(?![a-z0-9])|(?:四|4)位年(?:份)?(?:后接|后跟|加|拼接)(?:两|二|2)位(?:月份?|季度?)"
                 r"|\b(?:4|four)[- ]digit year followed by (?:a )?(?:2|two)[- ]digit (?:month|quarter)",text):
        return "100"


def _period_fraction(tree, factor):
    """A raw division is not a year, including under a simple derived alias."""
    from sqlglot.optimizer.scope import traverse_scope
    derived = {}
    for scope in traverse_scope(tree):
        node = scope.expression
        if not isinstance(node,exp.Select):
            continue
        names = {alias.casefold():derived.get(id(source),set())
                 for alias,(_,source) in scope.selected_sources.items()}
        partial = set()
        for item in node.selects:
            expr = item.unalias().unnest()
            while (isinstance(expr,exp.Cast) and isinstance(expr.to,exp.DataType)
                   and expr.to.this in (exp.DataType.Type.TEXT,exp.DataType.Type.VARCHAR,
                                        exp.DataType.Type.FLOAT,exp.DataType.Type.DOUBLE)):
                expr = expr.this.unnest()
            if isinstance(expr,exp.Column):
                joined = [cols for alias,cols in names.items() if not expr.table or alias==expr.table.casefold()]
                wrong = len(joined)==1 and expr.name.casefold() in joined[0]
            else:
                wrong = (isinstance(expr,exp.Div) and isinstance(expr.expression,exp.Literal)
                         and not expr.expression.is_string and re.fullmatch(factor+r"(?:\.0+)?",expr.expression.this)
                         and isinstance(expr.this.unnest(),(exp.Column,exp.Cast)))
            if wrong and item.alias_or_name:
                alias = item.alias_or_name.casefold()
                if node is tree and re.fullmatch(r"年份|年度|年|(?:calendar_|report_|period_)?year|yr",alias):
                    return True
                partial.add(alias)
        derived[id(scope)] = partial
    return False


def _two_stage_mean(text):
    """Demand a single equal vote per stated unit, not per intermediate group."""
    if re.search(r"三层|逐层|多级|多层|最后再|中位|比较|对比|加权系数|\b(?:hierarchy|multilevel|median|compare)\b",text):
        return False
    zh = re.search(r"先(?:计算|求|算|按|对)?(?:每|各)[^。；，,]{1,32}(?:平均|均值)[^。；，,]{0,20}"
                   r"[，,；]\s*再[^。；，,]{0,32}等权(?:计算|取|求|算)?(?:平均|均值)", text)
    if zh:
        return text.count("等权")==1 and len(re.findall(r"(?:再|然后|接着|最后)",text))==1
    return (len(re.findall(r"\b(?:mean|average)s?\b",text))==2 and
            bool(re.search(r"\b(?:equally[- ]weighted|unweighted) (?:mean|average) of "
                           r"(?:the )?(?:per[- ]\w+|\w+) (?:means|averages)\b",text)))


def _extra_mean_level(tree):
    """Count AVG along one returned measure, not across unrelated expressions."""
    from sqlglot.optimizer.scope import traverse_scope
    outputs = {}
    for scope in traverse_scope(tree):
        node = scope.expression
        if not isinstance(node,exp.Select):
            continue
        incoming = {}
        for alias, (_, source) in scope.selected_sources.items():
            incoming[alias.casefold()] = outputs.get(id(source), {})
        def depth(expr):
            expr = expr.unnest()
            if isinstance(expr, (exp.Cast, exp.TryCast, exp.Round)):
                return depth(expr.this)
            if isinstance(expr, exp.Avg):
                return 1 + depth(expr.this)
            if isinstance(expr, exp.Column):
                column = expr.name.casefold()
                if expr.table:
                    return incoming.get(expr.table.casefold(),{}).get(column,0)
                if len(incoming) == 1:
                    return next(iter(incoming.values())).get(column,0)
            return 0
        projected = {}
        for item in node.selects:
            steps = depth(item.unalias())
            if node is tree and steps > 2:
                return True
            if item.alias_or_name:
                projected[item.alias_or_name.casefold()] = steps
        outputs[id(scope)] = projected
    return False


def _single_population(text):
    # Contribution shares, population baselines and cohort comparisons may
    # legitimately use both scopes. This detector is a veto, not an answer.
    return not re.search(r"\b(?:compared?|versus|baseline|vs|denominator|share|percentage|proportion|ratio|"
                         r"relative to|all[- ]time|regardless|global|across all|overall total)\b"
                         r"|相对|对比|相比|全体|总体|全部|不限|占比|占.*比例|份额|总盘|分母|全局",text)


def check(request,sql,*,grouped_series=False,catalog=None):
    """Pre-execution audit. Unfamiliar formulas continue to normal checks."""
    text=request.casefold()
    peak=(grouped_series and re.search(r"\bema\b|exponential(?:ly)? (?:weighted |smoothed |moving )*average"
                                       r"|指数(?:移动|加权|滑动)平均",text)
          and re.search(r"\b(?:peak\w*|highest|maximum|best year)\b|峰值|最高|最大",text)
          and not re.search(r"\b(?:zero.init\w*|adjusted|normalised|normalized|decayed sum|"
                            r"decayed total|initially zero)\b|初始为零|归一化",text))
    all_items=_requires_all_items(text)
    rollup=(catalog and "join" in sql.casefold() and _single_population(text)
            and (any(meta.get("aggregation") for meta in catalog.values())
                 or (re.search(r"(?i)\bgroup\s+by\b",sql) and re.search(
                     r"仅统计|只统计|只看|筛选后|符合条件|\bonly (?:those|eligible|approved|selected)\b",text))))
    equal_units = sql.casefold().count("avg") >= 3 and _two_stage_mean(text)
    factor = _period_factor(text) if "/" in sql else None
    if not peak and not all_items and not rollup and not equal_units and not factor:
        return
    tree=parse_one(sql,read="duckdb")
    if not isinstance(tree,exp.Select):
        return
    if factor and _period_fraction(tree,factor):
        return "fractional_period_year"
    if equal_units and _extra_mean_level(tree):
        return "extra_equal_weight_level"
    if rollup and _crossed_rollup(tree,catalog):
        return "rollup_scope_loss"
    if (peak and tree.find(exp.Lateral, exp.Unnest) and
            any(fn.name.casefold()=="nx_ema_peak" for fn in tree.find_all(exp.Anonymous))):
        return "expanded_year_grid"
    if peak and _unseeded(tree):
        return "unseeded_decay"
    if all_items and _lost_workload(tree):
        return "measured_subset_as_workload"
