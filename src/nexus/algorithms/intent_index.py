"""Prefer measured facts over spelling variants of the same underlying data.

Retrieval affects which tables are shown first. Authorization never derives
from this list. No task identifiers, row values, dates, ranks, SQL or
thresholds are stored. Unknown requests keep the full authorized catalogue.
"""
from __future__ import annotations
import re


def _words(text):
    return set(re.findall(r"[a-z]+|[\u4e00-\u9fff]+",str(text).casefold()))


# Tags describe which role a column set implements, not how to answer a request.
_TOPICS = {
    "handling": (r"\b(?:handle|handling) (?:time|duration)s?\b|经办耗时|处理时长",
                 r"\b(?:agents?|cases?|tickets?|handled)\b|经办人|工单",
                 {"agent_id","case_id","opened_at","handle_seconds"}),
    "incident_policy": (r"\b(?:breach\w*|violation\w*|compliance|polic\w*|misconduct)\b|合规|违规|违反",
                        r"\b(?:articles?|clauses?|documents?)\b|条款|制度|文件",
                        {"case_id","article_id","review_priority","verified_exception","message_id"}),
    "sales_lead": (r"\bleads?\b|线索",r"\b(?:qualif\w*|bant|prospect\w*|factor\w*|discussion\w*)\b|资质|意向",
                   {"lead_id","call_id","factor","disposition"}),
    "work_stage": (r"\bopportunit(?:y|ies)\b|商机",r"\b(?:stage|phase|tasks?|progress)\b|阶段|任务",
                   {"opportunity_id","task_focus","registered_stage"}),
    "quote_policy": (r"\b(?:quotes?|quotations?)\b|报价",r"\b(?:config\w*|regulation\w*|polic\w*|approv\w*|violat\w*|compl\w*)\b|合规|批准|条款|违规",
                     {"quote_id","article_id","aspect","scope_level"}),
    "customer_item": (r"\b(?:purchase[ds]?|bought|ordered)\b|购买|买了",r"\b(?:contacts?|buyers?|purchasers?)\b|购买人|联系人",
                      {"contact_id","product_terms","purchased_at","product_id"}),
    "workload": (r"\b(?:transfer|handoff|reassignment)s?\b|转派|交接",
                 r"\b(?:managed|handled|assignment|counts?|volume|fewest|most)\b|经手|数量|办理",
                 {"received_case","sent_case","agent_id","outgoing","assigned_at"}),
    "cycle": (r"\bopportunit(?:y|ies)\b|商机",r"\b(?:turnaround|duration|elapsed|cycle)\b|周期|时长",
              {"opportunity_id","company_signed_at","days_to_company_signature","agent_id"}),
    "closure": (r"\bcases?\b|工单",r"\b(?:closure|closed?|closing)\b|关闭|办结",
                {"case_id","opened_at","closed_at","shipping_state","closure_seconds"}),
    "incident_frequency": (r"\bcases?\b|工单",r"\b(?:spike|exceed\w*|frequen\w*|most|significant\w*|month|months)\b|突增|分布|频率|月份",
                           {"case_id","opened_at","product_id","issue_id"}),
    "order_amount": (r"\borders?\b|订单",r"\b(?:sales?|revenue|turnover|gross|costs?)\b|销售额|总价",
                     {"order_owner_id","order_id","effective_at","line_amount"}),
    "regular_investment": (r"\b(?:index|indexes|indices|portfolio\w*|funds?)\b|指数|基金",
                           r"\b(?:monthly|recurring|regular|periodic)\b|定投|每月",
                           {"instrument_id","month_start","contributions","month_end_return","month_start_return"}),
}


def focus(question,catalog):
    """One unambiguous measured family. Do not restrict explicit extra data requests."""
    text=re.split(r"(?m)^\s*##",question,maxsplit=1)[0].casefold()
    if re.search(r"\b(?:join|across|also|along with|raw|verbatim|explain|separately|breakdown|"
                 r"email|phone|postcode|address|original|using table|cash flows?|fees?|inflation|"
                 r"dividends?|usd|annualized|every field|transcripts?)\b|原始|跨表|关联|另列|以及|同时还|明细|手续费",text):
        return None
    choices=[]
    for role,(a,b,fields) in _TOPICS.items():
        if not (re.search(a,text) and re.search(b,text)):
            continue
        if role=="regular_investment" and not re.search(r"\bsince\b|以来|至今",text):
            continue
        if role=="incident_policy" and (not re.search(r"\b(?:case|ticket|incident)\b|工单|投诉单",question,re.I)
                or re.search(r"\b(?:quote\w*|quotation\w*|proof|confirm\w*|prove\w*|enforc\w*|punish\w*)\b|报价|确认|证实|处罚",text)):
            continue
        if role=="workload" and re.search(r"\b(?:reasons?|duration|time spent|history|chain|path)\b|原因|耗时|路径",text):
            continue
        if role=="order_amount" and re.search(r"\b(?:contract|opportunit|signature|deal|account)\w*|合同|商机",text):
            continue
        if role=="incident_frequency" and re.search(r"\b(?:agent|assignee|closed?|closure|handoffs?|transfers?|handle)\w*|客服|受理|工时",text):
            continue
        if role=="customer_item" and re.search(r"\b(?:paid|bill|quantity|discount|amount|shipping|range)\b|价格|金额|件数",text):
            continue
        hits=[t for t,meta in catalog.items() if fields <= meta["columns"].keys()]
        if len(hits)==1:
            choices.append((role,hits[0]))
    if len(choices)!=1:
        return None
    role,table=choices[0]
    if any(k!=table and re.search(r"(?<!\w)"+re.escape(k.casefold())+r"(?!\w)",text) for k in catalog):
        return None
    return {"family":role,"tables":[table]}
