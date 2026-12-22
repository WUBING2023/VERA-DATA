"""Columnar snapshots for complete, flat sources."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from .contracts import Link, Source, SourceField, SourceLimits
from .relationships import advanced, relationship_id
from .sources import SourceError, densely_numbered
from .store import Store


ROW = "__nexus_row"
ROW_GROUP = 65_536
PROFILE_COLUMNS_PER_BATCH = 8
ALIAS_PROOF_LIMIT = 8
DTYPE = {"text": pl.String, "integer": pl.Int64, "number": pl.Float64, "boolean": pl.Boolean}


@dataclass(frozen=True)
class TableSnapshot:
    source: str
    connector: str
    resource: str
    fields: dict[str, SourceField]
    path: Path
    record_count: int

    def scan(self) -> pl.LazyFrame:
        return pl.scan_parquet(self.path, glob=False, low_memory=True)


def field_type(dtype: pl.DataType) -> str | None:
    if dtype.base_type() in {pl.Date, pl.Datetime}:
        return "text"
    if dtype.is_integer():
        return "integer"
    if dtype.is_float():
        return "number"
    return {pl.String: "text", pl.Boolean: "boolean"}.get(dtype)


def open_table(source: Source, limits: SourceLimits) -> tuple[pl.LazyFrame, dict[str, SourceField]]:
    path = Path(source.location)
    if path.stat().st_size > limits.max_file_bytes:
        raise SourceError("文件超过单源字节上限。")
    options = source.columnar
    virtual = options.row_number
    if source.connector == "parquet":
        frame = pl.scan_parquet(path, glob=False, low_memory=True)
    else:
        overrides = {field.path[0]: DTYPE[field.type] for field in source.fields.values()
                     if field.path[0] != virtual}
        # Older Polars versions cache scans by default. From 1.39 onward
        # the cache is disabled and even an explicit False is deprecated.
        version = tuple(map(int, pl.__version__.split(".")[:2]))
        cache_options = {"cache": False} if version < (1, 39) else {}
        frame = pl.scan_csv(path, separator="\t" if source.connector == "tsv" else ",",
                            has_header=options.has_header, infer_schema=False, schema_overrides=overrides,
                            glob=False, low_memory=True, **cache_options)
    schema = frame.collect_schema()
    if len(schema) > limits.max_fields:
        raise SourceError("发现的源字段数超过单源上限。")
    if ROW in schema or virtual in schema:
        raise SourceError("源列名与列式接入的行号字段冲突。")
    fields = source.fields
    if not fields:
        fields = {}
        for index, (column, dtype) in enumerate(schema.items(), 1):
            kind = field_type(dtype)
            if kind is None:
                continue
            name = column if re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,63}", column) else f"field_{index}"
            while name in fields or name == virtual:
                name += "_"
            fields[name] = SourceField(path=(column,), type=kind)
        if virtual:
            fields[virtual] = SourceField(path=(virtual,), type="integer")
    if not fields:
        raise SourceError("源数据没有可画像的标量字段。")
    selection = [pl.col(ROW)]
    for name, field in fields.items():
        column = field.path[0]
        if virtual is not None and column == virtual and field.type == "integer":
            selection.append((pl.col(ROW).cast(pl.Int64) + 1).alias(name))
            continue
        actual = field_type(schema[column]) if column in schema else None
        if actual != field.type and (actual, field.type) != ("integer", "number"):
            raise SourceError(f"{source.id} 的列 {column} 缺失或物理类型与登记不符。")
        value = pl.col(column)
        if schema[column].base_type() in {pl.Date, pl.Datetime}:
            value = value.dt.to_string("iso:strict")
        selection.append(value.cast(DTYPE[field.type]).alias(name))
    return frame.head(limits.max_records + 1).with_row_index(ROW).select(selection), fields


def write_table(frame: pl.LazyFrame, path: Path) -> None:
    frame.sink_parquet(path, row_group_size=ROW_GROUP, maintain_order=True, engine="streaming")


def table_count(frame: pl.LazyFrame) -> int:
    return frame.select(pl.len()).collect(engine="streaming").item()


def freeze_table(store: Store, source: Source, limits: SourceLimits) -> tuple[str, TableSnapshot]:
    original = Path(source.location)
    try:
        before = original.stat()
        frame, fields = open_table(source, limits)
        with store.file_workspace() as scratch:
            temporary = Path(scratch) / "input.parquet"
            write_table(frame, temporary)
            count = table_count(pl.scan_parquet(temporary, glob=False))
            if count > limits.max_records:
                raise SourceError("源记录数超过单源上限。")
            after = original.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise SourceError("源文件在冻结过程中发生变化，请重新读取。")
            blob = store.put_file(temporary)
    except (OSError, pl.exceptions.PolarsError, TypeError, ValueError) as error:
        raise SourceError(f"{source.id} 读取失败（{type(error).__name__}）。") from None
    document = {"mode": "columnar", "source": source.id, "connector": source.connector,
                "resource": original.name, "row_count": count, "parquet": blob,
                "fields": {name: field.model_dump(mode="json") for name, field in fields.items()}}
    snapshot = TableSnapshot(source.id, source.connector, original.name, fields, store.file(blob), count)
    return store.put_snapshot_document(document), snapshot


def load_table(store: Store, key: str) -> TableSnapshot:
    doc = json.loads(store.snapshot_document(key))
    return TableSnapshot(doc["source"], doc["connector"], doc["resource"],
                         {name: SourceField.model_validate(field) for name, field in doc["fields"].items()},
                         store.file(doc["parquet"]), doc["row_count"])


def valid_value(value: pl.Expr, kind: str) -> pl.Expr:
    if kind == "text":
        return (value.str.strip_chars() != "").fill_null(False)
    if kind == "number":
        return value.is_finite().fill_null(False)
    return value.is_not_null()


def numbering_stats(values: pl.Expr, prefix: str) -> list[pl.Expr]:
    numbers = values.cast(pl.Int64, strict=False)
    return [numbers.count().alias(f"{prefix}:integer_count"), numbers.min().alias(f"{prefix}:minimum"),
            numbers.max().alias(f"{prefix}:maximum")]


def numbering_from(stats: dict, prefix: str, count: int, distinct: int) -> bool:
    return count == stats.get(f"{prefix}:integer_count") and densely_numbered(
        distinct, stats.get(f"{prefix}:minimum"), stats.get(f"{prefix}:maximum"),
    )


def profile_table(snapshot: TableSnapshot, *, sample_values: bool = False) -> dict:
    fields = {}
    frame = snapshot.scan()
    declared = list(snapshot.fields.items())
    for offset in range(0, len(declared), PROFILE_COLUMNS_PER_BATCH):
        batch = declared[offset : offset + PROFILE_COLUMNS_PER_BATCH]
        stats = []
        for name, field in batch:
            value = pl.col(name)
            valid = value.filter(valid_value(value, field.type))
            stats.extend([valid.len().alias(f"{name}:count"), valid.n_unique().alias(f"{name}:distinct")])
            if field.type in {"text", "integer"}:
                stats.extend(numbering_stats(valid, name))
            if sample_values:
                stats.append(valid.unique(maintain_order=True).head(4).implode().alias(f"{name}:examples"))
        totals = frame.select(stats).collect(engine="streaming").row(0, named=True)
        for name, field in batch:
            count = totals[f"{name}:count"]
            fields[name] = {**field.model_dump(mode="json"), "typed_records": count,
                            "missing_or_wrong_type": snapshot.record_count - count, "distinct": totals[f"{name}:distinct"]}
            if numbering_from(totals, name, count, totals[f"{name}:distinct"]):
                fields[name]["dense_numbering"] = True
            if sample_values:
                fields[name]["examples"] = [value[:50] if isinstance(value, str) else value
                                             for value in totals[f"{name}:examples"]]
    return {"source": snapshot.source, "connector": snapshot.connector,
            "record_count": snapshot.record_count, "fields": fields}


def single_key(snapshot: TableSnapshot, field: str) -> pl.LazyFrame:
    value = pl.col(field)
    return snapshot.scan().filter(valid_value(value, snapshot.fields[field].type)).select(value.alias("key"))


def measure_single(left: TableSnapshot, a: str, right: TableSnapshot, b: str, right_counts=None) -> dict:
    lf, rf = left.fields[a], right.fields[b]
    declared = bool(lf.namespace and rf.namespace)
    types_match = lf.type == rf.type and lf.type in {"text", "integer"}
    same_scope = lf.namespace == rf.namespace if declared else None
    matches = 0
    if types_match and same_scope is not False:
        matches = table_count(single_key(left, a).join(single_key(right, b), on="key", how="semi"))
    if right_counts is None:
        key = pl.col("key")
        stats = [pl.len().alias("count"), key.n_unique().alias("distinct")]
        if rf.type in {"text", "integer"}:
            stats.extend(numbering_stats(key, "key"))
        summary = single_key(right, b).select(stats).collect(engine="streaming").row(0, named=True)
        count, distinct = summary["count"], summary["distinct"]
        dense = numbering_from(summary, "key", count, distinct)
    else:
        count, distinct = right_counts["typed_records"], right_counts["distinct"]
        dense = bool(right_counts.get("dense_numbering"))
    different_meanings = bool(lf.semantic and rf.semantic and lf.semantic != rf.semantic)
    return {
        "id": f"{left.source}.{a}->{right.source}.{b}",
        "left": {"source": left.source, "field": a}, "right": {"source": right.source, "field": b},
        "left_namespace": lf.namespace, "right_namespace": rf.namespace, "namespace_matches": same_scope,
        "types_match": types_match, "matches": matches, "left_records": left.record_count,
        "right_key_count": count, "right_distinct": distinct, "right_duplicate_keys": count - distinct,
        **({"unverified_identifier_scope": True} if types_match and not declared and dense else {}),
        **({"conflicting_identifier_meanings": True} if types_match and not declared and different_meanings else {}),
    }


def association_evidence(snapshots: dict[str, TableSnapshot], profiles: list[dict], *, discover: bool = False) -> list[dict]:
    from .table_search import MAX_SINGLE_MEASUREMENTS, exact_search, nominate

    by_source = {item["source"]: item["fields"] for item in profiles}
    search = exact_search(snapshots)
    shape = sum(len(search.fields[left]) * len(search.fields[right]) for left, right in search.counts)
    if shape <= MAX_SINGLE_MEASUREMENTS:
        columns = [(source, name) for source, fields in search.fields.items() for name in fields]
        pairs = ((left, a, right, b) for left, a in columns for right, b in columns if left != right)
    else:
        pairs = nominate(snapshots, search, by_source)
    candidates = []
    for left, a, right, b in pairs:
        item = measure_single(snapshots[left], a, snapshots[right], b, by_source[right][b])
        if item["matches"] or item["namespace_matches"] is not None:
            candidates.append(item)
    if discover:
        from .table_discovery import discover_table_candidates

        candidates.extend(discover_table_candidates(snapshots, candidates))
    for item in candidates:
        if search.limited(item["left"]["source"], item["right"]["source"]):
            item["search_limited"] = True
    return candidates


def identical_keys(snapshot: TableSnapshot, a: str, b: str) -> bool:
    if a == b:
        return True
    kind = snapshot.fields[a].type
    if kind != snapshot.fields[b].type:
        return False
    lhs = pl.when(valid_value(pl.col(a), kind)).then(pl.col(a))
    rhs = pl.when(valid_value(pl.col(b), kind)).then(pl.col(b))
    return snapshot.scan().select(lhs.eq_missing(rhs).all()).collect(engine="streaming").item()


def eligible_alias(item: dict) -> bool:
    return ("definition" not in item and item["types_match"] and item["namespace_matches"] is not False
            and not item["right_duplicate_keys"] and item["matches"] > 0)


def prove_aliases(snapshots: dict[str, TableSnapshot], selected: dict, candidates: list[dict]) -> list[str]:
    if not eligible_alias(selected):
        return []
    a, b = selected["left"], selected["right"]
    rivals = [item for item in candidates if item["id"] != selected["id"] and eligible_alias(item)
              and item["matches"] == selected["matches"]
              and item["left"]["source"] == a["source"] and item["right"]["source"] == b["source"]]
    return [
        item["id"] for item in rivals[:ALIAS_PROOF_LIMIT]
        if identical_keys(snapshots[a["source"]], a["field"], item["left"]["field"])
        and identical_keys(snapshots[b["source"]], b["field"], item["right"]["field"])
    ]


def include_table_proposed(snapshots: dict[str, TableSnapshot], evidence: list[dict], links: list[Link]) -> list[dict]:
    from .table_relationships import measure_table
    from .table_search import exact_search

    search = exact_search(snapshots)
    known = {item["id"]: item for item in evidence}
    selected = []
    for link in links:
        if link.left.source == link.right.source:
            continue
        key = relationship_id(link)
        left, right = snapshots.get(link.left.source), snapshots.get(link.right.source)
        if left is None or right is None:
            continue
        if key not in known:
            if advanced(link):
                known[key] = measure_table(left, right, link)
            elif link.left.field in left.fields and link.right.field in right.fields:
                known[key] = measure_single(left, link.left.field, right, link.right.field)
        if key in known:
            if search.limited(left.source, right.source):
                known[key] = {**known[key], "search_limited": True}
            if not advanced(link):
                selected.append(key)
    for key in selected:
        aliases = prove_aliases(snapshots, known[key], list(known.values()))
        if aliases:
            known[key] = {**known[key], "equivalent_ids": aliases}
    return list(known.values())


def table_rows(path: Path):
    frame = pl.scan_parquet(path, glob=False, low_memory=True)
    for batch in frame.collect_batches(chunk_size=ROW_GROUP, engine="streaming"):
        yield from batch.iter_rows(named=True)
