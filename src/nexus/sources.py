import json
import math
import re
import sqlite3
from collections import Counter
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
import polars as pl

from .contracts import Snapshot, Source, SourceField, SourceLimits


DEFAULT_LIMITS = SourceLimits()
MAX_RECORDS = DEFAULT_LIMITS.max_records


class SourceError(Exception):
    pass


def at_path(value: object, path: tuple[str, ...]) -> object:
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def observed_type(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return "text"
    if type(value) is bool:
        return "boolean"
    if type(value) is int and -(2**63) <= value < 2**63:
        return "integer"
    if type(value) is float and math.isfinite(value):
        return "number"
    return None


def densely_numbered(distinct: int, minimum: int | None, maximum: int | None) -> bool:
    """A compact numbering domain can align even when the two systems describe different entities."""
    return distinct >= 2 and minimum is not None and maximum is not None and (maximum - minimum + 1) * 5 <= distinct * 6


def observed_numbering(values) -> bool:
    integers = []
    for value in values:
        if type(value) is int:
            integers.append(value)
        elif isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]{1,19}", value):
            integer = int(value)
            if not -(2**63) <= integer < 2**63:
                return False
            integers.append(integer)
        else:
            return False
    return densely_numbered(len(integers), min(integers, default=None), max(integers, default=None))


def discover_fields(records: list[dict], max_fields: int = DEFAULT_LIMITS.max_fields) -> dict[str, SourceField]:
    observed: dict[tuple[str, ...], Counter] = {}

    def walk(record: dict, prefix: tuple[str, ...] = ()):
        for name, value in record.items():
            path = (*prefix, name)
            if isinstance(value, dict) and len(path) < 8:
                walk(value, path)
            elif value is None or observed_type(value) is not None:
                counts = observed.setdefault(path, Counter())
                kind = observed_type(value)
                if kind:
                    counts[kind] += 1
                if len(observed) > max_fields:
                    raise SourceError("发现的源字段数超过单源上限。")

    for record in records:
        walk(record["data"])
    discovered = {}
    for index, (path, counts) in enumerate(sorted(observed.items()), start=1):
        name = "__".join(path)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name) or name in discovered:
            name = f"field_{index}"
            while name in discovered:
                name += "_"
        if counts.keys() == {"integer", "number"}:
            kind = "number"
        else:
            kind = counts.most_common(1)[0][0] if counts else "text"
        discovered[name] = SourceField(path=path, type=kind)
    if not discovered:
        raise SourceError("源批次没有可画像的标量字段。")
    return discovered


def postgres_value(value):
    if isinstance(value, (date, datetime, time, UUID, Decimal)):
        return value.isoformat() if isinstance(value, (date, time)) else str(value)
    if isinstance(value, dict):
        return {key: postgres_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [postgres_value(item) for item in value]
    return value


def read_postgres(source: Source, limits: SourceLimits) -> tuple[str, list[dict]]:
    if source.table is None:
        raise SourceError("PostgreSQL 连接器需要指定表。")
    try:
        from psycopg import Error, connect, sql
        from psycopg.rows import dict_row
    except ImportError:
        raise SourceError("PostgreSQL 连接器需要安装 connectors 依赖。") from None
    table = sql.Identifier(source.database_schema, source.table)
    select = sql.SQL("SELECT * FROM {}").format(table)
    if source.order_by:
        select += sql.SQL(" ORDER BY {}").format(sql.SQL(", ").join(map(sql.Identifier, source.order_by)))
    select += sql.SQL(" LIMIT %s")
    try:
        with connect(source.location, connect_timeout=5, row_factory=dict_row) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            records = connection.execute(select, (limits.max_records + 1,)).fetchall()
    except Error as error:
        raise SourceError(f"{source.id} 的 PostgreSQL 读取失败（{type(error).__name__}）。") from None
    rows = [{"ref": f"row:{i}", "data": postgres_value(record)} for i, record in enumerate(records)]
    return f"{source.database_schema}.{source.table}", rows


def read_file(source: Source, limits: SourceLimits) -> tuple[str, list[dict]]:
    path = Path(source.location)
    if path.stat().st_size > limits.max_file_bytes:
        raise SourceError("文件超过单源字节上限。")
    if source.connector == "parquet":
        data = pl.read_parquet(path, n_rows=limits.max_records + 1).to_dicts()
    elif source.connector == "ndjson":
        data = []
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if line.strip():
                    data.append(json.loads(line))
                if len(data) > limits.max_records:
                    break
        if any(not isinstance(item, dict) for item in data):
            raise SourceError("NDJSON 的每条记录须为 JSON 对象。")
    else:
        separator = "\t" if source.connector == "tsv" else ","
        data = pl.read_csv(path, separator=separator, infer_schema=False, n_rows=limits.max_records + 1).to_dicts()
    return path.name, [{"ref": f"row:{i}", "data": postgres_value(row)} for i, row in enumerate(data)]


def read_source(source: Source, limits: SourceLimits = DEFAULT_LIMITS) -> Snapshot:
    try:
        if source.connector == "sqlite":
            resource = source.table
            if resource is None:
                raise SourceError("SQLite 连接器需要指定表。")
            uri = Path(source.location).resolve(strict=True).as_uri() + "?mode=ro"
            db = sqlite3.connect(uri, uri=True, timeout=5)
            try:
                # The identifier is a deployment-configured, validated Name.
                cursor = db.execute(
                    f'SELECT _rowid_, * FROM "{resource}" ORDER BY _rowid_ LIMIT ?', (limits.max_records + 1,)
                )
                columns = [column[0] for column in cursor.description[1:]]
                rows = [
                    {"ref": f"rowid:{row[0]}", "data": dict(zip(columns, row[1:], strict=True))}
                    for row in cursor
                ]
            finally:
                db.close()
        elif source.connector == "postgresql":
            resource, rows = read_postgres(source, limits)
        elif source.connector == "http-json":
            resource = ".".join(source.records_path) or "$"
            body = bytearray()
            with httpx.stream("GET", source.location, timeout=12, follow_redirects=False, trust_env=False) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > limits.max_http_bytes:
                        raise SourceError("HTTP 合成批次超过读取上限。")
                    body.extend(chunk)
            records = at_path(json.loads(body), source.records_path)
            if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
                raise SourceError("HTTP 返回的记录路径须指向对象数组。")
            rows = [{"ref": f"item:{i}", "data": row} for i, row in enumerate(records)]
        else:
            resource, rows = read_file(source, limits)
        if len(rows) > limits.max_records:
            raise SourceError("源记录数超过单源上限。")
        fields = source.fields or discover_fields(rows, limits.max_fields)
        snapshot = Snapshot(source=source.id, connector=source.connector, resource=resource, fields=fields, records=rows)
        # Fail early if the connector returned values outside the JSON snapshot format.
        json.dumps(snapshot.model_dump(mode="json"), allow_nan=False)
        return snapshot
    except (OSError, sqlite3.Error, httpx.HTTPError, pl.exceptions.PolarsError, TypeError, ValueError) as error:
        raise SourceError(f"{source.id} 读取失败（{type(error).__name__}）。") from None


def typed(value: object, kind: str) -> bool:
    actual = observed_type(value)
    return actual == kind or kind == "number" and actual == "integer"


def series_for(snapshot: Snapshot, name: str) -> pl.Series:
    field = snapshot.fields[name]
    values = (at_path(row["data"], field.path) for row in snapshot.records)
    dtype = {"text": pl.String, "integer": pl.Int64, "number": pl.Float64, "boolean": pl.Boolean}[field.type]
    return pl.Series(name, [value if typed(value, field.type) else None for value in values], dtype=dtype)


def profile(snapshot: Snapshot, *, sample_values: bool = False) -> dict:
    fields = {}
    for name, field in snapshot.fields.items():
        values = series_for(snapshot, name).drop_nulls()
        fields[name] = {
            **field.model_dump(mode="json"),
            "typed_records": len(values),
            "missing_or_wrong_type": len(snapshot.records) - len(values),
            "distinct": values.n_unique(),
        }
        if sample_values:
            exemplars = values.unique(maintain_order=True).head(4).to_list()
            fields[name]["examples"] = [value[:50] if isinstance(value, str) else value for value in exemplars]
    return {"source": snapshot.source, "connector": snapshot.connector,
            "record_count": len(snapshot.records), "fields": fields}


def record_value(record: dict, field: SourceField) -> object:
    return at_path(record["data"], field.path)
