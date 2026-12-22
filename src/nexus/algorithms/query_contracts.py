"""Bounded cross-checks of requested quantities and the planner's actual SQL.

The checks do not return identifiers, substitute literals, or assign a policy.
They only reject structural operations which a self-audit could miss.
"""
from __future__ import annotations
import re
from sqlglot import exp, parse_one

DIAGNOSTICS = {
    "period_unit_conflict": "The interval uses a different time unit from the request. Recompute the "
        "window in the requested units. One quarter comprises three calendar months.",
    "sort_by_display_attribute": "The first sort field is a display label, identifier or one-sided "
        "count. Rank on the requested signed difference, then apply an explicit tiebreaker.",
    "unrequested_location_filter": "Filtering on the presence of unrelated location metadata discards "
        "otherwise valid observations. Check eligibility against the original request.",
    "insufficient_series_history": "A per-year sum weighted by age since inception does not smooth "
        "the history. Include the contributions up to each observation; use the local grouped EMA "
        "operation if the measure matches.",
    "unlinked_transactions": "A shared account alone is not a transaction key. This plan can attach "
        "unrelated deals, multiply order lines and use an unrelated date. Verify the actual transaction "
        "requested and any documented relationship before aggregating.",
    "arbitrary_policy_order": "A code's lexical order cannot establish applicability or priority. "
        "Review the relevant findings at the requested scope. If one document is requested, rank by "
        "the stated business criteria in order, specificity and evidence, never by the identifier alone.",
    "rank_ambiguous": "The measured extreme is tied. A secondary identifier is not evidence for a unique "
        "answer. Recheck which events are attributable and whether missing observations were converted to "
        "zeros. Use the measured comparison with positive counts only if consistent with the request. "
        "Do not change an explicit population definition or exclude genuine measured zeros.",
    "missing_contributions": "Return on regular contributions must include the full invested principal "
        "across periods, not just the initial installment. Verify the numerator and denominator at the "
        "same grain, with a consistent price series.",
}
_PERIOD = re.compile(r"\b(?:previous|past|last|prior|preceding|recent|rolling)\s+(\d{1,3})\s*"
                     r"(months?|quarters?|years?)\b|(?:近|最近|过去|前)\s*(\d{1,3})\s*个?(季度|月|年)")
_MONTHS = {"MONTH":1,"QUARTER":3,"YEAR":12,"季度":3,"月":1,"年":12}
_GEO = re.compile(r"\b(?:state|region|province|territory|locat\w*|city|cities|address\w*|county|country|"
                  r"countries|geograph\w*|zip|postal|known|complete|valid|within|near|across|in|us|usa)\b|地区|省|市|城区|国家|详细地址|完整|有记录")
_ID = re.compile(r"(?:^|_)(?:id|code|identifier|uuid|key|clause|line|line_no|source)$|(?:article|policy|document)id$|编号|编码",re.I)


def _period_mismatch(headline,tree):
    spans=_PERIOD.findall(headline)
    if len(spans)!=1:
        return False
    n,u,m,v=spans[0]
    expected=int(n or m)*_MONTHS[(u or v).upper().rstrip("S")]
    intervals=[]
    for x in tree.find_all(exp.Interval):
        value=x.this
        unit=x.args.get("unit")
        if not unit or not isinstance(value,exp.Literal) or not str(value.this).lstrip("-").isdigit():
            continue
        unit=unit.name.upper().rstrip("S")
        if unit in _MONTHS:
            intervals.append(abs(int(value.this))*_MONTHS[unit])
    # A multi-part date calculation may include valid adjustments to an
    # endpoint. Reject just the single, explicitly mismatched period.
    return (bool(intervals) and len(set(intervals))==1 and intervals[0]!=expected
            and (abs(int(n or m))==intervals[0] or expected==intervals[0]*3))


def _address_filter(headline,tree):
    if _GEO.search(headline):
        return False
    if not re.search(r"\b(?:hour|hours|opening|closes?|closing|open|weekdays?|weekends?)\b|营业|下班|闭店",headline):
        return False
    for condition in tree.find_all(exp.Not):
        if not isinstance(condition.parent, (exp.And, exp.Where)):
            continue
        x=condition.this
        if (isinstance(x,exp.Is) and isinstance(x.this,exp.Column) and isinstance(x.expression,exp.Null)
                and x.this.name.lower() in {"state_code","location_state","country_code","postal_code","location_city"}
                and not any(y.name.lower()==x.this.name.lower() for y in tree.selects)):
            return True
    return False


def _arbitrary_key(tree):
    for select in tree.find_all(exp.Select):
        order=select.args.get("order")
        limit=select.args.get("limit")
        if not (limit and order and order.expressions and isinstance(limit.expression,exp.Literal)
                and str(limit.expression.this)=="1"):
            continue
        col=order.expressions[0].this
        if (isinstance(col,exp.Column) and _ID.search(col.name)
                and (select.find(exp.Union) or tree.find(exp.Union) or select.find(exp.Table))):
            return True
    return False


def check(request,sql,flags,risks,schema):
    if "net_advantage" in risks:
        return "sort_by_display_attribute"
    h=re.split(r"(?m)^\s*##",request, maxsplit=1)[0].lower()
    policy=bool(re.search(r"\b(?:polic(?:y|ies)|compli\w+|violat\w*|breach\w*|regulations?)\b|违规|合规|违反",h)
                and not re.search(r"\b(?:alphabetic\w*|lexical\w*|lowest (?:id|code)|sort (?:by|on))\b|字典序|编号排序",h))
    ema=bool(re.search(r"\bema\b|exponential(?:ly)? (?:weighted |smoothed |moving )*average|指数移动平均",h))
    if not (policy or ema or _PERIOD.search(h) or "state_code" in sql.lower()
            or re.search(r"country_code|postal_code|location_city|location_state|opportunit|index_trade",sql,re.I)):
        return None
    tree=parse_one(sql,read="duckdb")
    if not isinstance(tree,exp.Select):
        return None
    if _period_mismatch(h,tree):
        return "period_unit_conflict"
    if _address_filter(h,tree):
        return "unrequested_location_filter"
    if (ema and tree.find(exp.Pow) and not tree.find(exp.Window) and not tree.find(exp.Join)
            and "nx_ema_peak" not in sql.lower()):
        return "insufficient_series_history"
    if ema and "nx_ema_peak" not in sql.lower():
        for power in tree.find_all(exp.Pow):
            sel=power.find_ancestor(exp.Select)
            if sel and sel.args.get("group") and not power.find_ancestor(exp.Window):
                dates={x.name.lower() for x in sel.args["group"].find_all(exp.Column)}
                exponent={x.name.lower() for x in power.find_all(exp.Column)}
                if exponent & dates and any(re.search("first|start|origin",n) for n in exponent):
                    return "insufficient_series_history"
    if policy and _arbitrary_key(tree):
        return "arbitrary_policy_order"
    tables = {t.name.lower() for t in tree.find_all(exp.Table)}
    if (tables.intersection({"nx_order","crm_order_item_fact"}) and
            tables.intersection({"nx_opportunity","crm_opportunity_cycle"}) and
            "crm_order_item_fact" in schema and re.search(r"\borders?\b|订单",h)
            and not re.search(r"\b(?:opportunit\w*|account\w*|deal\w*|contract\w*)\b|合同|商机|账户",h)):
        for join in tree.find_all(exp.Join):
            condition=join.args.get("on")
            if condition and {col.name.lower().replace("_","") for col in condition.find_all(exp.Column)}=={"accountid"}:
                return "unlinked_transactions"
    if ("nx_index_trade" in tables and re.search(r"regular|recurring|monthly|periodic|定投", h)
            and re.search(r"return|收益",h) and not re.search("gross value|absolute|total value|总值",h)
            and tree.find(exp.Sum) and not tree.find(exp.Avg)):
        # Unused count CTEs provide no denominator.
        projected=[k.alias for k in tree.find_all(exp.Alias) if isinstance(k.this,exp.Count)]
        columns={c.name for c in tree.find_all(exp.Column)}
        if (projected and not set(projected) & columns and not any(
                part.expression.find(exp.Count) or isinstance(part.expression,exp.Count)
                for part in tree.find_all(exp.Div))):
            return "missing_contributions"
    return None
