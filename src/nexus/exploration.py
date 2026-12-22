"""Bounded reads of an authorized data version for the workbench."""

import csv
import math
import re
from datetime import date
from decimal import Decimal, localcontext
from io import StringIO
from typing import Annotated, Literal
from uuid import UUID

import polars as pl
from fastapi import Depends, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse

from .table_execution import lineage_entry


Aggregation = Literal["count", "sum", "mean"]
Bucket = Literal["value", "day"]
MAX_SAFE_INTEGER = 2**53 - 1
NUMERIC = {"integer", "number", "decimal"}
DTYPE = {"integer": pl.Int64, "number": pl.Float64, "boolean": pl.Boolean, "text": pl.String, "decimal": pl.String}
CSV_FORMULA = re.compile(r"^\s*[=+\-@]|^[\t\r\n]")
PRIVATE = {"Cache-Control": "private, no-store"}
ROOT = "/v1/datasets/{dataset}/versions/{version}/explore"
PageSize = Annotated[int, Query(ge=1, le=100)]
GroupLimit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=2**53 - 1)]


def wire(value):
    if type(value) is int and abs(value) > MAX_SAFE_INTEGER:
        return str(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if type(value) is float and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: wire(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [wire(item) for item in value]
    return value


def collect(frame: pl.LazyFrame) -> pl.DataFrame:
    return frame.collect(engine="streaming")


def field_type(bundle: dict, name: str) -> str:
    for item in bundle["dictionary"]["fields"]:
        if item["id"] == name:
            return item["type"]
    raise HTTPException(422, "字段不在当前版本的数据字典中。")


def data_frame(store, bundle: dict) -> pl.LazyFrame:
    if bundle.get("files"):
        return pl.scan_parquet(store.file(bundle["files"]["data"]), glob=False, low_memory=True)
    schema = {field["id"]: DTYPE[field["type"]] for field in bundle["dictionary"]["fields"]}
    return pl.from_dicts(bundle["data"], schema=schema).lazy()


def typed_filter(value: str, kind: str):
    try:
        if kind == "integer":
            if not re.fullmatch(r"[+-]?\d{1,19}", value):
                raise ValueError
            number = int(value)
            if not -(2**63) <= number < 2**63:
                raise ValueError
            return number
        if kind == "number":
            number = float(value)
            if not math.isfinite(number):
                raise ValueError
            return number
        if kind == "boolean":
            if value not in {"true", "false"}:
                raise ValueError
            return value == "true"
    except (OverflowError, ValueError):
        raise HTTPException(422, "筛选值与字段类型不一致。") from None
    return value


def by_day(value: pl.Expr) -> pl.Expr:
    return value.str.slice(0, 10)


def chart_bucket(frame: pl.LazyFrame, dimension: str, kind: str) -> Bucket:
    if kind != "text":
        return "value"
    value = pl.col(dimension)
    day_pattern = r"^\d{4}-\d{2}-\d{2}($|[T ])"
    valid_day = value.str.contains(day_pattern) & by_day(value).str.to_date(format="%Y-%m-%d", strict=False).is_not_null()
    stats = collect(frame.select(value.count().alias("present"), valid_day.all().alias("all_days"))).row(0)
    return "day" if stats[0] and stats[1] else "value"


def chart_average(total, count: int):
    if not count:
        return None
    if isinstance(total, (Decimal, int)):
        with localcontext() as context:
            context.prec = 38
            return Decimal(total) / Decimal(count)
    return total / count


def chart_value(row: dict, aggregation: Aggregation):
    if aggregation == "count":
        return row["records"]
    if aggregation == "sum":
        return row["sum"] if row["present"] else None
    return chart_average(row["sum"], row["present"])


def chart_key(value) -> str | None:
    if value is None:
        return None
    return str(value).lower() if isinstance(value, bool) else str(value)


def summarize(frame: pl.LazyFrame, bundle: dict, dimension: str, measure: str | None,
              aggregation: Aggregation, limit: int) -> dict:
    kind = field_type(bundle, dimension)
    bucket = chart_bucket(frame, dimension, kind)
    category = by_day(pl.col(dimension)) if bucket == "day" else pl.col(dimension)
    columns = [pl.len().alias("records")]
    if aggregation != "count":
        if not measure or field_type(bundle, measure) not in NUMERIC:
            raise HTTPException(422, "选择用于求和或平均的数值字段。")
        numeric = pl.col(measure).cast({"integer": pl.Int128, "number": pl.Float64,
                                        "decimal": pl.Decimal(38, 2)}[field_type(bundle, measure)])
        columns += [numeric.count().alias("present"), numeric.sum().alias("sum")]

    selected = frame.group_by(category.alias("key")).agg(columns)
    if bucket == "day":
        selected = selected.sort("key", descending=True, nulls_last=True).head(limit).sort("key", nulls_last=True)
    else:
        ranking = pl.col("records")
        if aggregation != "count":
            ranking = pl.when(pl.col("present") > 0).then(pl.col("sum"))
            if aggregation == "mean":
                ranking = ranking.cast(pl.Float64) / pl.col("present")
        selected = selected.sort([ranking, pl.col("key")], descending=[True, False], nulls_last=True).head(limit)

    counts = collect(frame.select(category.n_unique().alias("group_count"), *columns)).row(0, named=True)
    rows = collect(selected).to_dicts()
    groups = []
    for row in rows:
        key = chart_key(row["key"])
        label = "（空值）" if key is None else key
        if key is not None and (label == "（空值）" or label.startswith("文本 · ")):
            label = "文本 · " + label
        groups.append({"key": key, "name": label, "records": row["records"], "value": chart_value(row, aggregation)})

    return {"dimension": dimension, "measure": measure if aggregation != "count" else None,
            "aggregation": aggregation, "bucket": bucket, "total_rows": counts["records"],
            "group_count": counts["group_count"], "value": chart_value(counts, aggregation), "groups": groups}


def default_dimension(bundle: dict) -> str:
    dictionary = bundle["dictionary"]
    fields = dictionary["fields"]
    dimensions = [item for item in fields if item["id"] != dictionary["primary_key"]]
    date_field = next((item for item in dimensions if item["type"] == "text" and re.search(
        r"(?:^|[_\s-])(date|day|time|datetime)(?:$|[_\s-])|日期|时间", item["id"] + " " + item["semantic"], re.I)), None)
    category = next((item for item in dimensions if not item["id"].endswith(("_id", "_key")) and (
        item["type"] in {"text", "boolean"} or item["id"].endswith("_code"))), None)
    return (date_field or category or (dimensions or fields)[0])["id"]


class RowFilter:
    def __init__(self, filter_field: str | None = None, filter_value: str | None = None,
                 filter_null: bool = False, filter_bucket: Bucket = "value"):
        self.field = filter_field
        self.value = filter_value
        self.null = filter_null
        self.bucket = filter_bucket
        if not self.field:
            if self.value is not None or self.null or self.bucket != "value":
                raise HTTPException(422, "筛选需要指定字段。")
        elif self.null == (self.value is not None):
            raise HTTPException(422, "筛选需要且只能指定一项值或空值。")

    def apply(self, frame: pl.LazyFrame, bundle: dict) -> pl.LazyFrame:
        if self.field is None:
            return frame
        kind = field_type(bundle, self.field)
        value = pl.col(self.field)
        if self.bucket == "day":
            if kind != "text":
                raise HTTPException(422, "按日筛选仅适用于日期文本。")
            value = by_day(value)
            if not self.null:
                try:
                    if date.fromisoformat(self.value).isoformat() != self.value:
                        raise ValueError
                except ValueError:
                    raise HTTPException(422, "日期筛选值应采用 YYYY-MM-DD。") from None
        predicate = value.is_null() if self.null else value == pl.lit(typed_filter(self.value, kind))
        return frame.filter(predicate)


def read_page(frame: pl.LazyFrame, bundle: dict, offset: int, size: int, filters: RowFilter) -> dict:
    filtered = filters.apply(frame, bundle)
    total = collect(filtered.select(pl.len())).item()
    rows = collect(filtered.slice(offset, size)).to_dicts() if offset < total else []
    return {"offset": offset, "limit": size, "total": total, "rows": rows}


def read_lineage(store, bundle: dict, raw_key: str) -> dict:
    primary = bundle["dictionary"]["primary_key"]
    key = typed_filter(raw_key, field_type(bundle, primary))
    lineage = bundle["lineage"]
    if bundle.get("files"):
        path = store.file(bundle["files"]["lineage"])
        frame = pl.scan_parquet(path, glob=False, low_memory=True)
        rows = collect(frame.filter(pl.col(primary) == pl.lit(key)).head(1)).to_dicts()
        if rows:
            return lineage_entry(rows[0], bundle)
    else:
        for row in lineage["rows"]:
            if row["output_key"] == key:
                return row
    raise HTTPException(404, "当前版本中找不到该记录的血缘。")


def csv_chunks(frame: pl.LazyFrame, fields: list[dict]):
    stream = StringIO()
    writer = csv.writer(stream)
    writer.writerow([field["id"] for field in fields])
    yield "\ufeff" + stream.getvalue()
    text_fields = [index for index, field in enumerate(fields) if field["type"] not in NUMERIC]
    selected = frame.select(field["id"] for field in fields)
    for batch in selected.collect_batches(chunk_size=4096, engine="streaming"):
        stream.seek(0)
        stream.truncate()
        for row in batch.iter_rows():
            cells = list(row)
            for index in text_fields:
                value = cells[index]
                if type(value) is bool:
                    cells[index] = str(value).lower()
                elif isinstance(value, str) and CSV_FORMULA.search(value):
                    cells[index] = "'" + value
            writer.writerow(cells)
        yield stream.getvalue()


def install_exploration(app, store, identity_dependency, allowed_version) -> None:
    identity = Depends(identity_dependency)

    def read(dataset, version, purpose, actor, action):
        run = allowed_version(dataset, version, purpose, actor, action)
        store.audit(run["id"], {"actor": actor.name, "action": action, "result": "allowed",
                                "version": str(version), "purpose_ref": purpose})
        return run

    @app.get(ROOT)
    def overview(dataset: str, version: UUID, purpose_ref: str, actor=identity,
                 limit: PageSize = 10, groups: GroupLimit = 100):
        run = read(dataset, version, purpose_ref, actor, "explore_read")
        bundle = run["bundle"]
        frame = data_frame(store, bundle)
        value = {"dictionary": bundle["dictionary"], "field_lineage": bundle["lineage"]["columns"],
                 "quality": {key: bundle["quality"][key] for key in
                             ("passed", "accepted", "filtered", "quarantined", "duplicates_removed", "recheck")
                             if key in bundle["quality"]},
                 "manifest": {**run["version"], "purpose_ref": purpose_ref, "input_snapshots": run["inputs"]},
                 "summary": summarize(frame, bundle, default_dimension(bundle), None, "count", groups),
                 "page": read_page(frame, bundle, 0, limit, RowFilter())}
        return JSONResponse(wire(value), headers=PRIVATE)

    @app.get(ROOT + "/summary")
    def summary(dataset: str, version: UUID, purpose_ref: str, dimension: str, actor=identity,
                aggregation: Aggregation = "count", measure: str | None = None, limit: GroupLimit = 100):
        run = read(dataset, version, purpose_ref, actor, "explore_summary")
        bundle = run["bundle"]
        value = summarize(data_frame(store, bundle), bundle, dimension, measure, aggregation, limit)
        return JSONResponse(wire(value), headers=PRIVATE)

    @app.get(ROOT + "/rows")
    def rows(dataset: str, version: UUID, purpose_ref: str, actor=identity, offset: Offset = 0,
             limit: PageSize = 10, filters: RowFilter = Depends()):
        run = read(dataset, version, purpose_ref, actor, "explore_rows")
        bundle = run["bundle"]
        return JSONResponse(wire(read_page(data_frame(store, bundle), bundle, offset, limit, filters)), headers=PRIVATE)

    @app.get(ROOT + "/lineage")
    def lineage(dataset: str, version: UUID, purpose_ref: str, key: str, actor=identity):
        run = read(dataset, version, purpose_ref, actor, "explore_lineage")
        return JSONResponse(wire(read_lineage(store, run["bundle"], key)), headers=PRIVATE)

    @app.get(ROOT + "/csv")
    def export(dataset: str, version: UUID, purpose_ref: str, actor=identity, filters: RowFilter = Depends()):
        run = read(dataset, version, purpose_ref, actor, "explore_csv")
        bundle = run["bundle"]
        name = bundle["dictionary"]["standard_ref"].split("@")[0]
        frame = filters.apply(data_frame(store, bundle), bundle)
        headers = {**PRIVATE, "Content-Disposition": f'attachment; filename="{name}.csv"'}
        return StreamingResponse(csv_chunks(frame, bundle["dictionary"]["fields"]), media_type="text/csv", headers=headers)
