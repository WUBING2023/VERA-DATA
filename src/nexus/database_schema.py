"""Inspect registered databases using their read-only metadata interfaces."""

import math
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .contracts import Source, SourceField
from .sources import SourceError
from .store import digest


NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
SCALAR_TYPES = {"text", "integer", "number", "boolean"}
TOKEN = re.compile(
    r"""--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|"(?:""|[^"])*"|`(?:``|[^`])*`|\[[^\]]*\]|
        [A-Za-z_][\w$]*|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|>=|<=|!=|<>|[^\s]""",
    re.VERBOSE | re.DOTALL,
)


@dataclass(frozen=True)
class DatabaseTable:
    id: str
    table: str
    source: Source | None
    schema: dict


def _logical_id(database: str, schema: str, table: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_-]", "_", f"{database}_{table}")
    if not name or not name[0].isascii() or not name[0].isalpha():
        name = f"source_{name}"
    return f"{name[:50]}_{digest([database, schema, table])[:12]}"


def _column_alias(column: str, taken: set[str]) -> str:
    if NAME.fullmatch(column) and column not in taken:
        return column
    safe = f"field_{digest(column)[:16]}"
    while safe in taken:
        safe += "_x"
    return safe


def _sqlite_kind(declaration: str) -> str | None:
    upper = declaration.upper()
    if "INT" in upper:
        return "integer"
    if any(name in upper for name in ("CHAR", "CLOB", "TEXT")):
        return "text"
    if not upper or "BLOB" in upper or upper == "ANY":
        return None
    if any(name in upper for name in ("REAL", "FLOA", "DOUB", "NUMERIC", "DECIMAL")):
        return "number"
    return None


def _postgres_kind(name: str) -> str | None:
    if name in {"int2", "int4", "int8", "oid"}:
        return "integer"
    if name in {"float4", "float8"}:
        return "number"
    if name == "bool":
        return "boolean"
    if name in {"text", "varchar", "bpchar", "name", "uuid", "date", "time", "timetz",
                "timestamp", "timestamptz", "numeric", "money", "citext"}:
        return "text"
    return None


def _comment(value) -> str | None:
    return value[:600] if isinstance(value, str) and value.strip() else None


def _tokens(sql: str) -> list[str]:
    return [part for part in TOKEN.findall(sql) if not part.startswith(("--", "/*"))]


def _checks(sql: str) -> list[list[str]]:
    """Extract balanced CHECK expressions without evaluating or returning SQL."""
    tokens = _tokens(sql)
    result = []
    for index, token in enumerate(tokens):
        if token.upper() != "CHECK" or tokens[index + 1:index + 2] != ["("]:
            continue
        depth = 1
        for end in range(index + 2, len(tokens)):
            if tokens[end] == "(":
                depth += 1
            elif tokens[end] == ")":
                depth -= 1
            if depth == 0:
                result.append(tokens[index + 2:end])
                break
    return result


def _identifier_token(token: str) -> str | None:
    if token.startswith(('"', "`", "[")):
        quote = token[0]
        return token[1:-1].replace(quote * 2, quote)
    return token if re.fullmatch(r"[A-Za-z_][\w$]*", token) else None


def _numeric_bound(tokens: list[str], fields: dict[str, dict]) -> None:
    expression = tokens
    while expression[:1] == ["("] and expression[-1:] == [")"]:
        expression = expression[1:-1]
    if len(expression) not in {3, 4} or expression[1] not in {">=", "<="}:
        return
    name = _identifier_token(expression[0])
    column = fields.get(name)
    if column is None or column.get("type") not in {"integer", "number"}:
        return
    number = "".join(expression[2:])
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", number):
        return
    try:
        if re.fullmatch(r"[+-]?\d+", number):
            bound = int(number)
            if not -(2**63) <= bound < 2**63:
                return
        else:
            bound = float(number)
    except (OverflowError, ValueError):
        return
    if not math.isfinite(bound):
        return
    key = "minimum" if expression[1] == ">=" else "maximum"
    incoming = column.get(key, bound)
    column[key] = max(incoming, bound) if key == "minimum" else min(incoming, bound)


def _checked_metadata(expressions: list[list[str]], fields: dict[str, dict]) -> list[dict]:
    names = {name.casefold(): name for name in fields}
    result = []
    for expression in expressions:
        identifiers = {_identifier_token(token) for token in expression}
        references = sorted({names[name.casefold()] for name in identifiers
                             if name is not None and name.casefold() in names})
        result.append({"digest": digest(expression), "fields": references})
        _numeric_bound(expression, fields)
    return sorted(result, key=lambda item: item["digest"])


@contextmanager
def _sqlite(location: str):
    try:
        uri = Path(location).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA trusted_schema = OFF")
            connection.execute("BEGIN")
            yield connection
    except (OSError, TypeError, ValueError, sqlite3.Error) as error:
        raise SourceError(f"SQLite schema inspection failed ({type(error).__name__}).") from None


def _sqlite_tables(db, *, limit: int, table: str | None = None) -> list[dict]:
    sql = """
        SELECT p.name, p.wr, p.strict, s.sql, p.ncol
        FROM pragma_table_list p JOIN main.sqlite_schema s ON s.name = p.name
        WHERE p.schema = 'main' AND p.type = 'table' AND s.type = 'table' AND p.name NOT GLOB 'sqlite_*'
    """
    params = []
    if table is not None:
        sql += " AND p.name = ? COLLATE NOCASE"
        params.append(table)
    return [dict(item) for item in db.execute(sql + " ORDER BY p.name LIMIT ?", (*params, limit))]


def _sqlite_unique_keys(db, table: str) -> tuple[list[list[str]], bool]:
    keys, primary_has_index = [], False
    for index in db.execute("""
        SELECT name, origin, partial, "unique" FROM pragma_index_list(?, 'main') ORDER BY name
    """, (table,)):
        primary_has_index |= index["origin"] == "pk"
        if index["partial"] or not index["unique"]:
            continue
        columns = db.execute("""
            SELECT name, cid FROM pragma_index_xinfo(?, 'main') WHERE key = 1 ORDER BY seqno
        """, (index["name"],)).fetchall()
        if columns and all(column["cid"] >= 0 and column["name"] is not None for column in columns):
            keys.append([column["name"] for column in columns])
    return keys, primary_has_index


def _sqlite_foreign_keys(db, table: str) -> list[dict]:
    groups = {}
    rows = db.execute("""
        SELECT id, seq, "table", "from", "to", on_update, on_delete
        FROM pragma_foreign_key_list(?, 'main') ORDER BY id, seq
    """, (table,))
    for row in rows:
        item = groups.setdefault(row["id"], {
            "target_table": row["table"], "target_schema": "main", "fields": [],
            "target_fields": [], "on_update": row["on_update"], "on_delete": row["on_delete"],
        })
        item["fields"].append(row["from"])
        item["target_fields"].append(row["to"])
    for item in groups.values():
        if all(name is None for name in item["target_fields"]):
            implicit = [row["name"] for row in db.execute("""
                SELECT name FROM pragma_table_xinfo(?, 'main') WHERE pk > 0 ORDER BY pk
            """, (item["target_table"],))]
            if len(implicit) == len(item["fields"]):
                item["target_fields"] = implicit
    return list(groups.values())


def _sqlite_schema(db, info: dict, max_fields: int) -> dict:
    table = info["name"]
    if info["ncol"] > max_fields:
        return _unavailable("sqlite", "main", table, "field_limit_exceeded")
    columns = db.execute("""
        SELECT name, type, "notnull", dflt_value, pk, hidden
        FROM pragma_table_xinfo(?, 'main') ORDER BY cid LIMIT ?
    """, (table, max_fields + 1)).fetchall()
    primary = sorted((item["pk"], item["name"]) for item in columns if item["pk"])
    unique_keys, primary_has_index = _sqlite_unique_keys(db, table)
    fields = {}
    for item in columns:
        identity = bool(item["pk"] and len(primary) == 1 and item["type"].upper() == "INTEGER"
                        and not primary_has_index)
        not_null = bool(item["notnull"] or identity or item["pk"] and (info["wr"] or info["strict"]))
        column = {"path": [item["name"]], "type": _sqlite_kind(item["type"]),
                  "declared_type": item["type"], "nullable": not not_null,
                  "primary_key": bool(item["pk"]), "rowid_alias": identity}
        if item["dflt_value"] is not None:
            column["default_digest"] = digest(item["dflt_value"])
        if item["hidden"]:
            column["generated"] = item["hidden"] in {2, 3}
        fields[item["name"]] = column
    schema = {
        "connector": "sqlite", "database_schema": "main", "table": table, "fields": fields,
        "primary_key": [name for _, name in primary], "unique_keys": unique_keys,
        "foreign_keys": _sqlite_foreign_keys(db, table),
        "checks": _checked_metadata(_checks(info["sql"] or ""), fields),
        "strict": bool(info["strict"]), "without_rowid": bool(info["wr"]), "available": True,
    }
    if info["wr"] or any(name.casefold() == "_rowid_" for name in fields):
        schema["unavailable_reason"] = "stable_rowid_unavailable"
    return schema


_FK_ACTION = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}


@contextmanager
def _postgres(location: str):
    try:
        from psycopg import Error, connect
        from psycopg.rows import dict_row
    except ImportError:
        raise SourceError("PostgreSQL schema inspection requires the connectors extra.") from None
    try:
        with connect(location, connect_timeout=5, row_factory=dict_row) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute("SET LOCAL search_path TO pg_catalog")
            db.execute("SET LOCAL statement_timeout = '5000ms'")
            yield db
    except Error as error:
        raise SourceError(f"PostgreSQL schema inspection failed ({type(error).__name__}).") from None


def _postgres_tables(db, schema: str, *, limit: int, table: str | None = None) -> list[dict]:
    return db.execute("""
        SELECT c.oid, c.relname AS name, pg_catalog.obj_description(c.oid, 'pg_class') AS description
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind IN ('r', 'p')
          AND (%s::text IS NULL OR c.relname = %s)
          AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
        ORDER BY c.relname LIMIT %s
    """, (schema, table, table, limit)).fetchall()


def _postgres_schema(db, scope: str, info: dict, max_fields: int) -> dict:
    table, oid = info["name"], info["oid"]
    columns = db.execute("""
        SELECT a.attnum, a.attname, t.typname, pg_catalog.format_type(a.atttypid, a.atttypmod) AS declaration,
               a.attnotnull, a.atthasdef, a.attgenerated, t.typnotnull,
               pg_catalog.col_description(a.attrelid, a.attnum) AS description
        FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
        WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum LIMIT %s
    """, (oid, max_fields + 1)).fetchall()
    if len(columns) > max_fields:
        return _unavailable("postgresql", scope, table, "field_limit_exceeded")
    fields = {}
    positions = {column["attnum"]: column["attname"] for column in columns}
    for column in columns:
        name = column["attname"]
        data = {"path": [name], "type": _postgres_kind(column["typname"]), "declared_type": column["declaration"],
                "nullable": not (column["attnotnull"] or column["typnotnull"]),
                "has_default": column["atthasdef"], "generated": bool(column["attgenerated"])}
        if (description := _comment(column["description"])) is not None:
            data["description"] = description
        fields[name] = data

    primary, foreign_keys, checks = [], [], []
    constraints = db.execute("""
        SELECT c.contype, c.conkey, c.convalidated, c.confupdtype, c.confdeltype,
               c.condeferrable,
               CASE WHEN c.contype = 'c' THEN pg_catalog.pg_get_constraintdef(c.oid) END AS expression,
               rn.nspname AS target_schema, r.relname AS target_table,
               ARRAY(SELECT a.attname::text FROM pg_catalog.unnest(c.confkey) WITH ORDINALITY k(num, position)
                 JOIN pg_catalog.pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.num
                 ORDER BY k.position) AS target_fields
        FROM pg_catalog.pg_constraint c
        LEFT JOIN pg_catalog.pg_class r ON r.oid = c.confrelid
        LEFT JOIN pg_catalog.pg_namespace rn ON rn.oid = r.relnamespace
        WHERE c.conrelid = %s AND c.contype IN ('p', 'f', 'c')
        ORDER BY c.conname
    """, (oid,))
    for row in constraints:
        columns = [positions[number] for number in row["conkey"] or [] if number in positions]
        if row["contype"] == "p":
            primary = columns
        elif row["contype"] == "c":
            for item in _checked_metadata(_checks(row["expression"] or ""), fields):
                checks.append({**item, "fields": columns or item["fields"], "validated": row["convalidated"]})
        elif columns and len(columns) == len(row["target_fields"]):
            foreign_keys.append({
                "fields": columns, "target_fields": row["target_fields"], "target_schema": row["target_schema"],
                "target_table": row["target_table"], "validated": row["convalidated"],
                "deferrable": row["condeferrable"],
                "on_update": _FK_ACTION.get(row["confupdtype"], row["confupdtype"]),
                "on_delete": _FK_ACTION.get(row["confdeltype"], row["confdeltype"]),
            })

    unique_keys = [row["columns"] for row in db.execute("""
        SELECT ARRAY(SELECT a.attname::text
                     FROM pg_catalog.unnest(i.indkey::smallint[]) WITH ORDINALITY k(num, position)
                     JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.num
                     WHERE k.position <= i.indnkeyatts ORDER BY k.position) AS columns
        FROM pg_catalog.pg_index i WHERE i.indrelid = %s AND i.indisunique AND i.indisvalid
                   AND i.indpred IS NULL AND i.indexprs IS NULL
    """, (oid,))]
    for name in primary:
        fields[name]["primary_key"] = True
    result = {"connector": "postgresql", "database_schema": scope, "table": table, "fields": fields,
              "primary_key": primary, "unique_keys": unique_keys, "foreign_keys": foreign_keys,
              "checks": sorted(checks, key=lambda item: item["digest"]), "available": True}
    if (description := _comment(info["description"])) is not None:
        result["description"] = description
    return result


def _unavailable(connector: str, scope: str, table: str, reason: str) -> dict:
    return {"connector": connector, "database_schema": scope, "table": table, "fields": {},
            "available": False, "unavailable_reason": reason}


def _inspect(connector: str, location: str, scope: str, limit: int, max_fields: int, table: str | None = None):
    if not 1 <= limit <= 1_025 or not 1 <= max_fields <= 4_096:
        raise ValueError("Invalid schema inspection limits.")
    if connector == "sqlite":
        with _sqlite(location) as db:
            records = _sqlite_tables(db, limit=limit, table=table)
            return [_sqlite_schema(db, row, max_fields) for row in records]
    if connector == "postgresql":
        with _postgres(location) as db:
            records = _postgres_tables(db, scope, limit=limit, table=table)
            return [_postgres_schema(db, scope, row, max_fields) for row in records]
    raise ValueError("Database discovery supports SQLite and PostgreSQL.")


def _field_annotation(field: SourceField) -> dict:
    result = {"path": list(field.path), "type": field.type}
    for name in ("description", "semantic", "namespace", "codes", "currency_field"):
        if value := getattr(field, name):
            result[name] = value
    return result


def _aliases(schema: dict, configured: dict[str, SourceField]) -> tuple[dict, dict[str, str]]:
    native = schema["fields"]
    by_path = defaultdict(list)
    for alias, field in configured.items():
        if field.path[0] in native:
            by_path[field.path[0]].append((alias, field))
    taken = set(configured) | {name for name in native if NAME.fullmatch(name) and name not in configured}
    raw_to_alias, fields = {}, {}
    for name, physical in native.items():
        declarations = by_path[name]
        direct = [(alias, field) for alias, field in declarations if len(field.path) == 1]
        if not direct:
            reserved = taken - {name} if name not in configured else taken
            alias = _column_alias(name, reserved)
            taken.add(alias)
            direct = [(alias, None)]
        raw_to_alias[name] = direct[0][0]
        for alias, field in direct:
            fields[alias] = {**physical, **(_field_annotation(field) if field is not None else {})}
        for alias, field in declarations:
            if len(field.path) > 1:
                fields[alias] = _field_annotation(field)
    return fields, raw_to_alias


def _with_aliases(
    schema: dict, configured: dict[str, SourceField],
    targets: dict[tuple[str, str], tuple[str, dict[str, str]]],
) -> dict:
    fields, aliases = _aliases(schema, configured)
    result = {**schema, "fields": fields}
    if not schema["available"]:
        return result
    result["primary_key"] = [aliases[name] for name in schema["primary_key"]]
    unique = {tuple(aliases[name] for name in key) for key in schema["unique_keys"] if key}
    if result["primary_key"]:
        unique.add(tuple(result["primary_key"]))
    result["unique_keys"] = sorted([list(key) for key in unique])
    result["checks"] = [{**item, "fields": [aliases[name] for name in item["fields"]]}
                        for item in schema["checks"]]
    foreign_keys = []
    for item in schema["foreign_keys"]:
        adjusted = {**item, "fields": [aliases[name] for name in item["fields"]]}
        target = targets.get((item["target_schema"], item["target_table"]))
        if target is None and schema["connector"] == "sqlite":
            target = targets.get((item["target_schema"], item["target_table"].casefold()))
        if target is not None:
            target_id, target_aliases = target
            adjusted["target_source"] = target_id
            adjusted["target_fields"] = [target_aliases.get(name, name) for name in item["target_fields"]]
        foreign_keys.append(adjusted)
    result["foreign_keys"] = sorted(foreign_keys, key=digest)
    for key in result["unique_keys"]:
        if len(key) == 1:
            fields[key[0]]["unique"] = True
    return result


def _fold_sqlite_targets(targets: dict, connector: str) -> None:
    if connector == "sqlite":
        targets.update({(scope, table.casefold()): value for (scope, table), value in targets.items()})


def _source_from_schema(id: str, location: str, schema: dict) -> Source | None:
    if not schema["available"] or "unavailable_reason" in schema:
        return None
    if not NAME.fullmatch(schema["table"]) or not NAME.fullmatch(schema["database_schema"]):
        schema["unavailable_reason"] = "identifier_outside_existing_connector_contract"
        return None
    typed = {
        alias: SourceField(path=tuple(field["path"]), type=field["type"], description=field.get("description"))
        for alias, field in schema["fields"].items() if field["type"] in SCALAR_TYPES
    }
    if len(typed) != len(schema["fields"]):
        typed = {}
    order_by = tuple(schema["fields"][name]["path"][0] for name in schema["primary_key"])
    if any(not NAME.fullmatch(name) for name in order_by):
        order_by = ()
    return Source(id=id, connector=schema["connector"], location=location, table=schema["table"],
                  database_schema=schema["database_schema"], order_by=order_by, fields=typed)


def discover_database(
    database: str, connector: str, location: str, database_schema: str = "public",
    *, max_tables: int = 64, max_fields: int = 96,
) -> list[DatabaseTable]:
    """Discover table metadata and return validated registrations for executable tables."""
    if not isinstance(database, str) or not re.fullmatch(NAME, database):
        raise ValueError("Invalid registered database name.")
    if not 1 <= max_tables <= 1_024:
        raise ValueError("Invalid database table limit.")
    schemas = _inspect(connector, location, database_schema, max_tables + 1, max_fields)
    if len(schemas) > max_tables:
        raise SourceError("Database table count exceeds the configured discovery limit.")
    targets = {
        (item["database_schema"], item["table"]):
        (_logical_id(database, item["database_schema"], item["table"]), _aliases(item, {})[1])
        for item in schemas
    }
    _fold_sqlite_targets(targets, connector)
    tables = []
    for native in schemas:
        source_id = targets[native["database_schema"], native["table"]][0]
        schema = _with_aliases(native, {}, targets)
        tables.append(DatabaseTable(source_id, native["table"], _source_from_schema(source_id, location, schema), schema))
    return tables


def schema_for_source(
    source: Source, snapshot=None, *, max_fields: int = 96, related_sources: Sequence[Source] = (),
) -> dict:
    """Return stable schema metadata in the same field namespace as a frozen snapshot."""
    fields = snapshot.fields if snapshot is not None else source.fields
    if source.connector not in {"sqlite", "postgresql"}:
        return {"connector": source.connector, "available": True,
                "fields": {name: _field_annotation(field) for name, field in fields.items()}}
    scope = "main" if source.connector == "sqlite" else source.database_schema
    if source.table is None:
        raise ValueError("A registered table source must specify its table.")
    records = _inspect(source.connector, source.location, scope, 1, max_fields, source.table)
    if not records:
        return _unavailable(source.connector, scope, source.table, "table_missing_or_not_visible")
    source_refs = {item.id: item for item in [source, *related_sources]}
    same_database = [item for item in source_refs.values() if item.connector == source.connector
                     and item.location == source.location and item.table is not None]
    def identity(item):
        return (scope, item.table.casefold()) if source.connector == "sqlite" else (item.database_schema, item.table)

    counts = Counter(identity(item) for item in same_database)
    targets = {}
    for item in same_database:
        address = identity(item)
        if counts[address] == 1:
            target_fields = fields if item.id == source.id else item.fields
            targets[address] = (item.id, {field.path[0]: alias for alias, field in target_fields.items()
                                          if len(field.path) == 1})
    return _with_aliases(records[0], fields, targets)
