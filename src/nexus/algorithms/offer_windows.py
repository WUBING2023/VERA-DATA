"""Evidence for eligibility and duration of named service offers.

A waiting period, an expiry since purchase and a lifetime since activation
have different clocks. Never use a default activation date to approve or
reject a customer. Retrieve full source passages by original line number.
"""
from __future__ import annotations

from datetime import date
import re
import unicodedata
from .operating_terms import _lines

_SERVICE = r"(?:Package|Plan|Program(?:me)?|Upgrade|Extension|Service|Add-on|Module|Option|Coverage|Warranty|Workshop|Subscription)"
_NAME = re.compile(r"\b((?:[A-Z][\w-]{1,32}\s+){1,5}" + _SERVICE + r")\b")
_QUOTED = re.compile(r"""['“"‘《「]([\w][\w /+-]{1,73})[.!]?['”"’》」]""")
_OFFER = re.compile(r"\b(?:offer(?:s|ed|ing)?|suggest(?:ed|ing)?|recommend(?:ed|ing)?|schedule[ds]?|"
                    r"grant(?:ed|ing)?|propose[ds]?|arrang(?:e[ds]?|ing)|book(?:ed|ing)?|enrol(?:l|led)?|"
                    r"approve[ds]?|sign(?:ed)? up|provid(?:e[ds]?|ing))\b|推荐|安排|建议|提供|承诺|预订|批准",re.I)
_NO = re.compile(r"\b(?:not|cannot|can't|don't|won't|no|never|if|unless|declined|refused|cancel\w*|instead|avoid|ineligible|withdraw\w*|"
                 r"disregard|asked|subject to|would you|have you|can you)\b|取消|不再|拒绝|不得|暂缓|如果|能否|例外|"
                 r"不(?:能|可|会|建议|安排|提供|承诺)|没有|尚未|并未|未曾|暂不|除外|需另行|须另行",re.I)
_DAYS = re.compile(r"(?<![\d.\-,])(\d{1,4})\s*(days?|weeks?|天|周)(?![a-z])",re.I)
_SINCE = re.compile(r"\b(?:purchas\w*|transaction|order date)\b|购买|下单|签单",re.I)
_DEPLOY = re.compile(r"\b(?:deployment|activation|go[- ]live|installation|opting|date of upgrade)\b|部署|激活|上线|安装",re.I)
_VALID = re.compile(r"\b(?:availab\w*|valid\w*|eligib\w*|access|activat\w*|expire\w*)\b|可用|有效|享受|启用|到期",re.I)
_TIME = re.compile(r"\b(?:within|up to|for (?:a )?(?:duration of )?|valid(?:ity)?(?: period)? of |expires? (?:in|after)|"
                   r"no later than|through)\b|以内|(?:天|周)内|有效期|仅限|不超过",re.I)
_DELAY = re.compile(r"\b(?:only after|at least|starting|beginning|from day|no earlier than|wait(?:ing)?|"
                    r"once|not until)\b|至少|才可|届满|之后方可|方能",re.I)

# Apply speech polarity to the action, never to the service name or to a
# date in a different clause. Policy text has a separate parser. A matched
# service in a question, a denial or a quoted request is not a commitment.
_NEGATED_PREDICATE = re.compile(
    r"(?:未|没|不|无法|否认|并非|并不是|未必|难以)"
    r"(?:曾经?|能|有|可(?:以)?|会|肯|再|已(?:经)?|打算|准备|计划|想|愿意|法|予以|来|要|同意|"
    r"及时|按时|如期|正式|正常|直接|立即|继续|实际(?:上)?|真正|成功){0,4}"
    r"(?:(?:为|给|替)(?:您|你们?|贵方|客户|用户|对方))?\s*$"
    r"|(?:\b(?:unable|decline[ds]?|den(?:y|ies|ied)|refuse[ds]?|fail(?:ed|s)?)\b|\b\w+n['’]t)"
    r"(?:\s+[\w'-]+){0,3}\s*$",re.I)
_HEARSAY = re.compile(
    r"(?:客户|用户|来电人|对方)(?:希望|要求|让|表示|请求|问|声称|说|称|[:：])|"
    r"^(?:请(?:您|你|协助|帮忙|帮我)?(?:安排|提供|批准|预订)|转发[:：]|转述[:：])|"
    r"\b(?:customer|client|buyer)\s+(?:requested|asked|claims?|said|wants?)\b|"
    r"^please\s+(?:arrange|book|provide|offer|schedule)\b",re.I)


def _norm(s):
    return " ".join(unicodedata.normalize("NFKC",str(s or "")).casefold().split())


def _names(lines):
    found = set()
    for line in lines:
        for m in _QUOTED.finditer(line):
            name = _norm(m[1])
            if 2 <= len(name.split()) <= 8 or re.fullmatch(r"[\u4e00-\u9fff]{3,25}", name):
                found.add(name)
        for m in _NAME.finditer(line):
            name = re.sub(r"^(?:The|This|Our|Your|A|An)\s+","", m[1])
            if len(name.split()) >= 2:
                found.add(_norm(name))
    return sorted(found)


def windows(text):
    """Keep independently anchored limits and mark ambiguous language explicitly."""
    lines = _lines(text)
    names = _names(lines)
    if not names or len(names)>32:
        return []
    clocks = []
    for i,line in enumerate(lines,1):
        for sent in re.split(r"(?<=[.?!。！？])\s*",line):
            if len(sent)>1000 or not _VALID.search(sent) or _NO.search(sent):
                continue
            amounts=list(_DAYS.finditer(sent))
            if len(amounts) != 1 or bool(_SINCE.search(sent))==bool(_DEPLOY.search(sent)):
                continue
            m=amounts[0]
            days=int(m[1])*(7 if m[2].lower().startswith(("w","周")) else 1)
            if not 0 < days <= 3650:
                continue
            anchor="purchase" if _SINCE.search(sent) else "activation"
            lower,upper=bool(_DELAY.search(sent)),bool(_TIME.search(sent))
            mode="unclear" if lower==upper else "minimum" if lower else "maximum"
            listed=[k for k in names if k in _norm(sent)]
            if not listed and len(names)==1:
                listed=names
            if len(listed)!=1:
                continue
            clocks.append(dict(offer=listed[0],anchor=anchor,mode=mode,days=days,policy_line=i))
    return clocks


def proposals(body, names):
    """Require a positive action about this exact named offer in the author's own text."""
    mentions=[]
    for i,line in enumerate(_lines(body),1):
        if re.match(r"\s*(?:>|On .+ wrote:|[- ]*Original Message|发件人[:：])",line,re.I):
            break
        for sentence in re.split(r"(?<=[.?!])\s+|(?<=[。！？])\s*",line):
            if (not _OFFER.search(sentence) or re.search(r"[?？]",sentence)
                    or _HEARSAY.search(sentence.strip())):
                continue
            # An earlier negative about a different event ("not activated
            # yet, but I have arranged…") does not negate a completed action.
            shift=re.search(r"[，,]\s*(?:不过|但(?:是)?)\s*(?:我们?|本人|本公司)已(?:经)?",sentence)
            if (shift and not _OFFER.search(sentence[:shift.start()])
                    and not re.search(r"如果|假如|除非|引述|[:：]",sentence[:shift.start()])):
                sentence=sentence[shift.end():]
            if (_NO.search(sentence)
                    or any(_NEGATED_PREDICATE.search(sentence[max(0,m.start()-60):m.start()])
                           for m in _OFFER.finditer(sentence))):
                continue
            clean=_norm(sentence)
            matched=[n for n in names if n in clean and (not n.isascii() or
                       re.search(r"(?<!\w)"+re.escape(n)+r"(?!\w)",clean))]
            if len(matched)==1:
                mentions.append((matched[0],i))
    return mentions


def elapsed(a,b):
    try:
        start,end=(date.fromisoformat(str(t)[:10]) for t in (a,b))
    except (TypeError,ValueError):
        return None
    return (end-start).days if start<=end else None


def check(conditions,sent_at,purchased_at,activated_at=None):
    """Compare one offer, without converting a screening alert to a breach."""
    if not conditions or len({c["offer"] for c in conditions})!=1:
        return []
    clocks=dict(purchase=purchased_at,activation=activated_at)
    results=[]
    for row in conditions:
        days=elapsed(clocks[row["anchor"]],sent_at)
        same={r["days"] for r in conditions if r["anchor"]==row["anchor"] and r["mode"]==row["mode"]}
        if days is None:
            status="missing_clock"
        elif len(same)>1:
            status="conflict"
        elif row["mode"]=="unclear":
            status="interpretation_needed"
        elif (row["mode"]=="maximum" and days>row["days"]) or (row["mode"]=="minimum" and days<row["days"]):
            status="outside_window"
        else:
            status="within_window"
        results.append(dict(**row, elapsed_days=days, window_status=status,
                            exceeds_stated_days=None if days is None else days>row["days"],
                            needs_review=status not in {"outside_window","within_window"}))
    return results
