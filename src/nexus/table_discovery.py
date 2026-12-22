"""Choose a bounded set of candidates for full-table measurements."""

from collections import defaultdict
from itertools import combinations, islice, product, zip_longest

import polars as pl
from rapidfuzz import fuzz

from .contracts import KeyPair, Link
from .relationship_discovery import candidate, words
from .relationships import relationship_id, time_value
from .table_io import TableSnapshot
from .table_relationships import measure_table
from .table_search import PROBE_TEXT_BYTES


PROBE_ROWS = 192
PROBE_ROLE_FIELDS = 48
MEASUREMENT_LIMIT = 24
END_WORDS = {"end", "ends", "until", "expiration", "expiry", "expires", "closed", "to"}
NAME_WORDS = {"name", "title", "label", "dba", "alias"}
ROLE_WORDS = NAME_WORDS | END_WORDS | {"date", "time", "timestamp", "valid", "effective", "from", "start", "event"}


def label(snapshot: TableSnapshot, field: str) -> str:
    return words(snapshot.fields[field].path[-1])


def text_roles(snapshot: TableSnapshot) -> tuple[list[str], list[str]]:
    columns = [name for name, field in snapshot.fields.items() if field.type == "text"]
    if not columns:
        return [], []
    if len(columns) > PROBE_ROLE_FIELDS:
        columns = sorted(columns, key=lambda name: bool(ROLE_WORDS.intersection(label(snapshot, name).split())),
                         reverse=True)[:PROBE_ROLE_FIELDS]
    probe = [pl.when(pl.col(name).str.len_bytes() <= PROBE_TEXT_BYTES).then(pl.col(name)).alias(name) for name in columns]
    sample = snapshot.scan().head(PROBE_ROWS).select(probe).collect(engine="streaming")
    dates, names = [], []
    for name in columns:
        values = sample[name].drop_nulls().unique()
        if len(values) and sum(bool(time_value(value)) for value in values) * 5 >= len(values) * 4:
            dates.append(name)
        elif len(values) and (
            NAME_WORDS.intersection(label(snapshot, name).split())
            or sum(len(value) >= 4 and value.replace(" ", "").isalpha() for value in values) * 5 >= len(values) * 4
        ):
            names.append(name)
    return dates, names


def unique_fields(pairs: tuple[KeyPair, ...]) -> bool:
    return len({item.left for item in pairs}) == len({item.right for item in pairs}) == len(pairs)


def ranked_candidates(left: TableSnapshot, right: TableSnapshot, singles: list[dict], classes: dict) -> list[Link]:
    left_dates, left_names = classes[left.source]
    right_dates, right_names = classes[right.source]

    def similarity(a, b):
        return fuzz.ratio(label(left, a), label(right, b))

    overlaps = [
        (item["left"]["field"], item["right"]["field"], item["matches"], item["right_distinct"])
        for item in singles
        if item["types_match"] and item["namespace_matches"] is not False
        and item["matches"] >= min(3, left.record_count) and item["right_duplicate_keys"]
    ]
    overlaps.sort(key=lambda item: (similarity(*item[:2]), item[2], item[3]), reverse=True)
    composite = []
    for size, limit in ((2, 6), (3, 5), (4, 5)):
        pairs = (tuple(KeyPair(left=a, right=b) for a, b, *_ in group)
                 for group in combinations(overlaps[:limit], size))
        for combo in islice((pair for pair in pairs if unique_fields(pair)), 3):
            first, *rest = combo
            composite.append(candidate(left, right, first.left, first.right, pairs=tuple(rest)))

    block_keys = [
        KeyPair(left=a, right=b) for a, b, count, distinct in overlaps
        if distinct > 1 and count * 2 >= left.record_count and a not in left_dates and b not in right_dates
    ][:3]
    fuzzy = []
    for a, b in sorted(product(left_names, right_names), key=lambda pair: similarity(*pair), reverse=True)[:2]:
        blocks = tuple(key for key in block_keys if key.left != a and key.right != b)
        fuzzy.extend(candidate(left, right, a, b, method="fuzzy", pairs=keys)
                     for keys in [*((key,) for key in blocks), ()])

    endings = [name for name in right_dates if END_WORDS.intersection(label(right, name).split())]
    starts = [name for name in right_dates if name not in endings]
    temporal = []
    for a, b in sorted(product(left_dates, starts), key=lambda pair: similarity(*pair), reverse=True)[:3]:
        for keys in [*((key,) for key in block_keys[:2]), ()]:
            end = next((name for name in endings if all(key.right != name for key in keys)), None)
            temporal.append(candidate(left, right, a, b, method="effective", pairs=keys, end=end))
            if end is not None:
                temporal.append(candidate(left, right, a, b, method="effective", pairs=keys))

    return [item for level in zip_longest(composite, temporal, fuzzy) for item in level if item is not None]


def discover_table_candidates(snapshots: dict[str, TableSnapshot], singles: list[dict]) -> list[dict]:
    by_source_pair = defaultdict(list)
    for item in singles:
        by_source_pair[item["left"]["source"], item["right"]["source"]].append(item)
    classes = {key: text_roles(snapshot) for key, snapshot in snapshots.items()}
    candidates = [
        ranked_candidates(left, right, by_source_pair[left.source, right.source], classes)
        for left, right in product(snapshots.values(), repeat=2)
        if left.source != right.source and any(
            field.semantic is None for snapshot in (left, right) for field in snapshot.fields.values()
        )
    ]
    links = (item for group in zip_longest(*candidates) for item in group if item is not None)
    seen = set()
    evidence = []
    for link in links:
        key = relationship_id(link)
        if key in seen:
            continue
        seen.add(key)
        measured = measure_table(snapshots[link.left.source], snapshots[link.right.source], link)
        if measured["types_match"] and (
            measured["matches"] or measured["conflicting_groups"] or measured["comparison_limit"]
        ):
            evidence.append(measured)
        if len(seen) == MEASUREMENT_LIMIT:
            break
    return evidence
