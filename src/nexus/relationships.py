from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import re
import unicodedata

import polars as pl
from rapidfuzz import fuzz, process

from .contracts import Link, Snapshot
from .key_preparation import pair_steps, prepare, prepared_kind
from .sources import at_path, series_for
from .store import digest


FUZZY_MIN_SCORE = 90
FUZZY_MIN_MARGIN = 6
FUZZY_COMPARISON_LIMIT = 1_000_000
FRACTION = re.compile(r"[.,](\d+)")
ZONE_OFFSET = re.compile(r"[+-]")


def advanced(link: Link) -> bool:
    return link.method != "exact" or bool(link.pairs or link.supplement or getattr(link, "key_preparation", ()))


def field_pairs(link: Link) -> tuple[tuple[str, str], ...]:
    pairs = tuple(sorted((part.left, part.right) for part in link.pairs))
    if link.method == "exact":
        return tuple(sorted(((link.left.field, link.right.field), *pairs)))
    return pairs


def relationship_id(link: Link) -> str:
    if getattr(link, "key_preparation", ()):
        definition = link.model_dump(mode="json", exclude={"reason", "cardinality"})
        definition["key_preparation"].sort(key=lambda step: step["pair"])
        return "rel_" + digest(definition)[:24]
    if not advanced(link):
        return f"{link.left.source}.{link.left.field}->{link.right.source}.{link.right.field}"
    anchor = None if link.method == "exact" else (link.left.field, link.right.field)
    definition = (link.left.source, link.right.source, link.method, anchor, field_pairs(link), link.valid_to)
    if link.supplement:
        definition += (tuple((field.left, field.right, field.comparator) for field in link.supplement),)
    return "rel_" + digest(definition)[:24]


def relationship_label(link: Link) -> str:
    left, right = link.left, link.right
    equality = " + ".join(f"{left.source}.{a} = {right.source}.{b}" for a, b in field_pairs(link))
    if getattr(link, "key_preparation", ()):
        equality += " · 按计划规范化键"
    if link.method == "exact":
        return f"{equality} · Splink 补匹配" if link.supplement else equality
    end = f" 至 {right.source}.{link.valid_to}" if link.valid_to else ""
    suffix = f" · 限定 {equality}" if equality else ""
    verb = "名称相似" if link.method == "fuzzy" else "按时点生效"
    return f"{verb} · {left.source}.{left.field} → {right.source}.{right.field}{end}{suffix}"


@dataclass
class RelationshipResult:
    targets: list[int | None]
    exceptions: dict[int, str] = field(default_factory=dict)
    scores: dict[int, dict] = field(default_factory=dict)
    right_key_count: int = 0
    right_distinct: int = 0
    right_duplicate_keys: int = 0
    invalid_right_rows: int = 0
    conflicting_groups: int = 0
    comparison_limit: bool = False
    probabilistic: dict | None = None
    key_preparation: dict | None = None

    def summary(self) -> dict:
        return {"matches": sum(target is not None for target in self.targets),
                "right_key_count": self.right_key_count, "right_distinct": self.right_distinct,
                "right_duplicate_keys": self.right_duplicate_keys, "invalid_right_rows": self.invalid_right_rows,
                "conflicting_groups": self.conflicting_groups, "comparison_limit": self.comparison_limit,
                "exceptions_by_reason": dict(Counter(self.exceptions.values())),
                "nonidentical_text_matches": sum(item.get("score", 100) < 100 for item in self.scores.values()),
                **({"key_preparation": self.key_preparation} if self.key_preparation is not None else {}),
                **({"probabilistic": self.probabilistic} if self.probabilistic is not None else {})}


def compatible(left: Snapshot, right: Snapshot, link: Link) -> bool:
    comparisons = tuple((item.left, item.right) for item in link.supplement)
    if getattr(link, "key_preparation", ()):
        pairs = pair_steps(link)[int(link.method == "effective"):]
    else:
        pairs = [(a, b, None, None) for a, b in (*field_pairs(link), *comparisons)]
    for a, b, left_op, right_op in pairs:
        lhs, rhs = left.fields.get(a), right.fields.get(b)
        if not lhs or not rhs or (kind := prepared_kind(lhs, left_op)) not in {"text", "integer"} or kind != prepared_kind(rhs, right_op):
            return False
        if lhs.namespace and rhs.namespace and lhs.namespace != rhs.namespace:
            return False
    if link.method == "exact":
        return True
    lhs, rhs = left.fields.get(link.left.field), right.fields.get(link.right.field)
    if not lhs or not rhs or lhs.type != "text" or rhs.type != "text":
        return False
    if link.method == "fuzzy":
        return not (lhs.namespace and rhs.namespace and lhs.namespace != rhs.namespace)
    return link.valid_to is None or (link.valid_to in right.fields and right.fields[link.valid_to].type == "text")


def keys_for(snapshot: Snapshot, columns: tuple[str, ...]) -> list[tuple | None]:
    if not columns:
        return [()] * len(snapshot.records)
    return [key if None not in key else None for key in zip(*(series_for(snapshot, name) for name in columns))]


def exact_composite(left: Snapshot, right: Snapshot, link: Link) -> RelationshipResult:
    pairs = field_pairs(link)
    columns = [f"k{i}" for i in range(len(pairs))]
    left_frame = pl.DataFrame([series_for(left, pair[0]).alias(name) for pair, name in zip(pairs, columns)])
    right_frame = pl.DataFrame([series_for(right, pair[1]).alias(name) for pair, name in zip(pairs, columns)]
                               ).with_row_index("target").drop_nulls(columns)
    distinct = right_frame.select(columns).n_unique()
    duplicates = right_frame.height - distinct
    result = RelationshipResult([None] * len(left.records), right_key_count=right_frame.height,
                                right_distinct=distinct, right_duplicate_keys=duplicates)
    if not duplicates and right_frame.height:
        result.targets = left_frame.join(right_frame, on=columns, how="left", validate="m:1",
                                         maintain_order="left")["target"].to_list()
    return result


@lru_cache(maxsize=4096)
def normalized_name(text: str) -> str:
    if len(text) > 256:
        return ""
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(character if character.isalnum() or unicodedata.category(character).startswith("M")
                            else " " for character in text).split())


def fuzzy_match(left: Snapshot, right: Snapshot, link: Link) -> RelationshipResult:
    pairs = field_pairs(link)
    lhs = keys_for(left, tuple(a for a, _ in pairs))
    rhs = keys_for(right, tuple(b for _, b in pairs))
    choices = defaultdict(dict)
    for index, (block, name) in enumerate(zip(rhs, series_for(right, link.right.field))):
        if block is not None and name and (value := normalized_name(name)):
            choices[block][index] = value
    left_names = series_for(left, link.left.field)
    queries = [(block, normalized_name(name) if name else "") for block, name in zip(lhs, left_names)]
    result = RelationshipResult([None] * len(left.records),
                                right_key_count=sum(map(len, choices.values())),
                                right_distinct=sum(len(set(names.values())) for names in choices.values()))
    if sum(len(choices.get(block, ())) for block, name in set(queries) if block is not None and name
           ) > FUZZY_COMPARISON_LIMIT:
        result.comparison_limit = True
        return result

    scored = {}
    for index, (block, name) in enumerate(queries):
        if block is None or not name:
            result.exceptions[index] = "invalid_relationship_key"
            continue
        key = (block, name)
        if key not in scored:
            scored[key] = process.extract(name, choices.get(block, {}), scorer=fuzz.ratio, limit=2,
                                          score_cutoff=FUZZY_MIN_SCORE - FUZZY_MIN_MARGIN)
        best = scored[key]
        if not best or best[0][1] < FUZZY_MIN_SCORE:
            result.exceptions[index] = "fuzzy_below_threshold"
            continue
        _, score, target = best[0]
        margin = score - best[1][1] if len(best) == 2 else None
        if margin is not None and margin < FUZZY_MIN_MARGIN:
            result.exceptions[index] = "ambiguous_relationship"
            continue
        result.targets[index] = target
        result.scores[index] = {"score": round(score, 4), "margin": round(margin, 4) if margin is not None else None}
    return result


@lru_cache(maxsize=16384)
def legacy_time_value(value: str) -> tuple[str, int] | None:
    try:
        if len(value) == 10 and value[4] == value[7] == "-":
            return "date", date.fromisoformat(value).toordinal()
        if len(value) < 16 or value[10] not in "T " or value[13] != ":":
            return None
        parsed = datetime.fromisoformat(value)
        mode = "zoned" if parsed.utcoffset() is not None else "local"
        if mode == "zoned":
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return mode, (parsed - datetime(1970, 1, 1)) // timedelta(microseconds=1)
    except (ValueError, OverflowError):
        return None


@lru_cache(maxsize=16384)
def time_parts(value: str) -> tuple[str, int, int] | None:
    parsed = legacy_time_value(value)
    if parsed is None:
        return None
    mode, point = parsed
    if mode == "date":
        return mode, point, 0
    clock = value[11:]
    offset_position = ZONE_OFFSET.search(clock)
    offset = clock[offset_position.start():] if offset_position else ""
    if offset:
        clock = clock[:offset_position.start()]
    pieces = [FRACTION.search(part) for part in (clock, offset)]
    digits = [piece.group(1) if piece else "" for piece in pieces]
    if any(part[9:].strip("0") for part in digits):
        return None
    clock_tail = int(digits[0][6:9].ljust(3, "0"))
    instant = point * 1000 + clock_tail
    if pieces[1]:
        # Compute fractional offsets from text; some datetime implementations round offsets near zero.
        unsigned = offset[1:pieces[1].start()].replace(":", "").ljust(6, "0")
        hours, minutes, seconds = map(int, (unsigned[:2], unsigned[2:4], unsigned[4:6]))
        offset_ns = ((hours * 60 + minutes) * 60 + seconds) * 1_000_000_000 + int(digits[1][:9].ljust(9, "0"))
        local = legacy_time_value(value[:11 + offset_position.start()])
        if local is None:
            return None
        instant = local[1] * 1000 + clock_tail - (offset_ns if offset.startswith("+") else -offset_ns)
    micros, nanos = divmod(instant, 1000)
    return mode, micros, nanos


def time_value(value: str) -> tuple[str, int] | None:
    parts = time_parts(value)
    if parts is None:
        return None
    mode, point, nanos = parts
    return mode, point if mode == "date" else point * 1000 + nanos


def effective_match(left: Snapshot, right: Snapshot, link: Link, *, legacy_engine: bool = False) -> RelationshipResult:
    parse = legacy_time_value if legacy_engine else time_value
    pairs = field_pairs(link)
    lhs = keys_for(left, tuple(a for a, _ in pairs))
    rhs = keys_for(right, tuple(b for _, b in pairs))
    ends = series_for(right, link.valid_to) if link.valid_to else [None] * len(right.records)
    result = RelationshipResult([None] * len(left.records))
    history = defaultdict(list)
    invalid_keys = set()
    for index, (key, start, end) in enumerate(zip(rhs, series_for(right, link.right.field), ends)):
        valid_from = parse(start) if start else None
        valid_to = parse(end) if end else None
        # A wrong-typed end is invalid rather than the open-ended null case.
        raw_end = at_path(right.records[index]["data"], right.fields[link.valid_to].path) if link.valid_to else None
        if key is None or not valid_from or (raw_end is not None and (not valid_to
                or valid_to[0] != valid_from[0] or valid_to[1] <= valid_from[1])):
            result.invalid_right_rows += 1
            if key is not None:
                invalid_keys.add(key)
            continue
        mode, start_at = valid_from
        history[key, mode].append((start_at, valid_to[1] if valid_to else None, index))
        result.right_key_count += 1

    group_ids = {}
    conflicts = set()
    version_rows = []
    grains = Counter(key for key, _ in history)
    invalid_keys.update(key for key, count in grains.items() if count > 1)
    for group, records in history.items():
        records.sort(key=lambda item: item[0])
        result.right_distinct += len({start for start, _, _ in records})
        if any(a[0] == b[0] or (link.valid_to is not None and (a[1] is None or a[1] > b[0]))
               for a, b in zip(records, records[1:])):
            conflicts.add(group)
            continue
        if group[0] in invalid_keys:
            continue
        group_ids[group] = len(group_ids)
        version_rows.extend((group_ids[group], start, end, index) for start, end, index in records)
    result.conflicting_groups = len({key for key, _ in conflicts} | invalid_keys)

    events = []
    for index, (key, timestamp) in enumerate(zip(lhs, series_for(left, link.left.field))):
        event = parse(timestamp) if timestamp else None
        if key is None or event is None:
            result.exceptions[index] = "invalid_relationship_time"
            continue
        mode, point = event
        group = (key, mode)
        if group in conflicts or key in invalid_keys:
            result.exceptions[index] = "conflicting_validity"
        elif group in group_ids:
            events.append((group_ids[group], point, index))
    if not events or not version_rows:
        return result
    schema = {"group": pl.UInt32, "as_of": pl.Int128}
    left_frame = pl.DataFrame(events, schema={**schema, "row": pl.UInt32}, orient="row").sort("as_of")
    right_frame = pl.DataFrame(version_rows, schema={**schema, "end": pl.Int128, "target": pl.UInt32}, orient="row").sort("as_of")
    matches = left_frame.join_asof(right_frame, on="as_of", by="group", strategy="backward", check_sortedness=False)
    for _, event, index, end, target in matches.iter_rows():
        if target is not None and (end is None or event < end):
            result.targets[index] = target
        elif target is not None:
            result.exceptions[index] = "outside_effective_period"
    return result


def resolve(left: Snapshot, right: Snapshot, link: Link, *, legacy_engine: bool = False) -> RelationshipResult:
    if getattr(link, "key_preparation", ()):
        if not compatible(left, right, link):
            return RelationshipResult([None] * len(left.records))
        lhs, rhs, native, checks = prepare(left, right, link)
        if any(checks.values()):
            return RelationshipResult([None] * len(left.records), key_preparation=checks)
        result = resolve(lhs, rhs, native, legacy_engine=legacy_engine)
        # The native effective resolver caches results. Keep its cached object unmodified.
        from dataclasses import replace
        return replace(result, key_preparation=checks)
    if link.method == "fuzzy":
        return fuzzy_match(left, right, link)
    if link.method == "effective":
        return effective_match(left, right, link, legacy_engine=legacy_engine)
    result = exact_composite(left, right, link)
    if link.supplement:
        from .entity_linkage import supplement

        return supplement(left, right, link, result, legacy_reserved_candidates=legacy_engine)
    return result


def measure(left: Snapshot, right: Snapshot, link: Link, result: RelationshipResult | None = None) -> dict:
    is_compatible = compatible(left, right, link)
    if result is None:
        result = resolve(left, right, link) if is_compatible else RelationshipResult([None] * len(left.records))
    return {**result.summary(), "id": relationship_id(link), "label": relationship_label(link),
            "left": link.left.model_dump(), "right": link.right.model_dump(),
            "definition": link.model_dump(mode="json", exclude={"reason"}), "types_match": is_compatible,
            "namespace_matches": None, "left_records": len(left.records),
            "resolution_digest": digest(result.targets)}
