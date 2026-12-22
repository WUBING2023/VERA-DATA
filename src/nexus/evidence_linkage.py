"""Bounded cross-source linkage with explicit evidence and scope conflicts."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import re
import unicodedata

from rapidfuzz.fuzz import ratio, token_sort_ratio

from .relationships import normalized_name


MAX_CANDIDATES = 36
MAX_LABEL_BLOCK = 24
MAX_RARE_BLOCK = 6
MAX_RARE_PASSES = 2
MIN_MARGIN = 3
IGNORED_TOKENS = frozenset({"with", "from", "into", "using", "based", "system", "study", "between"})


def normalized_value(value):
    if value is None or value == "":
        return ""
    text = str(value)
    if len(text) <= 256:
        return normalized_name(text)
    if len(text) > 2048:
        return ""
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


@dataclass(frozen=True, slots=True)
class LinkEvidence:
    label: str
    anchor: tuple[str, ...]
    scope: tuple[str, ...]
    context: tuple[str, ...]

    @classmethod
    def from_values(cls, label, anchor=(), scope=(), context=()):
        return cls(normalized_value(label), tuple(map(normalized_value, anchor)),
                   tuple(map(normalized_value, scope)), tuple(map(normalized_value, context)))


def scoped_conflict(left, right):
    return any(a and b and a != b for a, b in zip(left, right, strict=True))


def candidate_tokens(label):
    return {part for part in label.split() if len(part) >= 4 and part not in IGNORED_TOKENS}


def update_index(index, key, row, limit):
    if key:
        hits = index[key]
        if len(hits) <= limit:
            hits.append(row)


def conforming_hits(index, key, limit):
    matches = index.get(key, ())
    return matches if len(matches) <= limit else ()


def second_best(ranking, row, score, partner):
    result = ranking[row]
    result.append((score, partner))
    result.sort(key=lambda item: (-item[0], item[1]))
    if len(result) > 2:
        result.pop()


def compare(a, b, left_count, right_count):
    if scoped_conflict(a.scope, b.scope):
        return None, "scope_conflict"
    anchors = sum(bool(x) and x == y for x, y in zip(a.anchor, b.anchor, strict=True))
    scope_hits = sum(bool(x) and x == y for x, y in zip(a.scope, b.scope, strict=True))
    group_hits = sum(bool(x) and x == y for x, y in zip(a.context, b.context, strict=True))
    support = anchors + scope_hits + group_hits
    if not a.label or not b.label:
        return (93, "anchor_only") if anchors and support >= 2 else (None, "missing_label")
    exact = a.label == b.label
    label = 100 if exact else max(ratio(a.label, b.label), token_sort_ratio(a.label, b.label))
    if anchors and label >= 74:
        return min(100, 91 + 2 * support + round(label / 25)), "stable_anchor"
    needs_corroboration = (len(a.label) < 5 or left_count > 1 or right_count > 1
                           or bool(a.scope and not scope_hits))
    if exact and (support or not needs_corroboration):
        return min(100, 92 + 3 * scope_hits + 2 * group_hits), "exact_label"
    if not exact and support and label >= 91:
        return min(99, round(label) + 2 * scope_hits + min(3, group_hits)), "corroborated_fuzzy"
    return None, "insufficient_evidence"


def resolve_evidence_pairs(left, right, emit_candidate):
    """Emit bounded candidates and return reciprocal matches plus decision counts."""
    labels, anchors, tokens = defaultdict(list), defaultdict(list), defaultdict(list)
    for j, record in enumerate(right):
        update_index(labels, record.label, j, MAX_LABEL_BLOCK)
        for index, key in enumerate(record.anchor):
            if key:
                update_index(anchors, (index, key), j, MAX_LABEL_BLOCK)
        for token in candidate_tokens(record.label):
            update_index(tokens, token, j, MAX_RARE_BLOCK)

    left_count = Counter(record.label for record in left)
    options_l, options_r = defaultdict(list), defaultdict(list)
    evidence = Counter()
    for i, a in enumerate(left):
        candidates = dict.fromkeys(conforming_hits(labels, a.label, MAX_LABEL_BLOCK))
        for index, key in enumerate(a.anchor):
            if key:
                candidates.update(dict.fromkeys(conforming_hits(anchors, (index, key), MAX_LABEL_BLOCK)))
        rare_hits = [(len(hits), token, hits) for token in candidate_tokens(a.label)
                     if (hits := conforming_hits(tokens, token, MAX_RARE_BLOCK))]
        for _, _, hits in sorted(rare_hits)[:MAX_RARE_PASSES]:
            candidates.update(dict.fromkeys(hits))
        if len(candidates) > MAX_CANDIDATES:
            evidence["record_candidate_cap"] += 1
        for j in list(candidates)[:MAX_CANDIDATES]:
            b = right[j]
            emit_candidate(i, j)
            evidence["candidates"] += 1
            score, label = compare(a, b, left_count[a.label], len(labels[b.label]))
            evidence[label] += 1
            if score is not None:
                second_best(options_l, i, score, j)
                second_best(options_r, j, score, i)

    matches = []
    for i, options in options_l.items():
        score, j = options[0]
        competing = options_r[j]
        if (competing[0][1] != i or len(options) > 1 and score - options[1][0] < MIN_MARGIN
                or len(competing) > 1 and score - competing[1][0] < MIN_MARGIN):
            evidence["ambiguous_competitor"] += 1
            continue
        matches.append((i, j, score / 100))
    evidence["reciprocal_matches"] = len(matches)
    return matches, dict(evidence)
