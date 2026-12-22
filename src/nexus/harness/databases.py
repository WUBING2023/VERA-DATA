"""Local grants for ordinary tasks. Never give an LLM a connection or a filename."""
from contextlib import ExitStack, closing, contextmanager
import ctypes
import math
import os
from pathlib import Path
import sqlite3

from pydantic import Field

from ..algorithms.sql_checks import quote
from ..contracts import Contract, Name, Snapshot
from ..sources import DEFAULT_LIMITS, SourceError, discover_fields, postgres_value
from ..store import digest


def principal():
    if os.name == "nt":
        buffer = ctypes.create_unicode_buffer(1024)
        length = ctypes.c_ulong(len(buffer))
        if not ctypes.windll.advapi32.GetUserNameW(buffer, ctypes.byref(length)):
            raise ValueError("Cannot resolve local operator.")
        return buffer.value
    return "uid-" + str(os.getuid())


class Standard(Contract):
    source: Name
    field: Name
    reference: Name
    # With neither specified, the requester has selected a standard table
    # but not supplied any of its column roles. Resolve again on every use.
    key: Name | None = None
    value: Name | None = None
    # Example: a local code means different things in each plant.
    partition: dict[Name, Name] = Field(default_factory=dict, max_length=6)


class RuleStore(Contract):
    file: str
    reviewers: frozenset[str] = Field(default_factory=frozenset)
    standards: tuple[Standard, ...] = Field(default=(), max_length=64)


def path_below(root, relative, *, existing=True):
    root = Path(root).resolve(strict=True)
    if not relative or Path(relative).is_absolute() or Path(relative).drive or ":" in relative:
        raise ValueError("Use a relative local file.")
    path = (root / relative).resolve(strict=existing)
    if not path.is_relative_to(root) or path == root or (existing and not path.is_file()):
        raise ValueError("Outside workspace.")
    return path


@contextmanager
def readonly(path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=3)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, DEFAULT_LIMITS.max_file_bytes)
        db.execute("PRAGMA query_only = ON")
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("BEGIN")
        yield db


@contextmanager
def postgres_readonly(alias):
    """An administrator binds a logical name to a read-only service. No DSNs in user requests."""
    try:
        from psycopg import Error, connect
    except ImportError:
        raise SourceError("需要安装 connectors 扩展。") from None
    dsn = os.environ.get("NEXUS_PG_" + alias)
    if not dsn:
        raise SourceError("没有登记该只读 PostgreSQL 连接。")
    try:
        with connect(dsn, connect_timeout=5) as con:
            con.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            con.execute("SET LOCAL search_path = pg_catalog")
            con.execute("SET LOCAL statement_timeout = 10000")
            con.execute("SET LOCAL lock_timeout = 2000")
            yield con
    except Error:
        raise SourceError("读取授权表失败，请核对连接、列权限与数据库状态。") from None


def postgres_snapshot(db, schema, table, role, physical):
    """Project at source. Do not select ungranted columns, views, functions, or foreign tables."""
    from psycopg import sql
    if schema.casefold().startswith("pg_") or schema.casefold()=="information_schema":
        raise ValueError("System schemas are not permitted.")
    entries = db.execute(
        "SELECT a.attname,c.oid FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "JOIN pg_attribute a ON c.oid=a.attrelid WHERE n.nspname=%s AND c.relname=%s "
        "AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped AND a.attgenerated=''",
        (schema,table)).fetchall()
    if not set(physical.values()) <= {i[0] for i in entries}:
        raise ValueError("Unknown or nonphysical column.")
    stmt = sql.SQL("SELECT {} FROM ONLY {} LIMIT %s").format(
        sql.SQL(", ").join(sql.Identifier(c) for c in physical.values()),sql.Identifier(schema,table))
    env = db.info
    fingerprint = digest([env.host,env.port,env.dbname,schema,table,entries[0][1]])
    with db.cursor(name="nexus_authorized_batch") as cursor:
        cursor.itersize=128
        cursor.execute(stmt,(DEFAULT_LIMITS.max_records+1,))
        return _typed_rows(cursor,role,physical,"postgresql",fingerprint)


def sqlite_snapshot(db, table, role, physical):
    types = {row[1]: row[2] for row in db.execute("PRAGMA main.table_list")}
    if types.get(table) != "table" or table.casefold().startswith("sqlite_"):
        raise ValueError("Only physical application tables are supported.")
    cols = {row[1]: row for row in db.execute("SELECT * FROM pragma_table_xinfo(?)", (table,))}
    if any(k not in cols or cols[k][6] != 0 for k in physical.values()):
        raise ValueError("Missing column or generated expression.")
    names = ", ".join(map(quote, physical.values()))
    query = f"SELECT {names} FROM main.{quote(table)} LIMIT ?"
    return _typed_rows(db.execute(query,(DEFAULT_LIMITS.max_records+1,)),role,physical,"sqlite",table)


def _typed_rows(cursor, role, physical, connector, resource):
    rows, size = [], 0
    for record in cursor:
        record = [postgres_value(x) for x in record]
        if len(rows) == DEFAULT_LIMITS.max_records:
            raise ValueError("Row limit exceeded, select a smaller authorized table.")
        if any((x is not None and type(x) not in (bool,str,int,float))
               or (isinstance(x, float) and not math.isfinite(x)) for x in record):
            raise ValueError("Unsupported blob or nonfinite value.")
        size += sum(len(x.encode("utf8")) if isinstance(x, str) else 8 for x in record)
        if size > DEFAULT_LIMITS.max_file_bytes:
            raise ValueError("Projection too large.")
        rows.append({"data": dict(zip(physical, record, strict=True))})
    if not rows:
        raise ValueError("An empty input needs an explicit schema.")
    return Snapshot(source=role, connector=connector, resource=resource, records=rows,
                    fields=discover_fields(rows))


def load_tables(workspace, root):
    if not workspace.writable.keys() <= workspace.sources.keys():
        raise ValueError("Unknown writable table.")
    if len({k.casefold() for k in workspace.sources}) < len(workspace.sources):
        raise ValueError("Ambiguous table aliases.")
    tables = {}
    with ExitStack() as stack:
        readers = {}
        for name, item in workspace.sources.items():
            path = ("pg",item.service) if item.service else path_below(root, item.file)
            if item.table and path not in readers:
                readers[path] = stack.enter_context(postgres_readonly(item.service) if item.service
                                                   else readonly(path))
            if (len({k.casefold() for k in item.columns}) != len(item.columns)
                    or name.casefold().startswith(("nx_", "sqlite_", "pg_", "duckdb_"))):
                raise ValueError("Ambiguous or reserved alias.")
            table = item.load(root, name, reader=readers.get(path))
            if item.primary:
                if not set(item.primary) <= set(table.fields) or len(set(item.primary)) != len(item.primary):
                    raise ValueError("Unknown primary column.")
                keys = [tuple(str(r["data"][c]) if r["data"][c] is not None else "" for c in item.primary)
                        for r in table.records]
                if (any(not v.strip() for key in keys for v in key) or len(keys) != len(set(keys))):
                    raise ValueError("Declared primary key contradicted by source rows.")
            tables[name] = table
        if workspace.rulebook:
            if not workspace.organization or not workspace.purpose:
                raise ValueError("Organization and purpose are required to reuse rules.")
            store = path_below(root, workspace.rulebook.file, existing=False)
            if store.suffix.lower() not in {".sqlite", ".sqlite3", ".db"} or not store.parent.is_dir():
                raise ValueError("Choose a separate local SQLite rule store.")
            if store.exists() and any(store.samefile(path_below(root, cfg.file))
                                      for cfg in workspace.sources.values() if cfg.file):
                raise ValueError("The rule store must be separate from inputs.")
            seen = set()
            for spec in workspace.rulebook.standards:
                if (spec.source == spec.reference or (spec.source, spec.field) in seen
                        or spec.source not in tables or spec.reference not in tables
                        or spec.field not in tables[spec.source].fields
                        or (spec.key is None)!=(spec.value is None)
                        or (spec.key is None and spec.partition)
                        or spec.key and not {spec.key, spec.value, *spec.partition.values()} <= set(tables[spec.reference].fields)
                        or not set(spec.partition) <= set(tables[spec.source].fields)
                        or spec.reference in workspace.writable or spec.field in spec.partition
                        or spec.key is not None and spec.key == spec.value):
                    raise ValueError("Ambiguous, writable or missing reference dictionary.")
                seen.add((spec.source, spec.field))
    return tables
