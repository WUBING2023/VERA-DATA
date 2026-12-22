"""Read-only feature extraction for structured analysis of descriptive columns.

These are schema roles, never task identifiers. The caller must explicitly enable
a role library. Each uncertain extraction yields NULL, never an adjudicated fact.
Ported from the repository's DAB prose, directory and article implementations.
"""
from collections import Counter
import json
import re
import unicodedata

_PLACE = r"([A-Z][A-Za-z.'-]+(?: (?:of|the|[A-Z][A-Za-z.'-]+)){0,4}),\s*([A-Z]{2})\b"
_LOCATION = re.compile(r"\b(?i:in|at)\s+"+_PLACE)
_SITE = re.compile(r"\b(?i:this|our|the|its|that)\s+"+_PLACE+
                   r"(?=\s+(?i:location|branch|office|campus|facility|store|site|clinic)\b)")
_WORD = r"(?:[A-Z0-9][A-Za-z0-9&'/-]*|\([A-Z][A-Za-z -]*\))"
_ITEM = re.compile(r"(?<![A-Za-z0-9/])"+_WORD+r"(?:\s+(?:(?:&|of|and|for|in)\s+)?"+_WORD+r"){0,7}")
_INTRO = re.compile(
    r"\b(?:such as|categorized (?:under|as)|categor(?:ies|y) (?:of|include)|including|"
    r"services in|specializ(?:es|ing) in|destination for|featuring|within the|realm of|"
    r"selection of|enjoying|an array of|showcasing|seeking|fields? of|areas? of|mix of|"
    r"ranging from|(?:options|solutions) (?:in|for)|encompassing)\s+")
_REPO_ID = r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*"
_EXPLICIT = re.compile(r"\b(?:project|repository|repo|name)\s+(?:(?:named|called)\s+)?[\x60\x22']?("
                       + _REPO_ID + r")(?![\w/.-])", re.I)
_REPO = re.compile(r"(?<![\w/.-])(" + _REPO_ID + r")(?![\w/.-])")
_NUMBER = r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_CLOCK = re.compile(r"^(\d{1,2})(?::([0-5]\d))?\s*([AP]M)$", re.I)
_WEEKDAYS = set("Monday Tuesday Wednesday Thursday Friday".split())
_COMPANY = re.compile(r"^([^\r\n]{2,175}?)\s+(?:is|are|was|operates|provides|offers|specializes|seeks|tracks|"
                      r"focuses|engages|invests|aims|delivers|serves|manages|manufactures|develops|produces|"
                      r"designs|owns|represents|sells|markets|offers|runs|holds|functions|has|conducts|acts)\b")
_TOPICS = {
    "Sports": "football soccer basketball baseball rugby cricket tennis golf hockey olympics coach striker pitcher quarterback racing tournament champions match playoffs stadium nba nfl nhl mlb arsenal derby wicket medal athlete score scored club",
    "Business": "stocks shares investors earnings profit sales merger acquisition market markets dollar company companies oil bank banking futures economy economic prices inflation trade revenue corporate shares exchange bond bonds debt business employment jobs wall street",
    "Science/Technology": "software microsoft internet computer computers technology mobile phone wireless nasa spacecraft planet satellite science scientific research scientists chip security linux apple google ibm digital game games online web download network server telecom researchers genetics moon mars",
    "World": "president prime minister election country diplomatic war attack killed violence nations government police iraq israeli palestinian pakistan russia russian france germany protest court accused summit foreign parliament military washington troops ukraine bomb agency disaster storm hurricane prison",
}
_TOPICS = {key: frozenset(terms.split()) for key, terms in _TOPICS.items()}


def only(values):
    values = set(values)
    return next(iter(values)) if len(values) == 1 else None


def _counters(label, verb):
    parts = [r"\b" + _NUMBER + r"\s+" + label + r"\b",
             r"\b" + label + r"(?:\s+count)?\s*(?:(?:of|is|are|at)\s+|[:=]\s*)" + _NUMBER + r"\b"]
    if verb:
        parts.append(r"\b" + verb + r"\s+" + _NUMBER + r"\s+times?\b")
    return [re.compile(p, re.I) for p in parts]


_COUNTERS = {k: _counters(pattern, v) for k, pattern, v in
             (("reported_stars", "stars?", "starred"), ("reported_forks", "forks?", "forked"),
              ("reported_open_issues", "open issues?", None))}


def repository(prose):
    aliases = [x.rstrip(".") for x in (_EXPLICIT.findall(prose) or _REPO.findall(prose))]
    name = only(x.casefold() for x in aliases)
    label = next((x for x in aliases if x.casefold() == name), None)
    if not aliases:
        parts=re.findall(r"\b(?:project|repository) ([\w.-]+) is hosted on github under the organization ([\w.-]+)",prose,re.I)
        if len(parts)==1:
            label=parts[0][1].rstrip(".")+"/"+parts[0][0]
    result = {"repository": label}
    for label, exprs in _COUNTERS.items():
        hits = [v.replace(",", "") for p in exprs for v in p.findall(prose)]
        result[label] = only(int(v) for v in hits if len(v) < 19)
    return result


def _flag(token):
    if token is None:
        return None
    if isinstance(token, dict):
        flags = [_flag(item) for item in token.values()]
        return True if True in flags else False if False in flags else None
    if isinstance(token, bool):
        return token
    text = str(token).strip().casefold().lstrip("u").strip("'\"")
    if text in {"yes", "true", "paid", "free"}:
        return True
    if text in {"none", "no", "false"}:
        return False
    if text.startswith("{"):
        flags = re.findall(r":\s*(true|false)\b", text)
        if flags:
            return "true" in flags
    return None


def enumerated_labels(text):
    """Parse title-cased lists after a description cue. Never treat an address as a label."""
    groups = []
    for marker in _INTRO.finditer(text or ""):
        tail = text[marker.end():marker.end()+500].lstrip("'\u2018\u201c\"")
        items = []
        for part in re.split(r",\s*(?:(?:and(?: also)?|to)\s+)?|\s+and\s+",tail):
            if items:
                part=re.sub(r"^(?:a|an|the) (?=[A-Z])","",part)
            tag = _ITEM.match(part.strip())
            if not tag and not items:
                fallback=re.match(r"(?:[a-z]+ ){1,2}([A-Z].*)",part.strip())
                if fallback and "," in tail and marker[0].strip() in {"enjoying","featuring","seeking"}:
                    part=fallback[1]
                    tag=_ITEM.match(part)
            if not tag:
                break
            items.append(tag[0].rstrip("'"))
            if tag.end() < len(part.strip()):
                break
        if items and (len(items)>1 or marker[0].strip() not in {
                "seeking","mix of","ranging from","encompassing","areas of","field of","fields of"}):
            groups.append(tuple(sorted(set(items))))
    return list(only(groups) or ())


def directory(prose, attributes):
    location = only(_LOCATION.findall(prose or "") + _SITE.findall(prose or ""))
    names = enumerated_labels(prose)
    try:
        parsed = json.loads(attributes or "{}")
    except (ValueError, TypeError, RecursionError):
        parsed = {}
    flags = parsed if isinstance(parsed, dict) else {}
    return {"location_city": location[0] if location else None, "location_state": location[1] if location else None,
            "category_labels": names or None, "takes_credit_cards": _flag(flags.get("BusinessAcceptsCreditCards")),
            "has_bike_parking": _flag(flags.get("BikeParking")), "has_business_parking": _flag(flags.get("BusinessParking")),
            "has_wifi": _flag(flags.get("WiFi"))}


def _minutes(token):
    match = _CLOCK.fullmatch(token.strip())
    if not match or not 1 <= int(match[1]) <= 12:
        raise ValueError("unknown_clock")
    return int(match[1]) % 12 * 60 + int(match[2] or 0) + (720 if match[3].upper() == "PM" else 0)


def weekday_close(hours):
    if not hours:
        return None
    closes = []
    try:
        for day, opening in json.loads(hours):
            if day not in _WEEKDAYS or opening == "Closed":
                continue
            if opening == "Open 24 hours":
                closes.append(1440)
                continue
            for interval in opening.split(","):
                first, last = [p.strip() for p in re.split("[–-]", interval)]
                end = _minutes(last)
                if _CLOCK.fullmatch(first):
                    start = _minutes(first)
                else:
                    start = min((_minutes(first + "AM"), _minutes(first + "PM")),
                                key=lambda x: (end - x) % 1440 or 1440)
                closes.append(end + 1440 if end <= start else end)
    except (ValueError, TypeError, AttributeError, RecursionError):
        return None
    return max(closes, default=None)


def topic(title, body):
    tokens = Counter(re.findall("[a-z0-9]+", (title or "").casefold()))
    details = Counter(re.findall("[a-z0-9]+", (body or "").casefold()))
    scores = {k: sum(3 * min(tokens[w], 1) + min(details[w], 2) for w in words) for k, words in _TOPICS.items()}
    return max(scores, key=scores.get) if max(scores.values()) else "World"


def company(prose):
    match = _COMPANY.match(prose)
    return match[1].strip() if match else None


def text_key(value):
    value = unicodedata.normalize("NFKD", value or "").casefold()
    return "".join(x for x in value if x.isalnum()) or None
