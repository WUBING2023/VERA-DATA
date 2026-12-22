"""Local evidence from rate schedules, service standards and conversations.

These operations provide review candidates, never publishable policy judgments.
No lookup uses the question, an article identifier, a task number or a prior run.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import html
import re


def _lines(value):
    if not isinstance(value, str) or len(value) > 150000:
        return []
    text = re.sub(r"<(?:br\s*/?|/p|/li)>", "\n", html.unescape(value), flags=re.I)
    text = re.sub(r"<[^>]{1,300}>", " ", text).replace("**", "")
    # Some source connectors return a literal backslash-n, others decode it.
    return text.replace("\\r\\n", "\n").replace("\\n", "\n").splitlines()


_RATE = re.compile(
    r"(?P<pct>\d+(?:\.\d+)?)\s*%\s*(?:discount|off)\s+(?:for |on )?"
    r"(?:(?:purchases?|orders?|spend|transactions?)\s+)?(?:over|of at least|exceeding|above|from)\s*"
    r"(?P<unit>[$€£])(?P<floor>[0-9]+(?:,[0-9]{3})*(?:\.\d+)?)\b", re.I)
_RATE_CN = re.compile(r"(?:订单|结算|消费|购买)(?:金额)?(?:满|超[过]?|达到)\s*(\d+(?:,\d{3})*(?:\.\d+)?)"
                      r"\s*元[，, ]*(?:可享|优惠|折扣|减免|享受|打折|减)[^\d\n]{0,6}(\d+(?:\.\d+)?)\s*[%％]")
_EXCEPTION = re.compile(r"\b(?:except(?:ions?)?|unless|excluding|only for|limited to|coupon required|"
                        r"up to|do not apply|not eligible)\b|除外|仅限|不适用|不可叠加|另行审批|例外", re.I)


def discount_bands(text):
    """Read a monotone schedule of checkout discounts, retaining currency and line."""
    parsed = []
    for i, line in enumerate(_lines(text), 1):
        for m in _RATE.finditer(line):
            parsed.append((m["unit"], m["floor"], m["pct"], i))
        for m in _RATE_CN.finditer(line):
            parsed.append(("元", m[1], m[2], i))
    if not parsed or len(parsed) > 64:
        return []
    raw = []
    checkout = bool(re.search(r"check[ -]?out|at the register|结算|收银", text, re.I))
    caveat = bool(_EXCEPTION.search(text))
    for unit, floor, percent, i in parsed:
        if len(floor) > 20 or len(percent) > 8:
            return []
        threshold, rate = Decimal(floor.replace(",", "")), Decimal(percent)
        if not (0 <= rate <= 100 and 0 <= threshold < 10**15):
            return []
        if (threshold.as_tuple().exponent < -4 or rate.as_tuple().exponent < -4):
            return []
        raw.append((threshold, rate, unit, i))
    raw.sort()
    if len({r[2] for r in raw}) != 1 or len({r[0] for r in raw}) != len(raw):
        return []
    if any(x[1] > y[1] for x,y in zip(raw,raw[1:])):
        return []
    return [dict(floor_amount=floor, reduction_pct=rate, currency=unit, line_no=i,
                 checkout=checkout, conditional=caveat) for floor, rate, unit, i in raw]


def discount_preview(bands, gross, net):
    """Do all admissible boundary interpretations give the same entitlement?

    No entitlement is asserted for a bare quote. The model may reason about
    a prospective checkout, but never infer that a payment took place.
    """
    if not bands or any(r["conditional"] for r in bands) or len({r["currency"] for r in bands}) != 1:
        return None
    try:
        gross, net = Decimal(str(gross)), Decimal(str(net))
    except InvalidOperation:
        return None
    if not (gross.is_finite() and net.is_finite() and gross > 0 and 0 <= net <= gross):
        return None
    def rate_for(x, inclusive):
        return max((r["reduction_pct"] for r in bands
                    if x > r["floor_amount"] or inclusive and x == r["floor_amount"]), default=Decimal(0))
    rates = {rate_for(v, inc) for v in (gross, net) for inc in (True, False)}
    if len(rates) != 1:
        return None
    return rates.pop()


_VOLUME = re.compile(r"\b(?:volume|quantity|units?)\s*[:=]\s*(\d{1,8})\b|(?:数量|批量)[：:]\s*(\d{1,8})")
_SPAN = re.compile(r"(?<![\d.-])(?P<low>\d{1,4}|an?|one|single)(?:\s+(?:single))?"
                   r"(?:\s*(?:to|[-–—~至到])\s*(?P<high>\d{1,4}))?\s*"
                   r"(?P<unit>days?\b|weeks?\b|天|周)", re.I)
_IMPL = re.compile(r"\b(?:implement(?:ation|ing)?|setup|deployment|install(?:ation|ing)?|delivery|shipping|"
                   r"response|turnaround|resolution|onboarding|fulfil[l]?ment)\b|实施|部署|安装|发货|交付|响应|履约",re.I)
_SCOPE = (
    ("deployment", re.compile(r"implement|install|setup|deploy|onboarding|实施|部署|安装",re.I)),
    ("delivery", re.compile(r"deliver|shipping|fulfil|交付|发货|履约",re.I)),
    ("support", re.compile(r"response|resolution|turnaround|响应",re.I)),
)
_NEGATED = re.compile(r"\b(?:not|never|instead of|cancel\w*|used to|would have|no longer|incorrect|mistaken|"
                      r"misunderstood|disregard|before|ago|previously)\b|取消|之前|不再|错误|并非|改为|原来",re.I)


def _scope(s):
    kinds = [name for name, rx in _SCOPE if rx.search(s)]
    return kinds[0] if len(kinds) == 1 else None


def _days(match):
    lo = int(match["low"]) if match["low"].isdigit() else 1
    hi = int(match["high"] or lo)
    multiplier = 7 if match["unit"].lower().startswith(("week","周")) else 1
    if not 0 < lo <= hi <= 3650:
        return None
    return lo * multiplier, hi * multiplier


def service_bands(title, body):
    """Extract only explicit volume observations, without filling any gaps."""
    lines = _lines(body)
    subject = _scope((title or "")[:300])
    if not subject or not lines:
        return []
    levels = [(i+1, m) for i, line in enumerate(lines)
              if (m := _VOLUME.search(line.lower()))]
    if not levels or len(levels)>64:
        return []
    answer = []
    for k, (n, match) in enumerate(levels):
        end = levels[k+1][0]-1 if k+1 < len(levels) else len(lines)
        scope = " ".join(lines[n-1:min(end,n+2)])
        duration = _SPAN.search(scope)
        if not duration or _NEGATED.search(scope[:duration.start()]):
            return []
        span = _days(duration)
        volume = int(match[1] or match[2])
        if not span or span[0] != span[1] or volume <= 0:
            return []
        answer.append(dict(service=subject, units=volume, days=span[0], line_no=n,
                           conditional=bool(re.search(r"subject to|depending on|exception|前提|视情况|例外|另行约定",
                                                      body, re.I))))
    answer.sort(key=lambda row:row["units"])
    if any(x["units"] == y["units"] or x["days"] > y["days"] for x,y in zip(answer,answer[1:])):
        return []
    return answer


def duration_statements(body):
    """Bound a duration to an actual service statement. Questions are not assertions."""
    found = []
    for i, line in enumerate(_lines(body),1):
        for sentence in re.split(r"(?<=[!?。.？])\s+", line):
            if not _IMPL.search(sentence) or _NEGATED.search(sentence) or re.search(r"[?？]",sentence):
                continue
            kind = _scope(sentence)
            spans = list(_SPAN.finditer(sentence))
            if not kind or len(spans) != 1 or len(sentence) > 720:
                continue
            m = spans[0]
            bounds = _days(m)
            if not bounds or re.search(r"working day|business day|工作日|at least|no more than|within|up to|至少|最多",
                                       sentence, re.I):
                continue
            found.append(dict(service=kind, min_days=bounds[0], max_days=bounds[1], line_no=i,
                              estimate=bool(re.search(r"typical|about|roughly|expect|usually|estimate|可能|预计|大约",
                                                      sentence, re.I))))
    return found


def duration_review(bands, units, declared):
    """Test a stated range against the *upper* neighboring observation.

    A positive flag requires a strictly separated interval. Extrapolation is
    never allowed. Non-grid observations remain review-only even if separated.
    """
    if not bands or declared is None:
        return None
    try:
        units = Decimal(str(units))
    except InvalidOperation:
        return None
    if not units.is_finite() or units <= 0 or units != units.to_integral_value():
        return None
    matching = [p for p in bands if p["service"]==declared["service"]]
    below = [p for p in matching if p["units"] <= units]
    above = [p for p in matching if p["units"] >= units]
    if not above or not below:
        return None
    left = max(below,key=lambda p:p["units"])
    right = min(above,key=lambda p:p["units"])
    if left["days"] > right["days"]:
        return None
    exact=left["units"]==right["units"]
    return dict(lower_units=left["units"],upper_units=right["units"],
                lower_days=left["days"],upper_days=right["days"],
                exact_volume=exact,exceeds_range=declared["min_days"]>right["days"],
                requires_review=not exact or declared["estimate"] or left["conditional"] or right["conditional"])
