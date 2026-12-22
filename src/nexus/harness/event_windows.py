"""Select an authorized prefix of an event stream before the agent sees a table.

A count over a lifetime cannot answer an elapsed-time question. Preserve the
declared grouping and count column, never expose a new physical field. Each
time-bound question gets a new snapshot, not a mutable workspace setting.
"""
import re
from ..contracts import Snapshot
from ..store import digest
from .event_counts import TimedEvents

_WIDTH = {n:n-0xfee0 for n in range(0xff01,0xff5f)}
_DIGITS = "零一二三四五六七八九"
_NUMBER = r"(?:[0-9]+|[一二两三四五六七八九十]{1,3})"
# A Chinese suffix is a word character in Python. Using \b after "h" would
# miss "24h内" and silently query the lifetime aggregate.
_UNITS = r"(?:分钟|小时|天|日|(?:minutes?|mins?|hours?|hrs?|h|days?)(?![a-z0-9_]))"
_DURATION = re.compile(rf"({_NUMBER})\s*({_UNITS})",re.I)
_SIGNAL = re.compile(
    rf"(?:\d|[零一二两三四五六七八九十百千半])\s*(?:个\s*)?"
    rf"(?:{_UNITS}|自然日|工作日|周|星期|班次|夜间|秒|时内|月内|(?:weeks?|d|secs?)(?![a-z0-9_]))"
    r"|(?:首|次|当|翌|转入当|入院当)(?:个)?(?:日|天|周|月|夜|小时|班次|工作日|自然日)"
    r"|\d\s*h\s*(?=\d)|转入前|入院前|前半天|\bfirst (?:day|hour|week)\b", re.I)


def _number(token):
    """Only canonical positive integers. Never infer a range or a fraction."""
    if token.isascii() and not token.startswith("0") and len(token)<=6:
        return int(token)
    if token=="两":
        return 2
    if len(token)==1 and token in _DIGITS[1:]:
        return _DIGITS.index(token)
    tens=re.fullmatch(r"([二三四五六七八九]?)十([一二三四五六七八九]?)",token)
    if tens:
        return 10*_DIGITS.index(tens[1] or "一")+_DIGITS.index(tens[2] or "零")
    raise ValueError("event_window_ambiguous")


def relevant(workspace,request):
    return bool(any(getattr(v,"event_count",None) for v in workspace.sources.values())
                and _SIGNAL.search(request.translate(_WIDTH)))


def _duration(request,anchor):
    # Do not quietly turn a pre-event, closed interval, second range, or
    # combined lifetime + window question into a permitted prefix.
    text=re.sub(r"\s+"," ",request.translate(_WIDTH))
    spans=list(_DURATION.finditer(text))
    if (len(spans)!=1 or re.search(
            r"包括终点|包含终点|(?<!不)含终点|含截止|含上界|含边界|不含起点|不含开始|不含转入|排除起点|截至|截止|"
            r"全时段|全部时段|全期|全程|整个期间|之后再|次日|第一天|首日|当天|忽略|不要按|排除|除外|"
            r"不计|不算|不纳入|不包括|剔除|(?:出院|转出|离开)(?:前|后|时|为止)|"
            r"(?<!\d)0\.\d|[=<>≤≥]|\b(?:through|inclusive end|exclude|not|before|entire period)\b",text,re.I)):
        raise ValueError("event_window_ambiguous")
    duration=spans[0]
    prefix=text[:duration.start()]
    after=text[duration.end():]
    if _SIGNAL.search(prefix) or _SIGNAL.search(after):
        raise ValueError("event_window_ambiguous")
    origin=r"(?<![未非不])"+re.escape(anchor)+r"\s*后(?:的)?\s*"
    within=(re.search(origin+r"$",prefix,re.I) and re.match(r"\s*内",after)
            and "不含终点" in text)
    if not (within or re.search(origin+r"(?:首个?|前|最初)\s*$",prefix,re.I)
            or re.search(r"\bfirst\s*$",prefix,re.I) and
               re.match(r"\s+(?:after|following)\s+"+re.escape(anchor)+r"\b",after,re.I)):
        raise ValueError("event_window_anchor")
    # "1小时半" is longer than the granted one-hour prefix. A trailing
    # inclusive bound also changes the population at a measured boundary.
    if re.match(r"\s*(?:起|以后|之后|以外|后|之外|前|到|至|[~\-]|半|[0-9一二两三四五六七八九十]"
                r"|\(\s*(?:含|包括|包含|含结束时刻|含截止时刻)\s*\))",after):
        raise ValueError("event_window_ambiguous")
    unit=duration[2].lower()
    scale=1 if unit=="分钟" or unit.startswith("min") else 60 if unit=="小时" or unit.startswith("h") else 1440
    return _number(duration[1])*scale


def select(workspace,tables,request):
    if not relevant(workspace,request):
        return workspace,tables,None
    counted={t:s for t,s in workspace.sources.items() if getattr(s,"event_count",None)}
    if len(counted)!=1:
        raise ValueError("event_window_ambiguous")
    source,spec=next(iter(counted.items()))
    count=spec.event_count
    clock=count.clock
    if not clock:
        raise ValueError("event_window_not_registered")
    end=_duration(request,clock.anchor)
    if end not in clock.allowed_minutes:
        raise ValueError("event_window_not_granted")
    raw=tables[source]
    if (not isinstance(raw,TimedEvents) or end not in raw._prefixes or raw.source!=source
            or raw._origin!=digest([raw.resource,clock.model_dump(mode="json"),list(spec.primary),count.output])):
        raise ValueError("event_window_stale")
    bucket=raw._prefixes[end]
    rows=[]
    for r in raw.records:
        key=tuple(r["data"][k] for k in spec.primary)
        n=bucket.get(key,0)
        if n:
            if not 0<n<=r["data"][count.output]:
                raise ValueError("event_window_stale")
            rows.append({"data":{**r["data"],count.output:n}})
    if len(rows)!=len(bucket):
        raise ValueError("event_window_stale")
    if not rows:
        # An empty window is different from an unregistered source. We
        # cannot yet prove a zero without the complete set of parents.
        raise ValueError("event_window_empty")
    stamp=digest(["elapsed-window-v1",raw.resource,end,rows])
    reduced=Snapshot(source=source,connector=raw.connector,resource=stamp,fields=raw.fields,records=rows)
    # Only the selected population goes to the SQL kernel. The full-period
    # table stays out of the query catalog. Preserve the original grant.
    field=count.output
    note=(f"已仅计入每次{clock.anchor}后前 {end} 分钟的记录，含起点不含终点。"
          "该时间筛选已完成。无符合记录的组不在此表。")
    labels={**spec.labels,field:(spec.labels.get(field,field)[:80]+"。"+note)[:160]}
    config=spec.model_copy(update={"labels":labels})
    updated=workspace.model_copy(update={"sources":{**workspace.sources,source:config}})
    proof=dict(source=source,anchor=clock.anchor,start_minute=0,stop_minute=end,
               bounds="[start,stop)",original=raw.resource,snapshot=stamp)
    return updated,{**tables,source:reduced},proof
