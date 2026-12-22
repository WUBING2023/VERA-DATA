"""Join authorized dataset versions using certified identifier namespaces at a stable root grain."""

from collections import defaultdict
from contextlib import closing
from decimal import Decimal

from .autonomy_planning import document
from .store import canonical, digest


SQL_TYPES = {"text": "VARCHAR", "integer": "BIGINT", "boolean": "BOOLEAN"}
SHADOW_LIMIT = 6_000
OPS = {"eq": "=", "ne": "<>", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}


class UnusedExistence(ValueError):
    def __init__(self, field):
        super().__init__("多条子记录生成的布尔字段未用于筛选、聚合或输出。")
        self.field = field


def identifier_fields(base):
    fields = {field["id"]: field for field in base["bundle"]["dictionary"]["fields"]}
    root = base["approved_plan"]["root"]
    certified = base["optimization"].get("accepted", {})
    result = {}
    for item in base["approved_plan"]["mappings"]:
        if item["op"] != "copy" or item.get("params") or len(item["inputs"]) != 1:
            continue
        ref, = item["inputs"]
        if ref["source"] != root or f"variable:{root}.{ref['field']}" not in certified:
            continue
        shape = base["autonomy_schemas"].get(root, {}).get("fields", {}).get(ref["field"], {})
        field = fields.get(item["target"], {})
        if shape.get("namespace") and field.get("type") in {"text", "integer"}:
            result[item["target"]] = shape["namespace"], field["type"]
    return result


def offered_joins(bases):
    bindings = {item["id"]: identifier_fields(item) for item in bases}
    offers = []
    for anchor, left in bindings.items():
        for lookup, right in bindings.items():
            if lookup == anchor:
                continue
            offers.extend({"root": anchor, "base_version": lookup, "anchor": lhs, "lookup": rhs, "namespace": scope[0]}
                          for lhs, scope in left.items() for rhs, identity in right.items() if scope == identity)
    return offers


def needed_fields(selection):
    fields = {item.field for item in selection.filters}
    if selection.aggregate:
        fields.update(selection.aggregate.group_by)
        fields.update(item.field for item in selection.aggregate.measures if item.field)
    else:
        fields.update(selection.fields)
    return fields


def quoted(label):
    return '"' + label.replace('"', '""') + '"'


def allowed_comparison(row, condition):
    actual = row[condition.field]
    return type(actual) is type(condition.value) and actual == condition.value


def merged_sources(source, base, partners, selection):
    """Expand dimensions or reduce children to one Boolean per root. Retain every contributing row reference."""
    from .dataset_composition import merge_origins

    required = needed_fields(selection)
    root_keys = identifier_fields(base)
    paths = [(row, origin, (index,)) for index, (row, origin) in enumerate(source.rows)]
    plans = []
    for proposed, (version, archive) in zip(selection.federation, partners, strict=True):
        right = identifier_fields(version)
        if proposed.anchor not in root_keys or root_keys[proposed.anchor] != right.get(proposed.lookup):
            raise ValueError("跨基座关联需要同一已认证标识命名空间和物理类型。")
        for key, sha in version["inputs"].items():
            if key in source.snapshots and source.snapshots[key] != sha:
                raise ValueError("跨基座来源使用了同一原始资料的冲突快照。")
        source.snapshots.update(version["inputs"])
        fields = {field["id"]: field for field in archive["dictionary"]["fields"]}
        columns = {column["target"]: column for column in archive["lineage"]["columns"]}
        right_rows = archive["data"]
        refs = archive["lineage"]["rows"]
        by_key = defaultdict(list)
        for index, row in enumerate(right_rows):
            value = row[proposed.lookup]
            if value is not None:
                by_key[value].append(index)
        comparison = proposed.exists
        if comparison:
            field = fields.get(comparison.field)
            if (comparison.output in source.fields or not field
                    or field["type"] not in SQL_TYPES
                    or {"text": str, "integer": int, "boolean": bool}[field["type"]] is not type(comparison.value)
                    or (field["values"] and comparison.value not in field["values"])):
                raise ValueError("多条子记录需要一个有界、已认证的布尔条件和唯一输出。")
            if field["nullable"]:
                raise ValueError("空子记录状态需要明确口径后才能进入统计。")
            if comparison.output not in required:
                raise UnusedExistence(comparison.output)
            refs_used = [*source.columns[proposed.anchor]["inputs"], *columns[proposed.lookup]["inputs"],
                         *columns[comparison.field]["inputs"]]
            source.columns[comparison.output] = {"target": comparison.output, "operator": "any_equals",
                "source": refs_used[0]["source"], "field": refs_used[0]["field"], "inputs": refs_used}
            source.fields[comparison.output] = {"id": comparison.output, "type": "boolean", "description": comparison.output,
                "semantic": comparison.output, "operator": "any_equals", "nullable": False, "unit": None, "values": [],
                "minimum": None, "maximum": None}
            source.kinds[comparison.output] = "boolean"
            added = ()
        else:
            if any(len(indices) != 1 for indices in by_key.values()):
                raise ValueError("直接关联会放大行数。请明确选取唯一维度或聚合子记录。")
            overlap = (required & fields.keys() & source.fields.keys()) - {proposed.lookup}
            if overlap:
                raise ValueError("不同基座中存在重复使用的字段名，须确认字段来源。")
            added = tuple(sorted(required & fields.keys() - source.fields.keys()))
            if not added:
                raise ValueError("所选基础版本没有提供当前任务需要的字段。")
            source.fields.update({key: fields[key] for key in added})
            source.columns.update({key: columns[key] for key in added})
            source.kinds.update({item["name"]: item["kind"] for item in version["assessment"]["targets"] if item["name"] in added})
        updated = []
        for row, origin, ids in paths:
            matches = tuple(by_key.get(row[proposed.anchor], ()))
            if not matches:
                raise ValueError("有主记录缺少已授权对应记录。需明确缺失值和统计分母。")
            result = ({comparison.output: any(allowed_comparison(right_rows[idx], comparison) for idx in matches)}
                      if comparison else {key: right_rows[matches[0]][key] for key in added})
            joined = merge_origins([origin, *(refs[idx]["inputs"] for idx in matches)])
            updated.append(({**row, **result}, joined, (*ids, matches)))
        paths = updated
        source.relationships.extend(item for item in version["approved_plan"]["associations"]
                                    if item["use_for_delivery"] and item not in source.relationships)
        plans.append((proposed, fields, right_rows, added, refs))
    return paths, plans


def compare_federation(main, selection, paths, plans, expects):
    """Build a second join, reductions, filters and aggregates directly on the authorized frozen base rows."""
    try:
        import duckdb
        from sqlglot import parse_one
    except ImportError:
        raise ValueError("跨基座执行需要已安装的独立 DuckDB 校验器。") from None
    if sum(len(plan[2]) for plan in plans) + len(main["data"]) > SHADOW_LIMIT:
        raise ValueError("本次超过可独立核验的跨基座行数。")
    joins, values, args = [], [], []
    needed = needed_fields(selection)
    root_fields = {field["id"]: field for field in main["dictionary"]["fields"]}
    root_cols = (needed & root_fields.keys()) | {plan[0].anchor for plan in plans}
    values.extend(f"t0.{quoted(key)} AS {quoted(key)}" for key in sorted(needed & root_fields.keys()))
    ids = ["t0._position"]

    def load(connection, name, rows, fields, used):
        names = sorted(used)
        if any(fields[key]["type"] not in SQL_TYPES for key in names):
            raise ValueError("跨基座独立校验目前支持文本、整数和布尔字段。")
        schema = ", ".join(f"{quoted(key)} {SQL_TYPES[fields[key]['type']]}" for key in names)
        connection.execute(f"CREATE TABLE {name} (_position INTEGER, {schema})")
        if rows:
            slots = ",".join("?" for _ in range(len(names) + 1))
            connection.executemany(f"INSERT INTO {name} VALUES ({slots})",
                                   [(index, *(row[key] for key in names)) for index, row in enumerate(rows)])

    with closing(duckdb.connect(":memory:", config={"enable_external_access": False,
                 "autoload_known_extensions": False, "autoinstall_known_extensions": False, "threads": 1,
                 "memory_limit": "256MB"})) as connection:
        load(connection, "t0", main["data"], root_fields, root_cols)
        for index, (choice, fields, rows, added, _) in enumerate(plans, 1):
            table, alias = f"t{index}", f"j{index}"
            column = quoted(choice.lookup)
            match = choice.exists
            load(connection, table, rows, fields, {choice.lookup, *added, *([match.field] if match else [])})
            if match:
                right = (f"(SELECT {column}, list(_position ORDER BY _position) AS refs, "
                         f"coalesce(bool_or({quoted(match.field)} = ?), FALSE) AS has_match FROM {table} GROUP BY {column})")
                args.append(match.value)
                values.append(f"{alias}.has_match AS {quoted(match.output)}")
                ids.append(f"{alias}.refs")
            else:
                right = table
                values.extend(f"{alias}.{quoted(key)} AS {quoted(key)}" for key in added)
                ids.append(f"list_value({alias}._position)")
            joins.append(f" INNER JOIN {right} {alias} ON t0.{quoted(choice.anchor)} = {alias}.{column}")
        path_cols = [f"_path_{index}" for index in range(len(ids))]
        projection = ", ".join([*(f"{sql} AS {alias}" for sql, alias in zip(ids, path_cols, strict=True)), *values])
        query = f"SELECT {projection} FROM t0{''.join(joins)}"
        audited = parse_one(query, read="duckdb").sql(dialect="duckdb")
        rows = connection.execute(audited, args).fetchall()
        seen = [(row[0], *(tuple(item) for item in row[1:len(ids)])) for row in rows]
        if sorted(seen) != sorted(item[2] for item in paths):
            raise ValueError("跨基座影子执行发现来源行对不一致。")
        predicates = " AND ".join(f"{quoted(item.field)} {OPS[item.op]} ?" for item in selection.filters)
        filtered = f"SELECT * FROM ({audited}) AS matched" + (f" WHERE {predicates}" if predicates else "")
        params = [*args, *(item.value for item in selection.filters)]
        selected = ", ".join(quoted(key) for key in selection.fields)
        if selection.aggregate:
            axes = ", ".join(quoted(key) for key in selection.aggregate.group_by)
            metrics = []
            for item in selection.aggregate.measures:
                expr = "count(*)" if item.op == "count" else (
                    f"sum({quoted(item.field)})" if item.op == "sum" else f"count_if({quoted(item.field)})")
                if item.op == "ratio_true":
                    expr = f"CAST(round({expr}::DOUBLE / count(*), 6) AS DECIMAL(12,6))"
                metrics.append(f"{expr} AS {quoted(item.name)}")
            grouped = f"SELECT {axes}, {', '.join(metrics)}, list(_path_0 ORDER BY _path_0) AS _members FROM ({filtered}) q GROUP BY {axes}"
            sql = f"SELECT {selected}, _members FROM ({grouped}) AS grouped_result"
        else:
            sql = f"SELECT {selected}, list_value(_path_0) FROM ({filtered}) q"
        actual = connection.execute(parse_one(sql, read="duckdb").sql(dialect="duckdb"), params).fetchall()
    actual_values = [dict(zip(selection.fields, (format(v, ".6f") if isinstance(v, Decimal) else v for v in row[:-1]),
                              strict=True)) for row in actual]
    expected_values = [{name: row[name] for name in selection.fields} for row in expects]
    if sorted(map(canonical, actual_values)) != sorted(map(canonical, expected_values)):
        raise ValueError("跨基座独立执行和原执行的筛选或统计结果不一致。")
    refs = {}
    for root, *children in seen:
        refs[root] = [*main["lineage"]["rows"][root]["inputs"]]
        refs[root].extend(ref for matches, plan in zip(children, plans, strict=True)
                          for index in matches for ref in plan[4][index]["inputs"])
    lineage = {}
    for value, row in zip(actual_values, actual, strict=True):
        key = canonical(value)
        lineage[key] = {canonical(ref) for index in row[-1] for ref in refs[index]}
    return {"status": "matched", "matched_rows": len(rows), "result_rows": len(actual),
            "path_sha256": digest(sorted(seen)), "output_sha256": digest(sorted(map(canonical, actual_values)))}, lineage
