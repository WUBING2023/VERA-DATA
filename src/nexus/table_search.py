"""Bound nomination on wide tables before measuring candidate joins."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import product

import polars as pl
from rapidfuzz import fuzz

from .contracts import SourceField
from .relationship_discovery import words
from .table_io import TableSnapshot


MAX_SINGLE_MEASUREMENTS = 224
PROBE_FIELDS_PER_TYPE = 24
PROBE_WINDOW = 16
PROBE_TEXT_BYTES = 256
KEY_WORDS = {"id", "identifier", "key", "code", "no", "number", "ref", "uuid", "account", "member", "patient", "region", "plant"}


@dataclass
class TableSearch:
    fields: dict[str, dict[str, SourceField]]
    counts: dict[tuple[str, str], int]
    quotas: dict[tuple[str, str], int]

    def limited(self, left: str, right: str) -> bool:
        return self.counts.get((left, right), 0) > self.quotas.get((left, right), 0)


def exact_search(snapshots: dict[str, TableSnapshot]) -> TableSearch:
    fields = {name: {
        key: field for key, field in snapshot.fields.items()
        if field.type in {"text", "integer"} and (field.namespace or field.semantic is None)
    } for name, snapshot in snapshots.items()}
    scopes = {name: Counter((field.type, field.namespace or None) for field in names.values())
              for name, names in fields.items()}
    by_type = {name: Counter(field.type for field in names.values()) for name, names in fields.items()}
    counts = {}
    for left, right in product(fields, repeat=2):
        if left != right:
            counts[left, right] = sum(
                count * (by_type[right][kind] if scope is None
                         else scopes[right][kind, scope] + scopes[right][kind, None])
                for (kind, scope), count in scopes[left].items()
            )
    quotas = dict.fromkeys(counts, 0)
    remaining = MAX_SINGLE_MEASUREMENTS
    active = [pair for pair, count in counts.items() if count]
    while remaining and active:
        for pair in active[:remaining]:
            quotas[pair] += 1
            remaining -= 1
        active = [pair for pair in active if quotas[pair] < counts[pair]]
    return TableSearch(fields, counts, quotas)


def bounded_fields(search: TableSearch, profiles: dict) -> dict[str, list[str]]:
    label_sources = defaultdict(set)
    for source, fields in search.fields.items():
        for field in fields.values():
            label_sources[field.type, words(field.path[-1])].add(source)
    selected = {}
    for source, fields in search.fields.items():
        def priority(name: str):
            field = fields[name]
            label = words(field.path[-1])
            counts = profiles[source][name]
            return (
                bool(field.namespace), bool(KEY_WORDS.intersection(label.split())),
                len(label_sources[field.type, label]) > 1, counts["typed_records"],
                counts["distinct"], name,
            )

        selected[source] = [
            name for kind in ("integer", "text")
            for name in sorted((name for name, field in fields.items() if field.type == kind),
                               key=priority, reverse=True)[:PROBE_FIELDS_PER_TYPE]
        ]
    return selected


def sample_columns(snapshot: TableSnapshot, names: list[str]) -> dict[str, set]:
    if not names:
        return {}
    columns = []
    for name in names:
        value = pl.col(name)
        if snapshot.fields[name].type == "text":
            value = pl.when((value.str.len_bytes() <= PROBE_TEXT_BYTES) & (value.str.strip_chars() != "")).then(value)
        columns.append(value.alias(name))
    last = max(0, snapshot.record_count - PROBE_WINDOW)
    offsets = sorted({0, last // 2, last})
    pieces = [snapshot.scan().slice(offset, PROBE_WINDOW).select(columns) for offset in offsets]
    frame = pl.concat(pieces).collect(engine="streaming")
    return {name: set(frame[name].drop_nulls()) for name in names}


def compatible_pairs(left: dict[str, SourceField], right: dict[str, SourceField]):
    scopes = defaultdict(list)
    by_type = defaultdict(list)
    for key, field in right.items():
        scopes[field.type, field.namespace or None].append(key)
        by_type[field.type].append(key)
    for a, field in left.items():
        targets = (scopes[field.type, field.namespace] + scopes[field.type, None]
                   if field.namespace else by_type[field.type])
        yield from ((a, b) for b in targets)


def nominate(snapshots: dict[str, TableSnapshot], search: TableSearch, profiles: dict):
    fields = bounded_fields(search, profiles)
    limited_sources = {source for left, right in search.counts if search.limited(left, right) for source in (left, right)}
    probes = {name: sample_columns(snapshots[name], fields[name]) for name in limited_sources}
    for (left, right), quota in search.quotas.items():
        if not quota:
            continue
        lhs, rhs = search.fields[left], search.fields[right]
        if not search.limited(left, right):
            yield from ((left, a, right, b) for a, b in compatible_pairs(lhs, rhs))
            continue

        def rank(pair: tuple[str, str]):
            a, b = pair
            left_label, right_label = words(lhs[a].path[-1]), words(rhs[b].path[-1])
            lhs_values, rhs_values = probes[left][a], probes[right][b]
            overlap = len(lhs_values & rhs_values)
            right_profile = profiles[right][b]
            return (
                bool(lhs[a].namespace and lhs[a].namespace == rhs[b].namespace),
                left_label == right_label,
                bool(overlap),
                overlap / max(len(lhs_values), 1),
                fuzz.ratio(left_label, right_label),
                right_profile["distinct"] / max(right_profile["typed_records"], 1),
                a, b,
            )

        shortlist = compatible_pairs({key: lhs[key] for key in fields[left]}, {key: rhs[key] for key in fields[right]})
        ranked = sorted(shortlist, key=rank, reverse=True)[:quota]
        yield from ((left, a, right, b) for a, b in ranked)
