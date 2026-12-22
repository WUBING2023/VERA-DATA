"""Full-table relationship measurement and resolution for frozen columnar sources."""

from array import array
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from sys import byteorder

import polars as pl
from rapidfuzz import fuzz

from .contracts import Link
from .relationships import (
    FUZZY_COMPARISON_LIMIT, FUZZY_MIN_MARGIN, FUZZY_MIN_SCORE, compatible,
    field_pairs, normalized_name, relationship_id, relationship_label, time_parts as parse_time_parts,
)
from .table_io import ROW, ROW_GROUP, TableSnapshot, valid_value


TARGET = "__relation_target"
FAILURE = "__relation_failure"
SCORE = "__relation_score"
MARGIN = "__relation_margin"
NAME = "__relation_name"
CHOICE = "__relation_choice"
MODE = "__relation_mode"
POINT = "__relation_point"
END = "__relation_end"
VALID = "__relation_valid"
CONFLICT = "__relation_conflict"
NULL_ROW = 2**32 - 1


@dataclass
class TableResolution:
    rows: pl.LazyFrame
    right_key_count: int = 0
    right_distinct: int = 0
    right_duplicate_keys: int = 0
    invalid_right_rows: int = 0
    conflicting_groups: int = 0
    comparison_limit: bool = False


def absent(left: TableSnapshot) -> pl.LazyFrame:
    return left.scan().select(ROW, pl.lit(None, dtype=pl.UInt32).alias(TARGET),
                              pl.lit(None, dtype=pl.String).alias(FAILURE))


def keys(snapshot: TableSnapshot, columns: tuple[str, ...], *extra: pl.Expr, row: str = ROW) -> pl.LazyFrame:
    projected = [
        pl.when(valid_value(pl.col(name), snapshot.fields[name].type)).then(pl.col(name)).alias(f"k{i}")
        for i, name in enumerate(columns)
    ]
    return snapshot.scan().select(pl.col(ROW).alias(row), *projected, *extra)


def paired_keys(left: TableSnapshot, right: TableSnapshot, link: Link, left_extra=(), right_extra=()):
    pairs = field_pairs(link)
    left_columns = tuple(pair[0] for pair in pairs)
    right_columns = tuple(pair[1] for pair in pairs)
    groups = [f"k{i}" for i in range(len(pairs))]
    if not groups:
        groups = ["k0"]
        constant = pl.lit(0, dtype=pl.UInt8).alias("k0")
        left_extra = (*left_extra, constant)
        right_extra = (*right_extra, constant)
    return (keys(left, left_columns, *left_extra),
            keys(right, right_columns, *right_extra, row=TARGET), groups)


def exact_table(left: TableSnapshot, right: TableSnapshot, link: Link) -> TableResolution:
    incoming, index, groups = paired_keys(left, right, link)
    index = index.drop_nulls(groups)
    count, distinct = index.select(pl.len(), pl.struct(groups).n_unique()).collect(engine="streaming").row(0)
    if count != distinct:
        return TableResolution(absent(left), count, distinct, count - distinct)
    invalid = pl.any_horizontal(pl.col(name).is_null() for name in groups)
    rows = incoming.join(index, on=groups, how="left", maintain_order="left").select(
        ROW, TARGET, pl.when(invalid).then(pl.lit("invalid_relationship_key")).alias(FAILURE),
    )
    return TableResolution(rows, count, distinct)


def fuzzy_table(left: TableSnapshot, right: TableSnapshot, link: Link) -> TableResolution:
    incoming, index, groups = paired_keys(
        left, right, link,
        (pl.col(link.left.field).map_elements(normalized_name, return_dtype=pl.String).replace("", None).alias(NAME),),
        (pl.col(link.right.field).map_elements(normalized_name, return_dtype=pl.String).replace("", None).alias(CHOICE),),
    )
    name_key = [*groups, NAME]
    queries = incoming.drop_nulls(name_key).select(name_key).unique()
    index = index.drop_nulls([*groups, CHOICE])
    right_counts = index.group_by(groups).len(name="right_count")
    comparisons = (
        queries.group_by(groups).len(name="left_count")
        .join(right_counts, on=groups)
        .select((pl.col("left_count").cast(pl.UInt64) * pl.col("right_count")).sum())
        .collect(engine="streaming").item()
    )
    count, distinct = index.select(pl.len(), pl.struct([*groups, CHOICE]).n_unique()).collect(engine="streaming").row(0)
    if comparisons > FUZZY_COMPARISON_LIMIT:
        return TableResolution(absent(left), count, distinct, comparison_limit=True)

    candidates = queries.join(index, on=groups).with_columns(
        pl.struct(NAME, CHOICE).map_elements(
            lambda pair: fuzz.ratio(pair[NAME], pair[CHOICE]), return_dtype=pl.Float64,
        ).alias(SCORE)
    ).filter(pl.col(SCORE) >= FUZZY_MIN_SCORE - FUZZY_MIN_MARGIN)
    top = candidates.group_by(name_key).agg(
        pl.col(TARGET).sort_by([pl.col(SCORE), pl.col(TARGET)], descending=[True, False]).first(),
        pl.col(SCORE).sort(descending=True).head(2).alias("scores"),
    ).with_columns(
        pl.col("scores").list.first().alias(SCORE),
        (pl.col("scores").list.first() - pl.col("scores").list.get(1, null_on_oob=True)).alias(MARGIN),
    ).select(*name_key, TARGET, SCORE, MARGIN)
    joined = incoming.join(top, on=name_key, how="left", maintain_order="left")
    invalid = pl.any_horizontal(pl.col(name).is_null() for name in name_key)
    reason = (
        pl.when(invalid).then(pl.lit("invalid_relationship_key"))
        .when(pl.col(SCORE).is_null() | (pl.col(SCORE) < FUZZY_MIN_SCORE)).then(pl.lit("fuzzy_below_threshold"))
        .when(pl.col(MARGIN) < FUZZY_MIN_MARGIN).then(pl.lit("ambiguous_relationship"))
    )
    rows = joined.with_columns(reason.alias(FAILURE)).select(
        ROW, pl.when(pl.col(FAILURE).is_null()).then(pl.col(TARGET)).alias(TARGET), FAILURE,
        pl.col(SCORE).round(4), pl.col(MARGIN).round(4),
    )
    return TableResolution(rows, count, distinct)


@lru_cache(maxsize=16384)
def time_parts(raw: str) -> dict:
    value = parse_time_parts(raw)
    if value is None:
        return {"mode": "", "value": 0, "nanos": 0}
    mode, point, nanos = value
    return {"mode": mode, "value": point, "nanos": nanos}


def timestamp(value: pl.Expr) -> pl.Expr:
    return value.map_elements(time_parts, return_dtype=pl.Struct({"mode": pl.String, "value": pl.Int64, "nanos": pl.Int64}))


def time_order(column: str) -> pl.Expr:
    point = pl.col(column).struct
    return pl.when(point.field("mode") != "").then(point.field("value").cast(pl.Int128) * 1000 + point.field("nanos"))


def effective_table(left: TableSnapshot, right: TableSnapshot, link: Link) -> TableResolution:
    left_time = timestamp(pl.col(link.left.field)).alias("time")
    start_time = timestamp(pl.col(link.right.field)).alias("time")
    end_raw = pl.col(link.valid_to) if link.valid_to is not None else pl.lit(None, dtype=pl.String)
    end_time = timestamp(end_raw).alias("end")
    incoming, history, groups = paired_keys(
        left, right, link, (left_time,), (start_time, end_time, end_raw.is_null().alias("open_end")),
    )
    group_valid = pl.all_horizontal(pl.col(name).is_not_null() for name in groups)
    mode = pl.col("time").struct.field("mode").replace("", None)
    point = time_order("time")
    end = time_order("end")
    compatible_end = (pl.col("end").struct.field("mode") == mode) & (end > point)
    history = history.with_columns(
        mode.alias(MODE), point.alias(POINT), end.alias(END),
        (group_valid & point.is_not_null() & (pl.col("open_end") | compatible_end)).fill_null(False).alias(VALID),
    )
    valid = history.filter(pl.col(VALID))
    count, distinct = valid.select(pl.len(), pl.struct([*groups, MODE, POINT]).n_unique()).collect(engine="streaming").row(0)

    next_start = pl.col(POINT).shift(-1).over([*groups, MODE], order_by=POINT)
    repeated = next_start == pl.col(POINT)
    bad_interval = repeated
    if link.valid_to is not None:
        bad_interval = repeated | (next_start.is_not_null() & (pl.col(END).is_null() | (pl.col(END) > next_start)))
    overlaps = valid.with_columns(bad_interval.fill_null(False).alias("bad_interval")).group_by(groups).agg(
        ((pl.col(MODE).n_unique() > 1) | pl.col("bad_interval").any()).alias(CONFLICT),
    ).filter(pl.col(CONFLICT)).select(groups)
    invalid = history.filter(~pl.col(VALID) & group_valid).select(groups)
    conflicts = pl.concat([overlaps, invalid]).unique()
    conflicting_groups = conflicts.select(pl.len()).collect(engine="streaming").item()

    index = valid.join(conflicts, on=groups, how="anti").select(*groups, MODE, POINT, END, TARGET).sort(POINT)
    queries = incoming.with_columns(mode.alias(MODE), point.alias(POINT)).drop("time").join(
        conflicts.with_columns(pl.lit(True).alias(CONFLICT)), on=groups, how="left", maintain_order="left",
    ).sort(POINT)
    joined = queries.join_asof(index, on=POINT, by=[*groups, MODE], strategy="backward", check_sortedness=False)
    reason = (
        pl.when(~group_valid | pl.col(POINT).is_null()).then(pl.lit("invalid_relationship_time"))
        .when(pl.col(CONFLICT)).then(pl.lit("conflicting_validity"))
        .when(pl.col(TARGET).is_not_null() & (pl.col(POINT) >= pl.col(END))).then(pl.lit("outside_effective_period"))
    )
    rows = joined.with_columns(reason.alias(FAILURE)).select(
        ROW, pl.when(pl.col(FAILURE).is_null()).then(pl.col(TARGET)).alias(TARGET), FAILURE,
    ).sort(ROW)
    return TableResolution(rows, count, distinct, invalid_right_rows=right.record_count - count,
                           conflicting_groups=conflicting_groups)


def resolve_table(left: TableSnapshot, right: TableSnapshot, link: Link) -> TableResolution:
    if link.method == "fuzzy":
        return fuzzy_table(left, right, link)
    if link.method == "effective":
        return effective_table(left, right, link)
    return exact_table(left, right, link)


def measure_table(left: TableSnapshot, right: TableSnapshot, link: Link) -> dict:
    valid = not link.supplement and compatible(left, right, link)
    result = resolve_table(left, right, link) if valid else TableResolution(absent(left))
    matches = nonidentical = 0
    exceptions = Counter()
    mapping_hash = sha256()
    for batch in result.rows.collect_batches(chunk_size=ROW_GROUP, engine="streaming"):
        targets = batch[TARGET]
        matches += len(targets) - targets.null_count()
        exceptions.update(batch[FAILURE].drop_nulls())
        if SCORE in batch:
            nonidentical += batch.filter(pl.col(TARGET).is_not_null() & (pl.col(SCORE) < 100)).height
        packed = array("I", targets.cast(pl.UInt32).fill_null(NULL_ROW))
        if byteorder == "big":
            packed.byteswap()
        mapping_hash.update(packed)
    return {
        "id": relationship_id(link), "label": relationship_label(link), "definition": link.model_dump(mode="json", exclude={"reason"}),
        "left": link.left.model_dump(), "right": link.right.model_dump(), "types_match": valid, "namespace_matches": None,
        "left_records": left.record_count, "matches": matches, "right_key_count": result.right_key_count,
        "right_distinct": result.right_distinct, "right_duplicate_keys": result.right_duplicate_keys,
        "invalid_right_rows": result.invalid_right_rows, "conflicting_groups": result.conflicting_groups,
        "comparison_limit": result.comparison_limit, "exceptions_by_reason": dict(exceptions),
        "nonidentical_text_matches": nonidentical, "resolution_digest": mapping_hash.hexdigest(),
    }
