"""Lexical and AST features shared by the pinned outcome verifier.

No SQL identifiers or raw values are used as feature names. Use only inside
a task and discard the feature map after inference. The feature order is
part of the frozen Train model's wire format.
"""

from collections import Counter, defaultdict
import re
from sqlglot import parse_one, exp as e
from .sql_grounding.plans import bindings

REF = {"id", "identifier", "key", "code", "number", "ref", "no", "num", "uid", "index"}
NAME = {
    "name",
    "title",
    "surname",
    "forename",
    "firstname",
    "lastname",
    "label",
    "description",
}
TIME = {
    "day",
    "time",
    "timestamp",
    "date",
    "year",
    "born",
    "birth",
    "age",
    "month",
    "period",
}
AMOUNT = {
    "sum",
    "cost",
    "total",
    "price",
    "money",
    "amount",
    "salary",
    "score",
    "credit",
    "rate",
    "percent",
    "point",
    "fee",
    "balance",
}
PERSON = {
    "email",
    "phone",
    "address",
    "gender",
    "sex",
    "street",
    "zip",
    "location",
    "city",
    "county",
    "state",
    "country",
}
ATT = {
    "rank",
    "order",
    "position",
    "level",
    "status",
    "color",
    "language",
    "category",
    "type",
    "size",
    "class",
}
FILTER = {
    "when",
    "where",
    "whose",
    "with",
    "having",
    "under",
    "after",
    "before",
    "below",
    "over",
    "more",
    "less",
    "among",
    "if",
    "that",
    "than",
    "above",
    "who",
    "from",
    "between",
    "during",
    "at",
    "without",
    "in",
    "of",
    "by",
    "based",
    "within",
    "are",
    "is",
    "were",
    "was",
}
ASK = {
    "find",
    "show",
    "display",
    "indicate",
    "what",
    "which",
    "name",
    "who",
    "when",
    "where",
    "list",
    "give",
    "provide",
    "tell",
    "return",
    "get",
    "include",
    "state",
    "specify",
    "detail",
    "also",
    "how",
    "explain",
    "identify",
    "report",
    "both",
}
SING = {
    "men": "man",
    "women": "woman",
    "children": "child",
    "people": "person",
    "identifiers": "id",
    "identifier": "id",
    "ids": "id",
    "surnames": "surname",
    "years": "year",
    "addresses": "address",
    "names": "name",
    "dates": "date",
    "times": "time",
    "average": "average",
    "means": "mean",
    "sums": "sum",
}
STOP = {
    "a",
    "an",
    "the",
    "of",
    "on",
    "with",
    "by",
    "or",
    "to",
    "as",
    "which",
    "is",
    "for",
    "in",
    "to",
    "at",
    "all",
    "has",
    "have",
    "their",
    "its",
    "was",
    "that",
}


def lemma(s):
    if s in SING:
        return SING[s]
    if len(s) > 4 and s.endswith("ies"):
        return s[:-3] + "y"
    if (
        len(s) > 3
        and s.endswith("s")
        and not s.endswith(("ss", "us", "is", "ous", "as"))
    ):
        return s[:-1]
    return s


def words(s):
    return tuple(
        lemma(x)
        for x in re.findall(
            r"[a-z]+|\d+|[,;?.:%]", re.sub("([a-z])([A-Z])", r"\1 \2", s).casefold()
        )
    )


def field(s):
    return set(words(s)) - STOP - {".", ",", "?", ":", ";", "%"}


PAT = {
    "list": r"\b(?:list|show|what are|who are|display|state|tell|give|specify|find|provide|indicate)\b",
    "wh": r"\b(?:what|which|who|where|when|whose|whom)\b",
    "who": r"^(?:who|which|whose)\b",
    "how": r"\bhow (?:many|often|much|long|old)\b",
    "count": r"how many|how often|number of|\bcount\b|quantity of",
    "sum": r"\bsum\b|\btotal\b|combined|altogether|amount of",
    "avg": r"average|\bavg\b|\bmean\b",
    "desc": r"\b(?:highest|top|most|greatest|last|latest|oldest|largest|longest|max|maximum|maximum of|best|heaviest|descending)\b",
    "asc": r"\b(?:lowest|bottom|least|first|earliest|youngest|smallest|shortest|min|minimum|worst|ascending)\b",
    "ratio": r"\b(?:percentage|percent|rate|ratio|fraction|share|proportion|portion)\b|%",
    "distinct": r"\b(?:different|unique|distinct|separate|kinds|types|how many kinds)\b",
    "multiplicity": r"\b(?:times|every|each|per|for all|every single|separately|respective|individually|together)\b",
    "neg": r"\b(?:not|no|never|other than|excluding|except|without|neither|unable|non)\b",
    "range": r"\b(?:from|between|before|after|in the year|within|ago|over|prior|during)\b",
    "ineq": r"greater than|over|less than|lower than|more than|higher than|at least|at most|above|under|below",
    "contain": r"\b(?:contains?|starts?|begins?|ends?|includes?|including|substring|part of|text)\b",
    "difference": r"\b(?:difference|gap|increase|decrease|change|how much more|compare|older|younger|duration|span|apart|more than)\b",
    "when": r"\b(?:day|days|year|years|age|time|date|born|month|when|hour|hours|minute|minutes)\b",
    "yesno": r"^(is|are|can|do|does|was|were|has|have|did|will|had)\b|\bwhether\b",
    "order": r"order|ordered|sort|rank|ascending|descending|alphabetical",
    "colid": r"\b(?:id|code|key|unique identifier|number|ref|ids|codes)\b",
    "name": r"\b(?:name|names|title|titles|full name|nickname)\b",
    "multi": r"\band (?:the|who|their|his|her|what|when|where|How|which)\b|with their|along with|include|also |both |, |respectiv|each of|\?.+\w|as well|in addition",
    "scope": r"\b(?:of the|among|out of|for each|for every|by the|who have|of all|per)\b",
    "number": r"\b\d+\b",
    "null": r"\b(?:not known|unknown|empty|null|missing|without|not recorded|no information|never|has no)\b",
}
GRPS = {
    "ref": REF,
    "name": NAME,
    "time": TIME,
    "person": PERSON,
    "amount": AMOUNT,
    "attribute": ATT,
}
OPS = (
    "add",
    "sub",
    "mul",
    "div",
    "mod",
    "avg",
    "max",
    "min",
    "count",
    "sum",
    "round",
    "case",
    "if",
    "dpipe",
    "concat",
    "like",
    "ilike",
    "cast",
    "is",
    "in",
    "or",
    "gt",
    "gte",
    "lt",
    "lte",
    "neq",
    "eq",
    "not",
    "distinct",
    "order",
    "group",
    "having",
    "window",
    "select",
    "subquery",
    "limit",
    "join",
    "where",
    "union",
    "except",
    "intersect",
    "exists",
    "between",
    "coalesce",
    "timestamptrunc",
    "timetostr",
    "null",
    "star",
    "abs",
    "neg",
    "extract",
)


def lex(s):
    return frozenset(field(s))


def frac(a, b):
    return len(a & b) / max(1, len(a))


def ratio(n, d):
    return n / max(1, d)


def question(q, h):
    q = q.strip()
    t = q.casefold()
    z = h.casefold()
    w = words(q)
    out = {k: int(bool(re.search(pat, t))) for k, pat in PAT.items()}
    out.update(
        words=len(w),
        hints=len(words(h)),
        and_n=w.count("and"),
        or_n=w.count("or"),
        qmark=q.count("?"),
        commas=q.count(","),
        quotes=q.count("'") + q.count('"'),
        digits=len(re.findall(r"\b\d+\b", q)),
        clauses=sum(c in ASK for c in w),
        output_mentions=sum(c in NAME | REF | TIME | AMOUNT | PERSON | ATT for c in w),
    )
    for k, a in GRPS.items():
        out["ask_" + k] = len(set(w) & a)
    for term, pat in dict(
        avg=r"\b(avg|average|mean)\b",
        count=r"\b(count|number of)\b",
        distinct=r"\bdistinct\b",
        percent=r"percent|\b100\b",
        divide=r"/|divide|ratio",
        compare=r"[<>]",
        aggregation=r"sum|multiply|\*|difference|minus|plus",
        order=r"min|max|order",
        assignment=r"=",
        date=r"\byear|strftime|\d{4}",
        and_op=r"\band\b",
        neg=r"\bnot\b|!=|<>",
    ).items():
        out["hint_" + term] = len(re.findall(pat, z))
    return out


def litval(s):
    return re.sub(r"[\W_]+", "", s.casefold())


def plan(q, h, s, m):
    r = parse_one(s, read="sqlite")
    if not isinstance(r, (e.Select, e.Union, e.Intersect, e.Except)) or r.find(e.Rand):
        return
    top = r if isinstance(r, e.Select) else r.find(e.Select)
    if not top or not top.expressions:
        return
    lookup = bindings(r, m)
    qm = lex(q)
    hm = lex(h)
    toks = words(q)
    ctx = qm | hm
    cues = question(q, h)
    f = {}
    nodes = list(r.walk())
    ct = Counter(z.key for z in nodes)
    f.update({"op_" + t: min(ct[t], 5) for t in OPS})
    tb = [a for a in r.find_all(e.Table) if a.name]
    real = {k.lower() for k in m["tables"]}
    f.update(
        sources=len(tb),
        tables=len({t.name.lower() for t in tb if t.name.lower() in real}),
        refs=ct["column"],
        project=len(top.expressions),
        joins=sum(bool(j.side) for j in r.find_all(e.Join)),
        nest=ct["select"] > 1,
        top_order=bool(top.args.get("order")),
        top_limit=bool(top.args.get("limit")),
        top_group=bool(top.args.get("group")),
        bound=ratio(len(lookup), ct["column"]),
        nullable=int(ct["null"] > 0),
        agg=len(list(r.find_all(e.AggFunc))),
    )
    f["shape_echo"] = bool(ct["order"] and ct["limit"])
    f["left_out"] = ct["select"] - len(list(r.find_all(e.Where)))
    f["distinct_count"] = sum(
        isinstance(a.this, e.Distinct) for a in r.find_all(e.Count)
    )
    f["count_all"] = sum(a.find(e.Star) is not None for a in r.find_all(e.Count))
    f["loose_join"] = sum(
        not j.args.get("on") and not j.args.get("using") for j in r.find_all(e.Join)
    )
    f["order_desc"] = sum(bool(j.args.get("desc")) for j in r.find_all(e.Ordered))
    f["order_asc"] = ct["ordered"] - f["order_desc"]
    f["time_ops"] = sum(
        v
        for k, v in ct.items()
        if k.startswith(("time", "strto", "date", "unix", "year", "month", "day"))
    )
    f["limit1"] = int(
        any(
            isinstance(h.expression, e.Literal) and h.expression.this == "1"
            for h in r.find_all(e.Limit)
        )
    )
    f["top_k_given"] = int(
        any(
            isinstance(h.expression, e.Literal) and h.expression.this in q
            for h in r.find_all(e.Limit)
        )
    )
    f["depth"] = max(a.depth for a in nodes)
    f["complex"] = len(nodes) - ct["identifier"] - ct["alias"]
    f["aggregated_plain"] = int(
        any(e0.find(e.AggFunc) for e0 in top.expressions)
        and any(isinstance(e0.unalias(), e.Column) for e0 in top.expressions)
        and not top.args.get("group")
    )
    for k, ok in {
        "desc": f["order_desc"] or ct["max"],
        "asc": f["order_asc"] or ct["min"],
        "neg": ct["not"] or ct["neq"] or ct["except"],
        "avg": ct["avg"] or ct["div"],
        "ratio": ct["div"] or ct["avg"],
        "when": f["time_ops"],
        "sum": ct["sum"],
        "count": ct["count"] or ct["sum"],
        "distinct": ct["distinct"] or ct["group"],
        "order": ct["order"],
        "contain": ct["like"],
        "multiplicity": ct["group"] or ct["window"],
        "difference": ct["sub"],
        "ineq": sum(ct[k] for k in ("gt", "lt", "gte", "lte", "between")),
    }.items():
        f["align_" + k] = int(bool(ok)) - cues[k]
    qnorm = litval(q)
    hnorm = litval(h)
    literals = list(r.find_all(e.Literal))
    terms = set()
    sv = set()
    nv = set()
    for x in literals:
        v = litval(x.this)
        if v:
            terms.add(v)
            (sv if x.is_string else nv).add(v)
    for k, vals in [("const", terms), ("text", sv), ("num", nv)]:
        f.update(
            {
                k + "_n": len(vals),
                k + "_q": sum(v in qnorm for v in vals),
                k + "_h": sum(v in hnorm for v in vals),
                k + "_extra": sum(v not in qnorm + hnorm for v in vals),
            }
        )
    ds = {litval(z) for z in re.findall(r"\d[\d,.]*", q + h)}
    f["extra_nums"] = len(ds - terms)
    f["unspoken_num"] = sum(x not in "".join(sorted(terms)) for x in ds)
    f["hundred"] = bool("100" in terms or "1000" in terms)
    f["one"] = bool("1" in terms)
    f["multiplier"] = sum(v.startswith("100") for v in terms)
    f["like_prefix"] = sum(x.this.startswith("%") for x in literals)
    f["like_suffix"] = sum(x.this.endswith("%") for x in literals)
    f["leading_eq"] = sum(isinstance(x.parent, (e.EQ, e.Is)) for x in literals)
    f["date_lit"] = sum(
        bool(re.search(r"\d{2,4}[-/]\d{1,2}", x.this)) for x in literals
    )
    f["years"] = sum(bool(re.fullmatch(r"(19|20)\d\d", x.this)) for x in literals)
    f["tokens_covered_by_terms"] = frac(
        qm, set().union(*(lex(z.this) for z in literals))
    )
    f["hint_covered_by_terms"] = frac(hm, set().union(*(lex(z.this) for z in literals)))
    roles = defaultdict(set)
    ordered = []
    for col in r.find_all(e.Column):
        a = lookup.get(id(col), ("", col.name))
        if not a[1] or col.is_star:
            continue
        roles["any"].add(a)
        scope = col.find_ancestor(e.Select, e.Where, e.Having, e.Join, e.Group, e.Order)
        if isinstance(scope, e.Where) or isinstance(scope, e.Having):
            roles["filter"].add(a)
        if isinstance(scope, e.Order):
            roles["sort"].add(a)
        if isinstance(scope, e.Group):
            roles["group"].add(a)
        if isinstance(scope, e.Join):
            roles["link"].add(a)
    for j, x in enumerate(top.expressions):
        if isinstance(x.unalias(), e.Column) and not x.unalias().is_star:
            roles["direct"].add(lookup.get(id(x.unalias()), ("", x.unalias().name)))
        for col in x.find_all(e.Column):
            a = lookup.get(id(col), ("", col.name))
            if col.is_star:
                continue
            roles["out"].add(a)
            if not j:
                roles["first"].add(a)
            pos = [i for i, w in enumerate(toks) if w in lex(a[1]) - lex(a[0])]
            if pos:
                ordered.append(min(pos))
    f["out_order"] = len(ordered) > 1 and sorted(ordered) == ordered
    f["output_mentioned"] = len(ordered)
    f["visible_sort"] = len(roles["sort"] & roles["out"])
    f["visible_group"] = len(roles["group"] & roles["out"])
    f["visible_where"] = len(roles["filter"] & roles["out"])
    f["visible_join"] = len(roles["link"] & roles["out"])
    f["distinct_expressions"] = len(roles["out"])
    f["group_visible"] = len(roles["direct"] - roles["group"])
    f["out_tables"] = len({a for a, b in roles["out"]})
    f["outer_extension"] = int(bool(roles["out"] - roles["first"]))
    tbwords = set().union(*(lex(x.name) for x in tb))
    for which, a in {
        "table": tbwords,
        "out_table": set().union(*(lex(x) for x, c in roles["out"])),
    }.items():
        f[which + "_q"] = len(qm & a)
        f[which + "_hint"] = len(hm & a)
        f[which + "_miss"] = len(a - ctx)
    for kind in ("any", "out", "direct", "filter", "sort", "first"):
        bits = roles[kind]
        attrs = {b: lex(b[1]) for b in bits}
        words_used = set().union(*attrs.values())
        phrase = set().union(*(x - lex(b[0]) for b, x in attrs.items()))
        f[kind + "_n"] = len(bits)
        f[kind + "_q"] = len(words_used & qm)
        f[kind + "_h"] = len(words_used & hm)
        f[kind + "_plain"] = frac(words_used, qm)
        f[kind + "_cover"] = frac(qm, words_used)
        f[kind + "_ev"] = frac(hm, words_used)
        f[kind + "_hint"] = frac(words_used, hm)
        f[kind + "_unsupported"] = len(words_used - ctx)
        f[kind + "_explicit"] = len(phrase & qm)
        f[kind + "_implied"] = len(phrase - ctx)
        f[kind + "_missing"] = sum(not (x & ctx) for x in attrs.values())
        f[kind + "_mentioned"] = sum(bool(x and x <= qm) for x in attrs.values())
        f[kind + "_bound"] = sum(bool(x and x <= hm) for x in attrs.values())
        f[kind + "_spoken"] = sum(
            bool(x and (litval(b[1]) in qnorm or litval(b[1]) in hnorm))
            for b, x in attrs.items()
        )
        f[kind + "_pk"] = sum(
            1
            for a, b in bits
            if a in m["tables"]
            and any(pk and col == b for col, _, pk in m["tables"][a]["cols"])
        )
        for k, pattern in GRPS.items():
            f[kind + "_" + k] = int(bool(words_used & pattern))
        if kind in ("out", "filter", "sort", "first"):
            pos = [j for j, z in enumerate(toks) if z in phrase]
            f[kind + "_loc"] = min(pos) / max(1, len(toks)) if pos else -1.0
            f[kind + "_lead"] = int(
                any(set(toks[max(0, j - 3) : j]) & ASK for j in pos)
            )
            f[kind + "_condition"] = int(
                any(set(toks[max(0, j - 2) : j]) & FILTER for j in pos)
            )
    f["q_overlap_all"] = frac(
        qm,
        tbwords
        | set().union(*(lex(b) for a, b in roles["any"]))
        | set().union(*(lex(z.this) for z in literals)),
    )
    f["h_overlap_all"] = frac(
        hm,
        tbwords
        | set().union(*(lex(b) for a, b in roles["any"]))
        | set().union(*(lex(z.this) for z in literals)),
    )
    f["length_expected"] = min(len(top.expressions), 5) - min(
        1 + cues["multi"] + cues["commas"], 5
    )
    return f
