"""Read-only research adapters over authorized flat snapshots. See docs/agent-harness/tracks.md."""
from collections import Counter, defaultdict
import math
import re
from statistics import median
from typing import Literal
import unicodedata

from ..contracts import Contract, Name
from ..store import canonical
from .runtime import Audit, Tool


def rows(data, index=0):
    return [r["data"] for r in data["tables"][index]["records"]]


def present(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def adapter(name, description, preset, execute, verify, *, effect="read_frozen"):
    return Tool(name, "1", description, ("tables", "params"), "evidence", effect,
                {preset: description}, execute, verify)


def evidence(actual, expected, counts, *, usable=True):
    return Audit(verified=canonical(actual) == canonical(expected), usable=usable, counts=counts)


class EntityFields(Contract):
    left_id: Name
    left_label: Name
    left_type: Name
    right_id: Name
    right_label: Name
    right_type: Name


def _labels(data, index, prefix):
    p = data["params"]
    identities = defaultdict(set)
    for r in rows(data, index):
        key, label, kind = (r[p[prefix + suffix]] for suffix in ("id", "label", "type"))
        if all(map(present, (key, label, kind))):
            normalized = " ".join(unicodedata.normalize("NFKC", label).casefold().split())
            if normalized:
                identities[key].add((normalized, kind))
    return identities


def _entities(data, preset):
    # KGI: intersect typed label keys, require one candidate in each direction.
    left, right = _labels(data, 0, "left_"), _labels(data, 1, "right_")
    by_key = defaultdict(set)
    for entity, keys in right.items():
        for key in keys:
            by_key[key].add(entity)
    # Check reverse uniqueness without materializing the full cross product.
    reverse = defaultdict(set)
    for entity, keys in left.items():
        for key in keys:
            reverse[key].add(entity)
    pairs = []
    for entity, keys in sorted(left.items()):
        hits = [by_key[k] for k in keys if k in by_key]
        if not hits or any(len(ids) > 1 for ids in hits):
            continue
        matches = set.union(*hits)
        if len(matches) == 1:
            target, = matches
            if all(reverse[k] <= {entity} for k in right[target]):
                pairs.append({"left": entity, "right": target})
    return pairs


def _entity_check(data, preset, output):
    left, right = _labels(data, 0, "left_"), _labels(data, 1, "right_")
    index = defaultdict(lambda: (set(), set()))
    for side, labels in enumerate((left, right)):
        for entity, keys in labels.items():
            for key in keys:
                index[key][side].add(entity)
    proposed, ambiguous_left, ambiguous_right = set(), set(), set()
    for ls, rs in index.values():
        if ls and rs:
            if len(ls) == len(rs) == 1:
                proposed.add((next(iter(ls)), next(iter(rs))))
            else:
                ambiguous_left.update(ls)
                ambiguous_right.update(rs)
    lc, rc = Counter(a for a, _ in proposed), Counter(b for _, b in proposed)
    expected = [{"left": a, "right": b} for a, b in sorted(proposed)
                if lc[a] == rc[b] == 1 and a not in ambiguous_left and b not in ambiguous_right]
    return evidence(output, expected, {"matched": len(expected), "left_entities": len(left),
                                      "right_entities": len(right)})


def entity_tool(tables, p):
    for table, prefix in zip(tables, ("left_", "right_"), strict=True):
        names = [getattr(p, prefix + k) for k in ("id", "label", "type")]
        if len(set(names)) != 3 or table.fields[names[1]].type != "text":
            raise ValueError("Expected distinct ID, label and type.")
    return adapter("link_entities", "Mutual unique typed-label matches", "typed", _entities, _entity_check)


def _numbers(values):
    for v in values:
        try:
            x = float(v)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(x):
            yield x


def _stats(data, preset):
    values = [r[data["params"]["column"]] for r in rows(data)]
    numeric = list(_numbers(values))
    freq = Counter(v for v in values if v not in (None, ""))
    mid = median(numeric) if numeric else None
    if mid is not None and not math.isfinite(mid):
        return None
    return {"median": mid, "mode": min(freq, key=lambda v: (-freq[v], str(v)), default=None),
            "numeric": len(numeric), "rows": len(values)}


def _stats_check(data, preset, output):
    values = [r[data["params"]["column"]] for r in rows(data)]
    numbers = sorted(_numbers(values))
    n = len(numbers)
    mid = None if not n else numbers[n // 2] if n % 2 else (numbers[n // 2 - 1] + numbers[n // 2]) / 2
    counts = Counter(v for v in values if v not in (None, ""))
    high = max(counts.values(), default=0)
    mode = min((k for k in counts if counts[k] == high), key=str, default=None)
    expected = {"median": mid, "mode": mode, "numeric": n, "rows": len(values)}
    if mid is not None and not math.isfinite(mid):
        return evidence(output, None, {"overflow": 1}, usable=False)
    return evidence(output, expected, {"numeric": n, "rows": len(values), "distinct": len(counts)})


statistics_tool = adapter("column_stats", "Finite numeric median and deterministic mode",
                          "median_mode", _stats, _stats_check)


class QA(Contract):
    question: Name
    answer: Name


RELATIONS = [re.compile(p) for p in [
    r"\b(?:because|since|due to|caused by|reason)\b|因为|由于|原因",
    r"\b(?:therefore|thus|hence|implies|consequently|as a result)\b|因此|所以|从而|导致",
    r"\b(?:if|unless|provided that|assuming|given that)\b|如果|假设|除非|条件",
    r"\b(?:however|whereas|unlike|in contrast|compared|instead|rather than)\b|然而|相比|不同|相反",
    r"\b(?:incorrect|unlikely|does not|cannot|rule out|inconsistent|exclude)\b|不正确|不符合|排除|不能",
    r"\b(?:according to|based on|under the|by definition|applying|evidence|indicates)\b|根据|依据|表明|按照|证据",
    r"\b(?:verify|confirm|check|test whether|substitute|calculate|solve)\b|[=≈≤≥]|验证|检查|计算|代入",
]]
GENERIC = re.compile(r"\b(?:correct (?:answer|option)|(?:the|final) answer|in conclusion)\b|答案|综上|结论")
FENCE = re.compile(r"\x60{3}.*?(?:\x60{3}|$)", re.S)


def _clip(value):
    text = unicodedata.normalize("NFKC", FENCE.sub("", value or "")).strip().lower()
    return text if len(text) <= 2048 else text[:1024] + "\n" + text[-1024:]


def _signals(row, p):
    q, a = _clip(row[p["question"]]), _clip(row[p["answer"]])
    if not q or not a:
        return 0, 0, 0
    edges = a if len(a) <= 512 else a[:256] + "\n" + a[-256:]
    common = bool(re.fullmatch(r"[\(\[]?[a-j][\)\].]?", a) or GENERIC.search(edges))
    return 1, sum(bool(pattern.search(a)) for pattern in RELATIONS), int(common)


def _qa(data, preset):
    signals = [_signals(row, data["params"]) for row in rows(data)]
    return {"rows": len(signals), "complete": sum(v[0] for v in signals),
            "with_relations": sum(v[1] > 0 for v in signals), "conclusions": sum(v[2] for v in signals)}


def _qa_check(data, preset, output):
    counts = dict.fromkeys(("rows", "complete", "with_relations", "conclusions"), 0)
    for row in rows(data):
        complete, links, conclusion = _signals(row, data["params"])
        counts["rows"] += 1
        counts["complete"] += complete
        counts["with_relations"] += int(bool(links))
        counts["conclusions"] += conclusion
    return evidence(output, counts, counts)


def qa_tool(tables, p):
    if p.question == p.answer or any(tables[0].fields[k].type != "text" for k in (p.question, p.answer)):
        raise ValueError("Expected separate text fields.")
    return adapter("qa_signals", "QA completeness and discourse markers, not answer correctness",
                   "bilingual", _qa, _qa_check)


class Probe(Contract):
    column: Name
    keep: Literal["present", "missing"]


def _probe(data, preset):
    p = data["params"]
    return [r for r in rows(data) if present(r[p["column"]]) == (p["keep"] == "present")]


def _probe_check(data, preset, output):
    p = data["params"]
    source = rows(data)
    missing = [i for i, r in enumerate(source) if not present(r[p["column"]])]
    excluded = set(missing)
    expected = ([source[i] for i in missing] if p["keep"] == "missing"
                else [r for i, r in enumerate(source) if i not in excluded])
    return evidence(output, expected, {"rows": len(source), "selected": len(expected), "missing": len(missing)})


def probe_tool(tables, p):
    if p.keep not in {"present", "missing"}:
        raise ValueError("Unsupported filter.")
    return adapter("probe_relation", "Keep a stable missing/present subset as a session relation",
                   "filter", _probe, _probe_check)


class Hint(Contract):
    hint: Name
    second: Name | None = None


def _excerpt(data, preset):
    hints = {v.casefold() for v in data["params"].values() if v}
    return [{"input": i, "columns": [name for name, field in sorted(t["fields"].items())
                                    if field["namespace"] or name.casefold() in hints]}
            for i, t in enumerate(data["tables"])
            if any(k.casefold() in hints for k in t["fields"])]


def _excerpt_check(data, preset, output):
    expected = []
    for i, t in enumerate(data["tables"]):
        fields = t["fields"]
        hits = {k for k in fields if any(v and v.lower() == k.lower() for v in data["params"].values())}
        if hits:
            expected.append({"input": i, "columns": sorted(hits | {k for k in fields if fields[k]["namespace"]})})
    return evidence(output, expected, {"matched_tables": len(expected), "sources": len(data["tables"])})


excerpt_tool = adapter("schema_excerpt", "Match hinted columns and retain identifier columns",
                       "schema", _excerpt, _excerpt_check)
