"""Separate candidate discovery from acceptance and record contradictory evidence."""

from collections import Counter, defaultdict
from itertools import combinations

from rapidfuzz.fuzz import ratio, token_sort_ratio

from .evidence_linkage import LinkEvidence, MIN_MARGIN, resolve_evidence_pairs, scoped_conflict, second_best


def score_independent(left, right):
    if scoped_conflict(left.scope, right.scope):
        return None, "scope_conflict"
    anchor = {a for a, b in zip(left.anchor, right.anchor, strict=True) if a and a == b}
    scope = {a for a, b in zip(left.scope, right.scope, strict=True) if a and a == b} - anchor
    corroboration = {a for a, b in zip(left.context, right.context, strict=True)
                     if a and a == b and a not in anchor and a not in scope}
    shared = (anchor | scope | corroboration) - {left.label, right.label}
    if not shared:
        return None, "no_independent_support"
    if not left.label or not right.label:
        if anchor and len(shared) >= 2:
            return 93, "scoped_anchor_without_label"
        return None, "missing_primary_evidence"
    similarity = max(ratio(left.label, right.label), token_sort_ratio(left.label, right.label))
    if similarity >= 91 or anchor and scope and similarity >= 78:
        score = round(similarity) + min(len(anchor), 2) * 7 + min(len(scope), 2) * 4 + min(len(corroboration), 3) * 3
        return score, "multiple_independent_signals"
    return None, "conflicting_or_dissimilar_label"


def rank_evidence_pairs(left, right, emit_candidate):
    counts = Counter()
    left_ranking, right_ranking = defaultdict(list), defaultdict(list)

    def inspect(i, j):
        emit_candidate(i, j)
        counts["candidates"] += 1
        score, status = score_independent(left[i], right[j])
        counts[status] += 1
        if score is not None:
            second_best(left_ranking, i, score, j)
            second_best(right_ranking, j, score, i)

    # Preserve the established candidate coverage and budget for the ranking ablation.
    _, search = resolve_evidence_pairs(left, right, inspect)
    counts["record_candidate_cap"] = search.get("record_candidate_cap", 0)
    accepted = []
    for i, options in left_ranking.items():
        score, j = options[0]
        competitors = right_ranking[j]
        if (competitors[0][1] != i or len(options) > 1 and score - options[1][0] < MIN_MARGIN
                or len(competitors) > 1 and score - competitors[1][0] < MIN_MARGIN):
            counts["ambiguous_competitor"] += 1
            continue
        accepted.append((i, j, score / 131))
    counts["reciprocal_matches"] = len(accepted)
    return accepted, dict(counts)


def cluster_records(records, fields, emit_candidate, emit_match, *, ranker=rank_evidence_pairs, authoritative_anchors=()):
    """Validate both pairwise and transitive scope constraints over registered fields."""
    label, anchors, scopes, context = fields
    if not set(authoritative_anchors) <= set(anchors):
        raise ValueError("Only anchors registered in a single comparable namespace may be authoritative.")
    scope_fields = tuple(dict.fromkeys((*scopes, *authoritative_anchors)))
    root, fixed_scope, sources, features = {}, {}, {}, {}
    for source, rows in records.items():
        observations = []
        for i, (_, row) in enumerate(rows):
            signal = LinkEvidence.from_values(row.get(label), (row.get(x) for x in anchors),
                (row.get(x) for x in scope_fields), (row.get(x) for x in context))
            node = (source, i)
            root[node] = node
            fixed_scope[node] = signal.scope
            sources[node] = {source}
            observations.append(signal)
        features[source] = observations

    def representative(item):
        while root[item] != item:
            root[item] = root[root[item]]
            item = root[item]
        return item

    edges, evidence = [], {}
    for first, second in combinations(records, 2):
        def candidate(i, j):
            emit_candidate(records[first][i][0], records[second][j][0])
        pairs, proof = ranker(features[first], features[second], candidate)
        evidence[first + "/" + second] = proof
        edges.extend((score, first, second, i, j) for i, j, score in pairs)
    decisions = Counter()
    for score, first, second, i, j in sorted(edges, key=lambda entry: (-entry[0], *entry[1:])):
        a, b = representative((first, i)), representative((second, j))
        if a != b:
            if sources[a] & sources[b] or scoped_conflict(fixed_scope[a], fixed_scope[b]):
                decisions["cluster_source_or_scope_conflict"] += 1
                continue
            sources[a].update(sources.pop(b))
            fixed_scope[a] = tuple(x or y for x, y in zip(fixed_scope[a], fixed_scope.pop(b), strict=True))
            root[b] = a
        emit_match(records[first][i][0], records[second][j][0], score)
        decisions["accepted_edges"] += 1
    clusters = defaultdict(list)
    for source, rows in records.items():
        for i, (identifier, row) in enumerate(rows):
            clusters[representative((source, i))].append((source, identifier, row))
    return clusters, {"pair_evidence": evidence, "cluster_decisions": dict(decisions)}
