"""Additional verified methods. Existing strict tools and custom allow-lists stay intact."""
from dataclasses import replace
from decimal import Decimal, InvalidOperation
import re
from typing import Literal

from ..algorithms.coverage import compare_text_sources, tokens
from ..algorithms.groups import extremes, verify_extremes
from ..contracts import Contract, Name
from ..store import canonical
from .methods import Method, Parse, Vote, _checked, _labels, _numeric, default_methods
from .research_tools import _label, _votes
from .runtime import Audit, Tool


def _quantity(data, preset):
    column, target = data["params"]["column"], data["params"]["target"]
    result = []
    for record in data["tables"][0]["records"]:
        row = record["data"]
        text = (row[column] or "").strip()
        if len(text) > 48 or not re.fullmatch(
                r"[+-]?(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.0+)?", text):
            return None
        n = int(text.split(".")[0].replace(",", ""))
        if not -(2**63) <= n < 2**63:
            return None
        result.append({**row, target: n})
    return result or None


def _check_quantity(data, preset, result):
    column, target = data["params"]["column"], data["params"]["target"]
    records = data["tables"][0]["records"]
    expected, invalid = [], 0
    for record in records:
        row = record["data"]
        text = (row[column] or "").strip()
        try:
            if len(text) > 48 or not text.isascii() or not text:
                raise ValueError
            sign = text[0] if text[0] in "+-" else ""
            part, point, suffix = text.partition(".")
            if point and (not suffix or set(suffix) != {"0"}):
                raise ValueError
            number = Decimal(text.replace(",", ""))
            if not number.is_finite() or not -(2**63) <= number < 2**63:
                raise ValueError
            n = int(number)
            if part not in (sign + str(abs(n)), sign + format(abs(n), ",")):
                raise ValueError
            expected.append({**row, target: n})
        except (ValueError, InvalidOperation):
            invalid += 1
    usable = bool(records) and not invalid
    return Audit(verified=canonical(result) == canonical(expected if usable else None), usable=usable,
                 counts={"rows": len(records), "invalid": invalid})


quantity = Tool("parse_quantity", "1", "Integral quantities without rounding", ("tables", "params"),
                "converted", "transform", {"exact": "No identifier, rounding, or unit changes"},
                _quantity, _check_quantity)


def _voted(data, preset):
    params = data["params"]
    result = []
    for record in data["tables"][0]["records"]:
        row = record["data"]
        values = _votes(row, params)
        a, b, c = map(_label, values)
        choice = values[0] if a and a in (b, c) else values[1] if b and b == c else None
        result.append({**row, params["target"]: choice})
    return result or None


def _check_voted(data, preset, result):
    params = data["params"]
    expected, conflicts = [], 0
    for record in data["tables"][0]["records"]:
        row = record["data"]
        values = _votes(row, params)
        keys = list(map(_label, values))
        choice = next((v for v, k in zip(values, keys) if k and keys.count(k) >= 2), None)
        conflicts += int(choice is None)
        expected.append({**row, params["target"]: choice})
    return Audit(verified=canonical(result) == canonical(expected or None), usable=bool(expected),
                 counts={"rows": len(expected), "no_majority": conflicts, "accepted": len(expected)-conflicts})


exceptions = Tool("vote_with_exceptions", "1", "Preserve conflicts as explicit nulls", ("tables", "params"),
                  "labeled", "transform", {"nullable": "Caller requested an exception list or nulls"},
                  _voted, _check_voted)


class Samples(Contract):
    target_text: Name
    source: Name
    sample: Name


def _sample_rows(data):
    target, samples = data["tables"]
    params = data["params"]
    return ([r["data"][params["target_text"]] for r in target["records"]],
            [(r["data"][params["source"]], r["data"][params["sample"]]) for r in samples["records"]])


def _compare(data, preset):
    try:
        return compare_text_sources(*_sample_rows(data))
    except ValueError:
        return None


def _check_comparison(data, preset, result):
    targets, examples = _sample_rows(data)
    counts = dict(targets=len(targets), samples=len(examples))
    if result is None:
        return Audit(verified=True, usable=False, counts=counts)
    # Independent aggregation, including the denominator and unrepresented targets.
    queries = list(map(tokens, targets))
    best, sizes = {}, {}
    for source, text in examples:
        features = tokens(text)
        sizes[source] = sizes.get(source, 0) + 1
        row = best.setdefault(source, [0.] * len(queries))
        for i, q in enumerate(queries):
            shared = len(features & q)
            row[i] = max(row[i], shared / (len(q) + len(features) - shared))
    ok = (len(result) == len(best) and {r["source"] for r in result} == set(best)
          and sorted(result, key=lambda x: (-x["coverage"], x["source"])) == result)
    for item in result:
        name = item["source"]
        values = best.get(name, [])
        ok = ok and item["samples"] == sizes[name] and item["targets"] == len(targets)
        ok = ok and item["hits"] == sum(bool(x) for x in values)
        ok = ok and abs(item["coverage"] - sum(values) / len(targets)) < 1e-10
    return Audit(verified=ok, counts={**counts, "sources": len(best)})


training = Tool("rank_training_sources", "1", "Rank candidates by target text coverage", ("tables", "params"),
                "ranking", "read_frozen", {"text": "Best lexical overlap per target, then mean"},
                _compare, _check_comparison)


class GroupMeasure(Contract):
    group: Name
    amount: Name
    direction: Literal["highest", "lowest"]


def _items(data):
    p = data["params"]
    return [(r["data"][p["group"]], r["data"][p["amount"]]) for r in data["tables"][0]["records"]]


def _extreme(data, preset):
    return extremes(_items(data), data["params"]["direction"])


def _check_extreme(data, preset, result):
    records = _items(data)
    ok = verify_extremes(records, data["params"]["direction"], result)
    return Audit(verified=ok, usable=ok and bool(result),
                 counts={"rows": len(records), "tied_groups": len(result or [])})


def _build_extreme(tables, p):
    fields = tables[0].fields
    if p.group == p.amount or p.amount not in fields or fields[p.amount].namespace:
        raise ValueError("Do not sum identifiers.")
    return group_extreme


group_extreme = Tool("extreme_groups", "1", "Rank sums with ties", ("tables", "params"),
                     "extreme", "read_frozen", {"ties": "Keep every highest or lowest sum"},
                     _extreme, _check_extreme)


def _allows_null(requirement):
    clause = r"(?:冲突|分歧|不一致|无多数|无共识|未决|没.{0,2}多数|无法确定|conflict|disagree|no majority)"
    action = r"(?:留空|置空|保留.{0,3}空|空值|标空|\bnulls?\b|\bblanks?\b)"
    negative = r"(?:不|勿|禁止|拒绝|避免|不可|无权|严禁|\b(?:never|not|don't|without|forbid|avoid|disallow|cannot)\b)"
    forbidden = negative + r"[^。；;\n]{0,80}" + action + "|" + action + (
        r"\s*(?:是)?(?:不(?:可|行|允许|接受)|禁止|forbidden|is not|not allowed|disallowed)")
    if re.search(forbidden, requirement.replace("不一致", "冲突"), re.I):
        return False
    return bool(re.search(clause+r"[^。；;\n]{0,20}"+action+"|"+action+r"[^。；;\n]{0,20}"+clause,
                          requirement, re.I))


def asks_extreme(requirement):
    # A lexical tie-break is not a request for a new min/max aggregation.
    requirement = re.sub(r"(?:字典序|字母序|字符序).{0,5}最[大小]|lexicographically\s+(?:smallest|largest)",
                         " ", requirement, flags=re.I)
    return bool(re.search(r"最[高低大小多少]|\b(?:highest|lowest|most|least|biggest|smallest)\b",
                          requirement, re.I))


def routed_methods(route, requirement):
    methods = default_methods()
    text = ("text",)
    # A coverage-only lookup has one product: a single cross-source ranking.
    # Field modes and sample values are unrelated disclosures on this read path.
    # Do not narrow requests for a subsequent operation or explicit extra metrics.
    if (route["suggestions"] == ["seek"]
            and re.search(r"重合|覆盖|交集|overlap|coverage|jaccard", requirement, re.I)
            and not re.search(r"分别|逐个|各自|两两|双向|逐一|反向|多个参考|each|both|pairwise|reverse|"
                              r"然后|接着|最后|并且|另外|中位|众数|画像|日期|提取|比率|去重|"
                              r"分布|缺失|示例|频率|清单|明细|profile|median|mode|then|extract", requirement, re.I)):
        rank = next(m for m in methods if m.name == "rank_links")
        return [replace(rank, description=(
            "One directed report. Start with the user's REFERENCE table, never a candidate. "
            "The column belongs to that first table. Supply ALL requested candidates as the rest "
            "of the inputs, once. Do not also calculate the reverse direction. "
            "Returns shared and union distinct counts, input index and column name, sorted by declared "
            "ID role then Jaccard. Columns with zero shared values are omitted. At most 10 positive pairs. "
            "This single report is the complete coverage ranking. No join or sample values."))]
    if "clean" in route["suggestions"]:
        methods.append(Method("parse_quantity", "Parse a whole quantity like 1,000.00 without rounding. No IDs.",
                              "AutoDCWorkflow", Parse, (1, 1), lambda t, p: quantity, "table", _numeric,
                              bindings=({"column": text},)))
    # The strict all-row contract stays the default. A request for unresolved rows is
    # necessary before a nullable consensus column can be produced.
    if "fuse" in route["suggestions"] and _allows_null(requirement):
        methods.append(Method("vote_with_exceptions", "Three text labels. Explicitly keep no-majority rows as null.",
                              "MaDI-Bench", Vote, (1, 1), lambda t, p: exceptions, "table", _labels,
                              bindings=({"first": text, "second": text, "third": text},)))
    if "query" in route["suggestions"] and asks_extreme(requirement):
        methods.append(Method("extreme_groups", "Highest or lowest SUM of an integer amount by group, "
                              "including all ties with their row counts. No null groups, missing amounts or IDs.",
                              "BIRD", GroupMeasure, (1, 1),
                              _checked(_build_extreme, {"group": ("integer", "text"), "amount": ("integer",)}),
                              report_fields=("group", "rows", "total")))
    if "curate" in route["suggestions"] and re.search(
            r"训练|微调|覆盖|语料|样本|排序|排名|rank|train|corpus|coverage|overlap|sample|fine.tun", requirement, re.I):
        methods.append(Method("rank_training_sources",
                              "Rank groups of training samples by mean best text overlap with target examples. "
                              "Returns coverage, not a measured model gain.", "DataPrep-Bench", Samples, (2, 2),
                              _checked(training, {"target_text": text}, {"source": text, "sample": text}),
                              input_roles=("targets", "candidate_samples"),
                              report_fields=("source", "coverage", "samples", "targets", "hits")))
    return methods
