"""Recover a missing entity label from independently mapped peer sources."""

from dataclasses import dataclass
from statistics import mean
from typing import Iterable, Mapping

from .evidence_linkage import normalized_value


@dataclass(frozen=True, slots=True)
class LabelBindingEvidence:
    column: str
    strength: float
    competing_strength: float
    matches: dict[str, int]
    reference_counts: dict[str, int]


def label_value(value):
    if not isinstance(value, str) or not 3 <= len(value) <= 280:
        return ''
    if value.lstrip().lower().startswith(('http://', 'https://', 'ftp://', 'www.')):
        return ''
    cell = normalized_value(value)
    return cell if sum(char.isalpha() for char in cell) >= 3 else ''


def recover_label_binding(columns: Mapping[str, Iterable], peers: Mapping[str, Iterable], *, excluded=()):
    """Propose a single unused column where distinct labels corroborate the role."""
    reference = {source: {text for value in values if (text := label_value(value))}
                 for source, values in peers.items()}
    reference = {source: values for source, values in reference.items() if len(values) >= 25}
    if not reference:
        return None
    proposals = []
    for column in sorted(columns.keys() - set(excluded)):
        observed = {text for value in columns[column] if (text := label_value(value))}
        if len(observed) < 25:
            continue
        hits = {source: len(observed & values) for source, values in reference.items()}
        rates = {source: count / min(len(observed), len(reference[source])) for source, count in hits.items()}
        supported = [value for source, value in rates.items() if hits[source] >= 25 and value >= .10]
        if len(reference) > 1:
            eligible = len(supported) >= 2
        else:
            eligible = bool(supported and supported[0] >= .25)
        proposals.append((mean(rates.values()), column, eligible, hits))
    proposals.sort(reverse=True)
    if not proposals:
        return None
    best, column, eligible, hits = proposals[0]
    runner_up = proposals[1][0] if len(proposals) > 1 else 0
    if not eligible or best - runner_up < .07:
        return None
    return LabelBindingEvidence(column, best, runner_up, hits,
                                {source: len(values) for source, values in reference.items()})
