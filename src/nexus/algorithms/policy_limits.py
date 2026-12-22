"""Local article -> typed limit proposals. No access to queries or verdicts.

Based on probe_crm_quote_limits.extracted. A named section is scoped to
that product. Conditional or ambiguous clauses remain visible for review.
The host decides whether the source is authoritative; this parser cannot
approve a rule, write a transaction or change delivery permissions.
"""
from __future__ import annotations

import html
import re
from decimal import Decimal, InvalidOperation

_NAME=re.compile(r"^\s*(?:(?:\d+[.)]|[-*])\s*)?\*\*([^*\n]{1,132}?)\*\*\s*(?:[-–—:：]|$)")
_CONDITION=re.compile(r"\b(?:if|when|unless|except|with(?:out)?\s+approval|depending|tier|"
                      r"subject\s+to|waiv(?:ed|er)|exceptions?|on\s+request|provided\s+that|per\s+(?:site|day|year|month|person))\b"
                      r"|若|如果|除非|例外|经批准|每天|每月|每季度|每人",re.I)
_SIMPLE=re.compile(r"\b(?P<bound>max(?:imum)?|at\s+most|up\s+to|no\s+more\s+than|"
                   r"(?:must|may|should)\s+not\s+exceed|cannot\s+exceed|(?:is\s+)?limited\s+to|"
                   r"min(?:imum)?|at\s+least|no\s+fewer\s+than|no\s+less\s+than)\b"
                   r"(?:\s+of)?(?:\s+(?:order\s+)?(?P<metric>discount(?:\s+rate)?|quantity|quantities|qty|unit\s+price))?"
                   r"(?:\s+(?:is|of|equals|allowed|per\s+(?:item|product|line)))?\s*[:=]?\s*"
                   r"(?P<currency>[$€£])?(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
                   r"(?!\d|[.,]\d)\s*(?P<unit>units?\b|items?\b|pieces?\b|%|percent\b)?",re.I)
_CONTEXT=re.compile(r"\b(discount(?:\s+rate)?|quantity|quantities|qty|unit\s+price)"
                    r"(?:\s+(?:is|of|has|is\s+limited\s+to))?\s*$",re.I)
_MIN=re.compile(r"min(?:imum)?|at\s+least|no\s+(?:fewer|less)\s+than",re.I)
_ZH=re.compile(r"(?P<metric>折扣率|折扣|数量|订购量|采购量|单价)(?:为|应|必须)?"
               r"(?P<bound>至少|不低于|最少|不得低于|不少于|不超过|最多|不得超过|至多|不高于|不得高于)"
               r"\s*(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>[%％]|元|件|台|份|个)?")


def _limit(label,unit,currency,v):
    name=(label or "").casefold()
    if not name:
        if not unit or unit in ('%', '％','percent') or currency:
            return
        name="quantity"
    if name.startswith("discount") or name.startswith("折扣"):
        if unit not in ('%','％','percent') or currency or v>100:return
        return "discount","percent"
    if name in ("unit price","单价"):
        if not currency and unit!="元":return
        return "unit_price",currency or unit
    if currency or unit in ('%','％','percent','元') or v!=int(v):return
    return "quantity","unit"


def limits(text):
    """Preserve location, heading, local conditions and exact numeric precision."""
    if not text or len(text)>150000:
        return []
    content=re.sub(r"<[^>]{1,300}>"," ",html.unescape(text))
    result=[]
    active=None
    scoped=[]
    for number,line in enumerate(content.splitlines(),1):
        heading=_NAME.match(line)
        if heading or not line.strip():
            active=heading[1].strip() if heading else None
            scoped=[]
        if heading:
            line=line[heading.end():]
        # A same-section exception can follow the numeric clause. Keep
        # uncertain coverage as an explicit review, not an inferred verdict.
        conditional=bool(_CONDITION.search(line))
        if conditional and active:
            for entry in scoped:entry["conditional"]=True
        for clause in re.split(r"[;!?。；！？]|(?<!\d)\.(?!\d)|\.(?=\s+[A-Z])",line):
            if not clause or len(clause)>4096:continue
            for pattern in (_SIMPLE,_ZH):
                for m in pattern.finditer(clause):
                    prefix=_CONTEXT.search(clause[:m.start()])
                    label=m["metric"] or (prefix[1] if prefix else None)
                    unit=(m["unit"] or "").casefold()
                    raw=m['number'].replace(',','')
                    if len(raw)>18 or len(raw.partition('.')[2])>4:continue
                    try:v=Decimal(raw)
                    except InvalidOperation:continue
                    field=_limit(label,unit,m.groupdict().get('currency'),v)
                    if not field:continue
                    lower=bool(_MIN.fullmatch(m["bound"])) or m["bound"] in ("至少","不低于","最少","不得低于","不少于")
                    row=dict(line_no=number,scope_name=active if heading else None,metric=field[0],unit=field[1],
                             direction="min" if lower else "max",bound=v,conditional=conditional)
                    result.append(row)
                    scoped.append(row)
    return result


def install(f):
    """Read-only binding: per-document limits and per-product comparisons for ALL quotations."""
    if not f.matches(nx_Knowledge__kav="Id Title FAQ_Answer__c") or "crm_quote_item_fact" not in f.tables:
        return
    if not f.distinct("nx_Knowledge__kav","Id"):return
    if f.matches(nx_Product2="Id Name"):
        from . import inclusions
        inclusions.bind_quotes(f)
    schema={"line_no":"INTEGER","scope_name":"VARCHAR","metric":"VARCHAR","unit":"VARCHAR",
            "direction":"VARCHAR","bound":"DECIMAL(22,4)","conditional":"BOOLEAN"}
    import duckdb
    f.db.create_function("nx_limits",limits,["VARCHAR"],duckdb.list_type(duckdb.struct_type(schema)),null_handling="special")
    f.add("documented_limits",["nx_Knowledge__kav"],
          "Source numeric policy clauses, linked by article_id to the knowledge article. scope_name is an "
          "explicit section heading. Conditional, ambiguous or missing scope requires review. Only explicit "
          "quantity, unit price and discount limits are extracted. Absence does not prove compliance.",
          """WITH extracted AS (SELECT Id AS article_id,Title AS article_title,
                    unnest(nx_limits(FAQ_Answer__c)) AS r FROM nx_Knowledge__kav)
             SELECT article_id,article_title,r.* FROM extracted""",materialize=True)
    f.add("quote_limit_checks",["documented_limits","crm_quote_item_fact","nx_Product2"],
          "Read-only evidence for documented product limits, every quote. One comparison per rule and product "
          "on that quote. Match named product sections exactly. is_violation compares the observed quantity or "
          "percentage to the bound. NULL means unresolved. Compare article_id to the knowledge article. "
          "Prices with unresolved currency and conditional or conflicting rules do not produce verdicts.",
          """WITH names AS (
                  SELECT lower(trim(Name)) AS normalized FROM nx_Product2 GROUP BY 1 HAVING count(*)=1),
                sale AS (SELECT quote_id,product_id,lower(trim(product_name)) AS normalized,
                          CASE WHEN count(quantity)=count(*) THEN sum(quantity) END AS qty,
                          CASE WHEN count(discount)=count(*) AND count(distinct discount)=1 THEN max(discount) END AS pct
                          FROM crm_quote_item_fact GROUP BY 1,2,3),
                rules AS (
                  SELECT *,lower(trim(scope_name)) AS normalized,
                    count(distinct bound) OVER(PARTITION BY lower(trim(scope_name)),metric,unit,direction) AS variants,
                    max(bound) FILTER(WHERE direction='min') OVER(PARTITION BY lower(trim(scope_name)),metric,unit) AS lo,
                    min(bound) FILTER(WHERE direction='max') OVER(PARTITION BY lower(trim(scope_name)),metric,unit) AS hi
                  FROM documented_limits WHERE scope_name IS NOT NULL),
                comparisons AS (
                  SELECT s.quote_id,s.product_id,r.article_id,r.line_no,r.metric,r.direction,r.unit,r.bound,
                         r.conditional OR r.variants<>1 OR coalesce(r.lo>r.hi,false) AS needs_review,
                         CASE WHEN r.metric='quantity' THEN s.qty WHEN r.metric='discount' THEN s.pct END AS observed
                  FROM sale s JOIN names n USING(normalized) JOIN rules r USING(normalized))
             SELECT *, CASE WHEN NOT needs_review AND observed IS NOT NULL
                    THEN CASE WHEN direction='min' THEN observed<bound ELSE observed>bound END END AS is_violation
             FROM comparisons""")
