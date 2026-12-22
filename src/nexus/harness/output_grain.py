"""Verify a requested one-dimensional aggregate before accepting a projection.

Only a label present in the authorized schema can establish a grouping here.
A duplicate visible key disproves the proposed grain. A unique visible key
alone cannot establish the population, numerator or join correctness.
"""
import re

from sqlglot import exp, parse_one

ADVICE = (
    "Multiple output rows refer to the same requested group. Produce ONE row per "
    "requested group. Resolve the grouping attribute before the final reduction. "
    "Keep compound identity during intermediate deduplication. Do not use DISTINCT "
    "on the final values or sum precomputed averages or distinct counts. "
    "Recompute from the eligible inputs and keep all other constraints."
)

_DETAIL = re.compile(
    r"明细行|明细清单|列出明细|逐条|每笔|分月份|分月|分日|按月|按天|每日|每月|各月|每年|分别列出每|"
    r"排名|排行|前\s*(?:\d+|[一二三四五六七八九十])|并列|小计|分层|分位|累计|"
    r"\b(?:detail|rank|top|bottom|ties|monthly|daily|yearly|subtotal|rollup|running|per\s+(?:day|year|month))\b", re.I)
_MEASURE = re.compile(
    r"统计|笔数|人数|有多少|多少笔|多少种|合计|一共|总额|金额|汇总|总数|均值|平均|"
    r"\b(?:count|sum|average|mean|total|how many|how much)\b", re.I)


# “每笔只算一次” constrains deduplication; “每笔列一行” requests detail.
# Remove only the qualifier when the intent is explicit, and leave every
# other display, time and multi-dimension restriction intact.
_DEDUP = re.compile(
    r"每笔(?=[^。，；、\n]{0,25}(?:只|仅)(?:能)?(?:算|计|保留|统计)(?:一|1)(?:次|笔|条|份))"
    r"(?![^。，；、\n]{0,25}(?:逐条|明细|一行|列出))")


def _requested(label, request):
    if not label or len(label) > 72 or not re.fullmatch(r"[\w -]+", label):
        return False
    term = re.escape(label)
    return bool(re.search(
        rf"(?:按(?:照)?|根据|每个|各个?|分)\s*{term}\s*(?:统计|分组|汇总|给出|合计|求|计算|算|有|出现过多少|查|的(?!每|各)|[，,](?!\s*[按每各])|。|$)|"
        rf"\b(?:group(?:ed)? by|for each|per|by)\s+{term}(?!\w)(?!\s*(?:and\b|&|,(?!\s*(?:return|show|list|order|give)\b)))",
        request, re.I))


def inspect(request, labels, sql, names, rows):
    if len(names) != 2 or not rows or _DETAIL.search(_DEDUP.sub("",request)) or not _MEASURE.search(request):
        return None
    # Do not derive an obligation from a model-created alias. Use only a
    # host-supplied label and a corresponding projected name or field.
    keys = {}
    for source in labels.values():
        for field, label in source["columns"].items():
            if _requested(label, request):
                keys.setdefault(label.casefold(), set()).update((field.casefold(), label.casefold()))
    if len(keys) != 1:
        return None
    key, fields = next(iter(keys.items()))
    tree = parse_one(sql, read="duckdb")
    if not isinstance(tree, exp.Select) or len(tree.selects) != 2:
        return None
    if not tree.find(exp.AggFunc) or any(w.find_ancestor(exp.Select) is tree for w in tree.find_all(exp.Window)):
        return None
    matched = [i for i, col in enumerate(tree.selects) if isinstance(col.unalias(), exp.Column)
               and (names[i].casefold() in fields or col.unalias().name.casefold() in fields)]
    if len(matched) != 1:
        return None
    index = matched[0]
    if any(isinstance(row[index], (list, dict)) for row in rows):
        return None
    groups = len({row[index] for row in rows})
    return dict(check="output_group", dimension=key, rows=len(rows), groups=groups, repeated=len(rows)-groups)
