"""Schema-bound candidate transformations. Uses only the request, the incumbent and typed observations."""

import datetime
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import median

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope


@dataclass(frozen=True)
class Option:
    kind: str
    sql: str
    support: str


def normal(s):
    return re.sub("[^a-z0-9]", "", s.casefold())


def bindings(tree, meta):
    rels = {
        name.casefold(): (name, {c.casefold(): c for c, _, _ in v["cols"]})
        for name, v in meta["tables"].items()
    }
    lookup = {}
    for scope in traverse_scope(tree):
        sources = {
            a.casefold(): rels.get(t.name.casefold())
            if isinstance(t, exp.Table)
            else None
            for a, (_, t) in scope.selected_sources.items()
        }
        for col in scope.columns:
            if col.find_ancestor(exp.Select) is not scope.expression:
                continue
            if col.table:
                use = [sources.get(col.table.casefold())]
            elif None not in sources.values():
                use = list(sources.values())
            else:
                continue
            options = [
                (tab[0], tab[1][col.name.casefold()])
                for tab in use
                if tab and col.name.casefold() in tab[1]
            ]
            if len(options) == 1:
                lookup[id(col)] = options[0]
    return lookup


def unpipe(col):
    if isinstance(col, exp.DPipe):
        return unpipe(col.this) + unpipe(col.expression)
    return [col]


def person_parts(expr, direct):
    z = unpipe(expr.unalias())
    if (
        len(z) != 3
        or not isinstance(z[1], exp.Literal)
        or not z[1].is_string
        or z[1].this != " "
    ):
        return None
    a, _, b = z
    if not (
        isinstance(a, exp.Column) and isinstance(b, exp.Column) and a.table == b.table
    ):
        return None
    if (
        id(a) not in direct
        or id(b) not in direct
        or direct[id(a)][0] != direct[id(b)][0]
    ):
        return None
    first = re.fullmatch(
        r"(.*)(firstname|forename|givenname|fname)(\d*)", normal(a.name)
    )
    second = re.fullmatch(
        r"(.*)(lastname|surname|familyname|lname)(\d*)", normal(b.name)
    )
    if first and second and (first[1], first[3]) == (second[1], second[3]):
        return [a.copy(), b.copy()]
    return None


def names(tree, request, meta):
    text = request["question"] + " " + (request.get("evidence") or "")
    if re.search(
        r"(?i)\b(full name in one|concatenat\w*|one column|same column|single field|single column|as a string|separated by|combine the|combined name|joined with|one string|formatted as|one field|one value|first\s*\+\s*last)\b|\|\|",
        text,
    ):
        return None
    if (
        not isinstance(tree, exp.Select)
        or tree.args.get("group")
        or tree.args.get("having")
        or tree.args.get("qualify")
    ):
        return None
    clone = tree.copy()
    direct = bindings(clone, meta)
    old_exprs = list(clone.expressions)
    new_exprs = []
    for c in old_exprs:
        parts = person_parts(c, direct)
        if parts:
            for term in (clone.args.get("order"), clone.args.get("group")):
                if term and (
                    any(
                        isinstance(z, exp.Literal) and not z.is_string
                        for z in term.walk()
                    )
                    or any(
                        v.name.casefold() == c.alias.casefold() and not v.table
                        for v in term.find_all(exp.Column)
                    )
                ):
                    return None
            new_exprs += parts
        else:
            new_exprs.append(c.copy())
    if len(new_exprs) == len(old_exprs):
        return None
    clone.set("expressions", new_exprs)
    return Option(
        "name_fields",
        clone.sql(dialect="sqlite"),
        "paired given and family attributes on a single physical relation",
    )


def unusable(o):
    return o.get("status") == "ok" and (
        not o["count"] or o["count"] * o["width"] == o["nulls"]
    )


def isdate(s):
    m = re.fullmatch(
        r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T ](\d{1,2}):(\d\d)(?::(\d\d)(?:\.(\d+))?)?)?",
        s,
    )
    if not m:
        return None
    try:
        d = datetime.datetime(*[int(x or 0) for x in m.groups()[:6]])
    except ValueError:
        return None
    note = (
        " " + d.strftime("%H:%M:%S") + ("." + m[7] if m[7] and int(m[7]) else "")
        if m[4]
        else ""
    )
    return d.strftime("%Y-%m-%d") + note


def ranked_entity(tree, obs, request):
    if not isinstance(tree, exp.Select) or not unusable(obs) or not obs.get("count"):
        return None
    if (
        not tree.args.get("order")
        or not tree.args.get("limit")
        or len(tree.expressions) != 1
        or tree.args.get("group")
    ):
        return None
    col = tree.expressions[0].unalias()
    if (
        not isinstance(col, exp.Column)
        or not re.search(r"(?i)(?:id|name|code|label|title)$", col.name)
        or re.search(
            r"(?i)\b(?:unknown|missing|null|nameless|blank)\b", request["question"]
        )
    ):
        return None
    if not re.search(r"(?i)\b(?:who|which|where|name)\b", request["question"]):
        return None
    y = tree.where(exp.not_(exp.Is(this=col.copy(), expression=exp.Null())))
    return Option(
        "known_ranked_entity",
        y.sql(dialect="sqlite"),
        "the ranked result lacks every requested entity identifier",
    )


def literal_binding(tree, obs, request, meta, links):
    if not links or not unusable(obs) or obs.get("count"):
        return None
    clone = tree.copy()
    direct = bindings(clone, meta)
    changes = []
    for cmp in clone.find_all(exp.EQ):
        col, lit = cmp.this, cmp.expression
        if (
            not isinstance(col, exp.Column)
            or not isinstance(lit, exp.Literal)
            or not lit.is_string
            or len(lit.this) < 3
            or not lit.this.isalpha()
        ):
            continue
        bind = direct.get(id(col))
        if not bind:
            continue
        t, c = bind
        alt = [
            u
            for val, f in links
            if val.casefold() == lit.this.casefold()
            for u in f
            if u.startswith(t + ".")
        ]
        if len(alt) != 1 or alt[0].casefold() == (t + "." + c).casefold():
            continue
        replacement = alt[0].split(".", 1)[-1].strip('"')
        if replacement not in {k for k, typ, pk in meta["tables"][t]["cols"] if not pk}:
            continue
        if re.search(
            r"(?i)\b" + re.escape(c) + r"\b",
            request["question"] + " " + (request.get("evidence") or ""),
        ):
            continue
        changes.append((col, replacement))
    if len(changes) != 1:
        return None
    col, new = changes[0]
    col.set("this", exp.to_identifier(new, quoted=True))
    return Option(
        "observed_binding",
        clone.sql(dialect="sqlite"),
        "user phrase was found in a different column on the same table; prior result was empty",
    )


UNIT = re.compile(
    r"(?i)^(?:(?:unit|peritem|item|sale|line|paid|selling|gross|total)?(?:price|charge|cost|revenue)|monetaryamount)$"
)
QTY = re.compile(
    r"(?i)^(?:quantity|amount|qty|units|quantitysold|saleqty|itemcount|numitems|volume)$"
)
SKU = re.compile(
    r"(?i)^(?:sku|product|article|item|service|stock|goods|part)(?:id|ref|key|number|code|no|skuid)?$"
)


def dispersion(values):
    v = median(values)
    return median(abs(x - v) for x in values) / v if v > 0 else float("inf")


def infer_role(rows):
    """A line total is proportional to quantity within SKU. Require replicated informative strata."""
    groups = defaultdict(list)
    for key, q, p in rows:
        if (
            not isinstance(key, (str, int, float))
            or type(q) not in (int, float)
            or type(p) not in (int, float)
        ):
            continue
        if (
            q <= 0
            or p <= 0
            or not math.isfinite(q)
            or not math.isfinite(p)
            or not math.isfinite(p / q)
        ):
            continue
        groups[key].append((q, p, p / q))
    votes = Counter()
    support = Counter()
    evidence = []
    for pairs in groups.values():
        if len(pairs) < 12:
            continue
        q, p, u = zip(*pairs)
        if len(set(q)) < 4 or dispersion(q) < 0.06:
            continue
        mp, mu = dispersion(p), dispersion(u)
        if mu < 0.08 and mu * 2.7 < mp:
            vote = "line_total"
        elif mp < 0.08 and mp * 2.7 < mu:
            vote = "unit_price"
        else:
            vote = "inconclusive"
        votes[vote] += 1
        support[vote] += len(q)
        evidence.append(
            dict(
                n=len(pairs),
                price_mad=round(mp, 5),
                normalized_mad=round(mu, 5),
                vote=vote,
            )
        )
    role = "unknown"
    for label, inverse in [("line_total", "unit_price"), ("unit_price", "line_total")]:
        if (
            votes[label] >= 2
            and not votes[inverse]
            and support[label] >= 60
            and support[label] >= 0.8 * sum(support.values())
        ):
            role = label
    return dict(role=role, strata=evidence)


def sales(t, meta, facts):
    if not facts:
        return None
    text = t["question"] + " " + (t.get("evidence") or "")
    if re.search(
        r"(?i)(?:[*×]|multipli|multiply|times (?:the )?(?:amount|price)|per[- ]unit (?:cost|price)|unit price times|unit cost)",
        text,
    ):
        return None
    if not re.search(
        r"(?i)\b(spend\w*|spent|paid|pay\w*|revenue|cost|money|price|sales|expense\w*|charge\w*)\b",
        text,
    ):
        return None
    stmt = parse_one(t["base"], read="sqlite")
    direct = bindings(stmt, meta)
    changed = 0
    support = None
    for mul in list(stmt.find_all(exp.Mul)):
        left, right = mul.this, mul.expression
        if (
            not isinstance(left, exp.Column)
            or not isinstance(right, exp.Column)
            or left.table.casefold() != right.table.casefold()
        ):
            continue
        a, b = direct.get(id(left)), direct.get(id(right))
        if not a or not b or a[0] != b[0] or a[0] not in facts:
            continue
        vote = facts[a[0]]
        if vote["role"] != "line_total" or {a[1], b[1]} != {
            vote["price"],
            vote["amount"],
        }:
            continue
        if "unit" in normal(vote["price"]) or "peritem" in normal(vote["price"]):
            continue
        certain_unit = rf"(?i)\b{re.escape(vote['price'])}\b\s*(?:means|is|refers to|represents|=)\s*(?:the )?(?:unit|per[ -]item)"
        if re.search(certain_unit, text):
            continue
        price = (left if a[1] == vote["price"] else right).copy()
        node = mul.parent if isinstance(mul.parent, exp.Paren) else mul
        # A numeric equality rounded solely to compare a currency product should not round a new measure in other contexts.
        if isinstance(node.parent, exp.Round) and isinstance(
            node.parent.parent, exp.EQ
        ):
            node = node.parent
        node.replace(price)
        support = f"{len(vote['strata'])} varying-quantity item groups; price/quantity stabilizes, avoid multiplying totals twice"
        changed += 1
    if changed:
        return Option("price_grain", stmt.sql(dialect="sqlite"), support)


def timestamps(t, meta, scale):
    if not scale:
        return None
    stmt = parse_one(t["base"], read="sqlite")
    direct = bindings(stmt, meta)
    count = 0
    for cmp in stmt.find_all(exp.EQ, exp.GTE, exp.LTE, exp.GT, exp.LT):
        col, lit = cmp.this, cmp.expression
        if (
            not isinstance(col, exp.Column)
            or not isinstance(lit, exp.Literal)
            or not lit.is_string
        ):
            continue
        k = scale.get(direct.get(id(col)))
        if not k:
            continue
        val = isdate(lit.this)
        if not val or len(val) < 19:
            continue
        part = val[20:]
        if len(part) > k and part[k:].strip("0"):
            continue
        val = val[:19] + "." + part[:k].ljust(k, "0")
        if val != lit.this:
            lit.replace(exp.Literal.string(val))
            count += 1
    if count:
        return Option(
            "timestamp_scale",
            stmt.sql(dialect="sqlite"),
            "same timestamp, observed storage separators and sub-second scale",
        )


def encoded_dates(tree, meta, hints):
    clone = tree.copy()
    direct = bindings(clone, meta)
    tags = defaultdict(set)
    for (r, c), codes in (
        (k, hints.get(k[0], {}).get(k[1], ())) for k in direct.values()
    ):
        tags[(r, c)] = set(codes)
    edits = set()
    for node in list(clone.find_all(exp.TimeToStr)):
        co = node.this
        if isinstance(co, exp.TsOrDsToTimestamp):
            co = co.this
        fmt = node.args.get("format")
        if not isinstance(co, exp.Column) or "YYYYMM" not in tags[direct.get(id(co))]:
            continue
        if not isinstance(fmt, exp.Literal) or fmt.this not in ("%Y", "%m", "%Y%m"):
            continue
        i, n = {"%Y": (1, 4), "%m": (5, 2), "%Y%m": (1, 6)}[fmt.this]
        node.replace(
            exp.Substring(
                this=co.copy(),
                start=exp.Literal.number(i),
                length=exp.Literal.number(n),
            )
        )
        edits.add("encoded_year_month")
    if edits:
        return Option(
            "stored_time", clone.sql(dialect="sqlite"), ",".join(sorted(edits))
        )
