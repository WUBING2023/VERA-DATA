"""Suggest bindings from exact, field-specific evidence within one data task."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import islice
import re
import unicodedata


MAX_PROFILE_ROWS = 12_288
MAX_LIST_ITEMS = 32
MAX_VALUE_LENGTH = 512
CROSS_SOURCE_HITS = 12
VOCABULARY_HITS = 4
COMPETITOR_MARGIN = 0.10
IDENTIFIER_FIELD = re.compile(r"(?i:^id$|[-_ ]id$)|(?<=[a-z0-9])(?:ID|Id)$")
CODE_FIELD = re.compile(r"(?i:^code$|[-_ ]code$)|(?<=[a-z0-9])Code$")
NON_TEXT_FORMATS = frozenset({"date", "date-time", "duration", "time", "uri", "uri-reference", "uuid", "email"})
IDENTIFIER_VALUE = re.compile(r"(?=[a-z0-9_.:-]*\d)[a-z0-9_.:-]+\Z")


@dataclass(frozen=True, slots=True)
class SchemaEvidence:
    method: str
    distinct_matches: int
    distinct_observed: int
    distinct_reference: int
    observed_coverage: float
    anchor_sources: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SchemaBindingCandidate:
    source: str
    target: str
    column: str
    evidence: tuple[SchemaEvidence, ...]


def exact_text(value):
    if isinstance(value, str) and len(value) <= MAX_VALUE_LENGTH:
        text = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
        if any(char.isalpha() for char in text):
            return text
    return ""


def distinct_values(values):
    observed = set()
    for value in islice(values, MAX_PROFILE_ROWS):
        items = islice(value, MAX_LIST_ITEMS) if isinstance(value, (list, tuple)) else (value,)
        observed.update(text for item in items if (text := exact_text(item)))
    return observed


def descriptive_values(values):
    return {value for value in values if sum(char.isalpha() for char in value) >= 4
            and not IDENTIFIER_VALUE.fullmatch(value) and "@" not in value
            and not value.startswith(("http://", "https://", "www.", "ftp://"))}


def eligible_fields(fields):
    for name, specification in fields.items():
        kind = specification.get("type", "string")
        kinds = {kind} if isinstance(kind, str) else set(kind or ())
        if (IDENTIFIER_FIELD.search(name) or specification.get("format") in NON_TEXT_FORMATS
                or specification.get("role") == "identifier" or specification.get("x-identifier")
                or not kinds & {"string", "array"} or not kinds <= {"string", "array", "null"}):
            continue
        yield name, specification


def exclusive_references(anchors, vocabularies):
    owners = {}
    ambiguous = set()
    for field, vocabulary in vocabularies.items():
        for terms in (vocabulary, *anchors[field].values()):
            for term in terms:
                if owners.setdefault(term, field) != field:
                    ambiguous.add(term)
    return owners.keys() - ambiguous


def score_evidence(values, descriptive, anchors, reference, vocabulary, exclusive):
    evidence, strength, eligible = [], 0.0, False
    if values and vocabulary:
        hits = len(values & vocabulary & exclusive)
        coverage = hits / len(values)
        if hits:
            strength = coverage
            eligible = hits >= VOCABULARY_HITS and coverage >= 0.80
            evidence.append(SchemaEvidence("public_vocabulary", hits, len(values), len(vocabulary), coverage))
    if not descriptive or not reference:
        return evidence, strength, eligible
    matches = descriptive & reference & exclusive
    if len(matches) >= VOCABULARY_HITS:
        overlap = len(matches) / min(len(descriptive), len(reference))
        coverage = len(matches) / len(values)
        strength = max(strength, overlap)
        eligible |= len(matches) >= CROSS_SOURCE_HITS and overlap >= 0.20 and coverage >= 0.06
        evidence.append(SchemaEvidence("same_task_exact_values", len(matches), len(values), len(reference), coverage,
                                       tuple(sorted(source for source, terms in anchors.items() if terms & matches))))
    return evidence, strength, eligible


def suggest_schema_bindings(source_columns, existing_bindings, target_fields, *,
                            vocabularies=None, candidate_columns=None):
    """Return mutually unambiguous proposals, leaving all current bindings untouched.

    Input bindings are target-to-column and supplied by the caller for this task.
    Evidence reports distinct counts and source names without returning source values.
    """
    fields = dict(eligible_fields(target_fields))
    public = vocabularies or {}
    vocabulary = {name: distinct_values((*(spec.get("enum") or ()), *public.get(name, ())))
                  for name, spec in fields.items()}
    bindings = {source: existing_bindings.get(source, {}) for source in source_columns}
    allowed = {source: set(columns) - set(bindings[source].values())
               for source, columns in source_columns.items()}
    if candidate_columns is not None:
        allowed = {source: columns & set(candidate_columns.get(source, ())) for source, columns in allowed.items()}
    anchors = defaultdict(dict)
    for source, mapping in bindings.items():
        for target, column in mapping.items():
            if target in fields and column in source_columns[source]:
                raw_values = distinct_values(source_columns[source][column])
                anchors[target][source] = descriptive_values(raw_values)
    exclusive = exclusive_references(anchors, vocabulary)

    proposals = []
    for source, column_names in allowed.items():
        targets = fields.keys() - bindings[source].keys()
        other_sources = {target: {name: terms for name, terms in anchors[target].items() if name != source}
                         if not CODE_FIELD.search(target) else {} for target in targets}
        references = {target: set().union(*by_source.values()) for target, by_source in other_sources.items()}
        by_column, by_target = defaultdict(list), defaultdict(list)
        for column in sorted(column_names):
            values = distinct_values(source_columns[source][column])
            descriptive = descriptive_values(values)
            for target in sorted(targets):
                evidence, strength, eligible = score_evidence(values, descriptive, other_sources[target],
                                                              references[target], vocabulary[target], exclusive)
                if strength:
                    item = (target, column, strength, eligible, evidence)
                    by_column[column].append(item)
                    by_target[target].append(item)
        for column, options in by_column.items():
            best = max(options, key=lambda item: item[2])
            target, _, strength, eligible, evidence = best
            competitors = [item[2] for item in (*options, *by_target[target]) if item is not best]
            if eligible and strength - max(competitors, default=0.0) >= COMPETITOR_MARGIN:
                proposals.append(SchemaBindingCandidate(source, target, column, tuple(evidence)))
    return tuple(sorted(proposals, key=lambda item: (item.source, item.target, item.column)))
