"""Recover a missing label using independently corroborated scoped identities."""

from collections import defaultdict
from dataclasses import dataclass
from statistics import mean

from rapidfuzz.fuzz import ratio, token_set_ratio

from .evidence_linkage import normalized_value
from .foundation_labels import label_value


@dataclass(frozen=True, slots=True)
class WitnessedLabelBinding:
    column: str
    strength: float
    competing_strength: float
    matched_records: int
    matches: dict[str, int]
    reference_counts: dict[str, int]


def _identity_index(records, code_field, scope_field):
    index = defaultdict(list)
    for record in records:
        scope = normalized_value(record.get(scope_field))
        code = ''.join(normalized_value(record.get(code_field)).split())
        if scope and 4 <= len(code) <= 40 and any(char.isdigit() for char in code):
            index[(scope, code)].append(record)
    return {key: group[0] for key, group in index.items() if len(group) == 1}


def recover_label_from_witnesses(target, raw, peers, *, label, code, scope, excluded=()):
    """A candidate must fit several distinct entity labels, from two sources.

    A shared code is used only to nominate witnesses. It cannot bind columns
    through an ambiguous within-source match or accept an entity merge.
    """
    current = _identity_index(target, code, scope)
    witnesses = {}
    for peer, records in peers.items():
        other = _identity_index(records, code, scope)
        support = [(item['record_id'], text) for key, item in current.items()
                   if key in other and (text := label_value(other[key].get(label)))]
        if len(support) >= 12:
            witnesses[peer] = support
    if len(witnesses) < 2:
        return None

    fields = set().union(*(row.keys() for row in raw.values())) - set(excluded)
    proposals = []
    for field in sorted(fields):
        related = {}
        for peer, samples in witnesses.items():
            supported = set()
            for identifier, expected in samples:
                observed = label_value(raw[identifier].get(field))
                if len(observed.split()) >= 3 and max(ratio(observed, expected), .95 * token_set_ratio(observed, expected)) >= 78:
                    supported.add(identifier)
            related[peer] = supported
        hits = {peer: len(records) for peer, records in related.items()}
        strength = {peer: hits[peer] / len(samples) for peer, samples in witnesses.items()}
        good = [peer for peer, share in strength.items() if hits[peer] >= 12 and share >= .55]
        witnesses_used = len(set().union(*(related[peer] for peer in good)))
        proposals.append((mean(strength.values()), field, len(good) >= 2 and witnesses_used >= 18, witnesses_used, hits))
    proposals.sort(reverse=True)
    if not proposals:
        return None
    best, column, eligible, count, matches = proposals[0]
    runner_up = proposals[1][0] if len(proposals) > 1 else 0.0
    if not eligible or best - runner_up < .18:
        return None
    return WitnessedLabelBinding(column, best, runner_up, count, matches,
                                 {source: len(samples) for source, samples in witnesses.items()})
