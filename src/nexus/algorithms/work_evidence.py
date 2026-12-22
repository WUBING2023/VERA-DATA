"""Turn attributable speech and dated work into reviewable observations.

The caller supplies the actual participant and source activities. No model,
identifier, stored output or question is required to construct an observation.
"""
from __future__ import annotations

from datetime import date
import re
import unicodedata

from .operating_terms import _lines

_TURN = re.compile(r"^\s*(?:\[[^]\n]{1,70}\]\s*)?([^:\n：]{1,90})[:：]\s*(.+)")
_UNCERTAIN = re.compile(r"\b(?:if|suppose|apparently|heard|hypothetical|pretend|not sure|might|maybe|"
                        r"used to|she said|he said|you said|they said|thought)\b|不确定|如果|听说|假如|也许|"
                        r"据说|不清楚|(?:你|他|她|对方|有人)(?:曾经|刚才)?说|打个比方|不一定|尚不确定|未必")
_PRICE = re.compile(r"(?:[$€£]\s*\d|\d\s*元|\b(?:price|budget|pricing|funds?|cost)\b|预算|价格)")
# A link to another speaker is only accepted for an immediate, explicit
# response about affordability. Sales talk on its own is never buyer evidence.
_ACCEPT = re.compile(r"\b(?:that|this|it|those numbers|the price)\s+(?:really )?(?:fits|works|is fine|"
                     r"sounds good|is acceptable|is affordable)\b|这个价格可以|费用合适|没有超出预算")
_DENY = re.compile(r"\b(?:not|no|never|won't|cannot|can't|don't|doesn't|isn't)\b|没有|不能|不是|并非")
_PATTERNS = {
    "Budget": (
        r"\b(?:within (?:our|my|the) budget|(?:budget|funding|funds) (?:is |are |has been )?"
        r"(?:approved|ready|available|secured|allocated)|(?:can|could) afford|under budget)\b|预算已(?:经)?(?:获批|批准|批|通过)|资金(?:已经|已)?到位|预算内|"
        r"在预算范围内|(?:没有|不|未|没)超(?:出)?预算",
        r"\b(?:cannot afford|can't afford|not (?:in|within) (?:the |my |our )?budget|too expensive|over "
        r"(?:my |our |the )?budget|no (?:budget|funds)|budget (?:is )?(?:insufficient|unapproved))\b|未获预算|"
        r"预算(?:不足|不够|还没批|还没有批|尚未(?:获)?批|没(?:有)?批|未(?:获)?批|没通过)|"
        r"(?:资金|款项)(?:还没|没(?:有)?|尚未|未)到位|(?:没有|暂无|没)预算|"
        r"(?<!未)(?<!不)(?<!没)(?<!没有)超(?:出)?预算"),
    "Authority": (
        r"\b(?:i (?:am|'m) (?:the |a )?(?:final |sole |primary )?(?:decision[- ]maker|approver)|"
        r"i'm (?:the |a )?(?:final |sole |primary )?(?:decision[- ]maker|approver)|i (?:have (?:the )?"
        r"(?:final say|authority)|can (?:approve|authorize|sign off)))\b|我能拍板|我有(?:最终)?决[定策]权|我来决定",
        r"\b(?:not (?:the |a )?(?:final |sole )?(?:decision[- ]maker|approver)|(?:don't|do not|doesn't|"
        r"cannot|can't|won't|do not yet) (?:have (?:the )?(?:final say|authority|power to)|sign off|approve|authorize|decide)"
        r"|(?:need|require|requires|awaiting|subject to) (?:the |final |management |further |board )?(?:sign[- ]off|approval)"
        r"|(?:someone else|my (?:boss|manager|director)) (?:makes the decision|decides|has the final say))\b"
        r"|我[没无]有?(?:最终)?决[定策]权|我做不了主|我不能拍板|(?<!不)(?<!无)需要.{0,8}(?:批准|审批|同意)"
        r"|(?<!不)(?<!无需)(?<!不需)(?:要|得)等.{1,8}(?:批准|审批|签字)|由(?!我).{1,8}拍板"),
    "Need": (
        r"\b(?:we|i) (?:really |do )?(?:need|require|want|intend|plan|hope) (?:to |a |an |more |new )"
        r"|\b(?:solves our|addresses our|meets our) (?:needs?|problem|requirements?)\b|"
        r"我们需要(?!.{0,8}(?:批准|审批|签字|同意|拍板))|希望改善|要解决",
        r"\b(?:no (?:actual |real |longer )?(?:need|interest)|(?:do not|don't) need|not interested|"
        r"no longer (?:want|require|need))\b|没有需求|暂无需求|不(?:再)?需要(?!.{0,8}(?:批准|审批|签字|同意|拍板))|不感兴趣"),
    "Timeline": (
        r"\b(?:(?:tight|urgent|strict|fixed|short|firm|clear|specific|definite|pressing) (?:time[ -]?line|"
        r"deadline|schedule|time frame)|as soon as possible|asap|(?:by|before|within|in) "
        r"(?:the next |next |this )?(?:(?:\d{1,3}|a|one|two|three|four) (?:days?|weeks?|months?|years?)|20\d\d|"
        r"january|february|march|april|may|june|july|august|september|october|november|december|"
        r"week|month|quarter|year|friday)|(?:next|this) (?:month|quarter|week))\b|工期紧|急需|必须在|"
        r"(?:下|本)(?:周|月|季度).{0,8}(?:上线|投产|安装|交付)",
        r"\b(?:no (?:clear |fixed |specific |firm |definite )?(?:deadline|timeline|rush|schedule|urgency)|"
        r"(?:schedule|timeline) (?:is )?(?:unclear|open|undecided)|indefinitely|not in a hurry)\b|没有期限|时间未定|不着急"),
}
_CHECKS = {factor: tuple(re.compile(p) for p in patterns) for factor, patterns in _PATTERNS.items()}


def _fold(x):
    return " ".join(unicodedata.normalize("NFKC", str(x or "")).casefold().replace("’", "'").split())


def buyer_evidence(name, transcript):
    """Four independent evidence states per identifiable buyer, with witness lines."""
    identity = _fold(name)
    if not identity or len(identity) > 90:
        return []
    found = {factor: ([], []) for factor in _CHECKS}
    recognized = 0
    prev = None
    for n, line in enumerate(_lines(transcript), 1):
        turn = _TURN.match(line)
        if not turn:
            prev = None
            continue
        speaker, speech = map(_fold, turn.groups())
        if speaker == identity:
            recognized += 1
            for clause in re.split(r"(?<=[.!?。！？])\s*|[,，]\s*(?:but|however|但(?:是)?)\s*", speech):
                if (not clause or clause.endswith(("?", "？")) or _UNCERTAIN.search(clause)
                    or re.search(r"(?:并非|并不是|不是说|并不代表|不能说).{0,16}(?:不足|未|不|没|无)",clause)):
                    continue
                for factor, (yes, no) in _CHECKS.items():
                    pos, neg = found[factor]
                    if no.search(clause):
                        neg.append(n)
                    elif not _DENY.search(clause.replace("没有超出预算","在预算内")):
                        accepted = (factor == "Budget" and prev and prev[0] != identity
                                    and _PRICE.search(prev[1]) and not prev[1].endswith(("?", "？"))
                                    and _ACCEPT.search(clause))
                        if yes.search(clause) or accepted:
                            pos.append(n)
        prev = (speaker, speech)
    if not recognized:
        return []
    return [dict(factor=label, supported_line=pos[-1] if pos else None, opposed_line=neg[-1] if neg else None,
                 disposition="conflict" if pos and neg else "opposed" if neg else "supported" if pos else "unknown")
            for label, (pos, neg) in found.items()]


_SKIP = re.compile(r"\b(?:no|not|never|declined|withdraw\w*|training|hypothetical|simulate\w*|"
                   r"mock|internal|reschedul\w*|postpon\w*|defer\w*|cancel\w*|avoid|if|unless|"
                   r"example|practice|refus\w*)\b|模拟|取消|暂缓|延期|演练|内部|拒绝|未签|不再")
_MILESTONES = (
    ("signed", r"\b(?:fully executed|signed contract|contract signed|agreement executed|won deal|closed won|closed lost)\b|已签约|合同生效"),
    ("draft", r"\b(?:draft|prepare|review|submit)\w*\b.{0,50}\b(?:contract|agreement)\b|拟定合同|起草协议|合同送审"),
    ("bargain", r"\b(?:negotia\w*|renegotia\w*|bargain\w*|counteroffer)\b|谈判|议价|协商条款"),
    ("quote", r"\b(?:create|prepare|develop|send|submit|draft|present|deliver)\w*\b.{0,52}\b(?:quote|quotation|proposal|pricing)\b|报价|草拟方案"),
    ("explore", r"\b(?:demonstration|demo|discovery|explore (?:the )?needs|gather (?:client )?requirements)\b|需求调研|演示"),
    ("qualify", r"\b(?:qualify|qualification|qualifying|screen leads?|prospect screening)\b|资格审查|筛选线索"),
)


def milestone(subject, body, status):
    """One most-specific work role. Mere preparation is not completion."""
    state = _fold(status)
    if not state or re.search(r"cancel|rejected|void|作废|撤销|取消", state):
        return None
    text = _fold(subject) + " " + _fold(body)
    if len(text) > 4000 or _SKIP.search(text):
        return None
    for role, pattern in _MILESTONES:
        if re.search(pattern, text):
            if role == "signed" and state not in {"completed", "done", "closed", "已完成"}:
                return None
            if role == "bargain" and not re.search(r"\b(?:terms|discounts?|contract|prices?|pricing|rates?|offer|"
                                                   r"counteroffer)\b|条款|合同|报价|价格|折扣", text):
                continue
            return role
    return None


def activity_stage(tasks):
    """Infer the focus of a task plan, never overwrite actual opportunity stage.

    Use dated distinct activities. One isolated future agenda item is not a
    stage transition. Contradictions and evidence ties require a human.
    """
    rows = {}
    for key, when, status, title, detail in tasks:
        if not key or key in rows:
            return None
        role = milestone(title, detail, status)
        if role is None:
            continue
        try:
            day = date.fromisoformat(str(when)[:10])
        except ValueError:
            return None
        rows[key] = (day, role, _fold(title), _fold(status))
    if not rows:
        return None
    by_role = {k: sorted({v[0] for v in rows.values() if v[1] == k}) for k, _ in _MILESTONES}
    signed, draft, terms, offer, demo, lead = by_role.values()
    end = max(x[0] for x in rows.values())
    distinct_terms = {v[2] for v in rows.values() if v[1] == "bargain" and v[2]}
    if signed:
        if end != signed[-1] or any(row[0] >= signed[-1] and row[1] != "signed" for row in rows.values()):
            return None
        result, rule = "Closed", "completed_signature"
    elif terms and ((offer and offer[-1] < terms[0]) or (draft and draft[0] > terms[-1])):
        if len(distinct_terms) < 2 and not (offer and draft and offer[-1] < terms[0] <= terms[-1] < draft[0]):
            return None
        if (draft and draft[-1] < terms[0]) or (offer and offer[-1] > terms[-1]):
            return None
        result, rule = "Negotiation", "commercial_sequence"
    elif terms or draft:
        return None
    elif offer and (not demo or demo[-1] <= offer[-1]):
        result, rule = "Quote", "proposal"
    elif demo and not offer:
        result, rule = "Discovery", "requirements"
    elif lead and not (demo or offer):
        result, rule = "Qualification", "screening"
    else:
        return None
    return dict(task_focus=result, rule=rule, supporting_tasks=len(rows),
                commercial_tasks=len(distinct_terms), last_activity=end.isoformat())
