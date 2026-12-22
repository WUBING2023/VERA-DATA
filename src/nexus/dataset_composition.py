"""Use common immutable source records as the grain of a composed dataset."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .autonomy_planning import document
from .dataset_builder import EXECUTOR, OPERATORS, scalar_value
from .store import canonical, digest


GROUP_KEY = "_nexus_group_id"


def common_anchor(left, right):
    a, b = (item["approved_plan"]["root"] for item in (left, right))
    if a and a == b and left["inputs"][a] == right["inputs"][a]:
        return a
    return None


def by_anchor(bundle, source):
    indexed = {}
    primary = bundle["dictionary"]["primary_key"]
    for row, lineage in zip(bundle["data"], bundle["lineage"]["rows"], strict=True):
        anchors = [item["record"] for item in lineage["inputs"] if item["source"] == source]
        if len(anchors) != 1 or anchors[0] in indexed or row[primary] != lineage["output_key"]:
            raise ValueError("共同来源不是可验证的一行一个记录。")
        indexed[anchors[0]] = row, lineage["inputs"]
    return indexed


def merge_origins(items):
    return list({(ref["source"], ref["snapshot"], ref["record"]): ref for part in items for ref in part}.values())


@dataclass
class Input:
    fields: dict
    columns: dict
    kinds: dict
    rows: list
    snapshots: dict
    relationships: list
    composition: dict | None = None


def inputs(base, main, secondary, selection):
    source = Input({item["id"]: item for item in main["dictionary"]["fields"]},
                   {item["target"]: item for item in main["lineage"]["columns"]},
                   {item["name"]: item["kind"] for item in base["assessment"]["targets"]},
                   [(row, lineage["inputs"]) for row, lineage in zip(main["data"], main["lineage"]["rows"], strict=True)],
                   dict(base["inputs"]), [item for item in base["approved_plan"]["associations"] if item["use_for_delivery"]])
    if not secondary:
        return source
    right_base, right = secondary
    anchor = common_anchor(base, right_base)
    if not anchor:
        raise ValueError("两个授权基座没有同一冻结来源的共同记录粒度。")
    if any(source.snapshots[key] != right_base["inputs"][key] for key in source.snapshots.keys() & right_base["inputs"].keys()):
        raise ValueError("两个基座使用了同一来源的冲突版本。")
    left_rows, right_rows = by_anchor(main, anchor), by_anchor(right, anchor)
    if not left_rows.keys() <= right_rows.keys():
        raise ValueError("辅助基座缺少主基座已授权的部分记录。")
    left_id, right_id = main["dictionary"]["primary_key"], right["dictionary"]["primary_key"]
    if any(row[left_id] != right_rows[key][0][right_id] for key, (row, _) in left_rows.items()):
        raise ValueError("两个基座对相同记录给出了不同的业务标识。")
    dependent_fields = {item.field for item in selection.filters}
    if selection.aggregate:
        dependent_fields.update(selection.aggregate.group_by)
        dependent_fields.update(item.field for item in selection.aggregate.measures if item.field)
    else:
        dependent_fields.update(selection.fields)
    right_columns = {column["target"]: column for column in right["lineage"]["columns"]}
    added = {}
    for field in right["dictionary"]["fields"]:
        key = field["id"]
        if key in source.fields:
            if key in dependent_fields and key != left_id and (
                    field != source.fields[key] or right_columns[key] != source.columns[key]
                    or any(row[key] != right_rows[anchor_id][0][key] for anchor_id, (row, _) in left_rows.items())):
                raise ValueError("所选字段在两个基座中重名且定义或结果不同。")
        elif key != right_id:
            added[key] = field
    if not dependent_fields.intersection(added):
        raise ValueError("所选字段只使用一个基座，无需组合。")
    source.fields.update(added)
    source.columns.update({key: right_columns[key] for key in added})
    source.kinds.update({item["name"]: item["kind"] for item in right_base["assessment"]["targets"] if item["name"] in added})
    source.rows = [({**row, **{name: right_rows[key][0][name] for name in added}},
                    merge_origins([origin, right_rows[key][1]])) for key, (row, origin) in left_rows.items()]
    source.snapshots.update(right_base["inputs"])
    source.relationships.extend(item for item in right_base["approved_plan"]["associations"]
                                if item["use_for_delivery"] and item not in source.relationships)
    source.composition = {"method": "same_frozen_root_record", "source": anchor, "snapshot": source.snapshots[anchor],
                          "base_versions": [base["id"], right_base["id"]], "records": len(source.rows)}
    return source


def predicates(source, selection):
    checks = []
    for rule in selection.filters:
        field = source.fields.get(rule.field)
        if not field or field["values"] and not any(type(value) is type(rule.value) and value == rule.value
                                                   for value in field["values"]):
            raise ValueError("筛选字段或取值超出认证范围。")
        kind, subtype = field["type"], source.kinds[rule.field]
        if rule.op not in {"eq", "ne"} and (kind == "boolean" or kind == "text" and subtype not in {"date", "datetime"}):
            raise ValueError("此字段只支持等值或不等值筛选。")
        checks.append((rule.field, OPERATORS[rule.op], kind, subtype, scalar_value(rule.value, kind, subtype)))
    return checks


def group_rows(rows, source, selection, primary):
    rule = selection.aggregate
    if GROUP_KEY in selection.fields or any(field not in source.fields for field in rule.group_by):
        raise ValueError("分组须使用已认证字段，保留系统生成的组标识。")
    for measure in rule.measures:
        if measure.op == "sum" and source.fields.get(measure.field, {}).get("type") not in {"integer", "decimal"}:
            raise ValueError("求和只使用可精确计算的已认证整数或十进制字段。")
        if measure.op in {"count_true", "ratio_true"}:
            field = source.fields.get(measure.field, {})
            if field.get("type") != "boolean" or field.get("nullable"):
                raise ValueError("布尔统计需要非空认证变量，以明确分母。")
    descriptors = {key: source.fields[key] for key in rule.group_by}
    columns = {key: source.columns[key] for key in rule.group_by}
    partitions = defaultdict(list)
    for row, origin in rows:
        key = canonical([row[field] for field in rule.group_by])
        partitions[key].append((row, origin))
    output, lineage = [], []
    for key, group in sorted(partitions.items()):
        group_key = digest([rule.group_by, key])
        values = {name: group[0][0][name] for name in rule.group_by}
        for measure in rule.measures:
            if measure.op == "count":
                values[measure.name] = len(group)
            elif measure.op in {"count_true", "ratio_true"}:
                matched = sum(row[measure.field] is True for row, _ in group)
                values[measure.name] = matched if measure.op == "count_true" else format(
                    (Decimal(matched) / len(group)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP), "f")
            else:
                nums = [row[measure.field] for row, _ in group if row[measure.field] is not None]
                if source.fields[measure.field]["type"] == "decimal":
                    with localcontext() as context:
                        context.prec = 80
                        values[measure.name] = format(sum(Decimal(str(item)) for item in nums), "f") if nums else None
                else:
                    values[measure.name] = sum(nums) if nums else None
        output.append({GROUP_KEY: group_key, **{name: values[name] for name in selection.fields}})
        lineage.append({"output_key": group_key, "inputs": merge_origins(origin for _, origin in group)})
    for measure in rule.measures:
        parent = source.fields.get(measure.field)
        kind = "decimal" if measure.op == "ratio_true" else parent["type"] if measure.op == "sum" else "integer"
        descriptors[measure.name] = {"id": measure.name, "semantic": measure.name, "description": measure.name,
                                     "type": kind, "unit": parent["unit"] if measure.op == "sum" else None,
                                     "nullable": measure.op == "sum", "values": [],
                                     "operator": measure.op, "minimum": None, "maximum": None}
        dependencies = source.columns[measure.field]["inputs"] if parent else source.columns[primary]["inputs"]
        columns[measure.name] = {"target": measure.name, "operator": measure.op, "inputs": dependencies,
                                 "source": dependencies[0]["source"], "field": dependencies[0]["field"]}
    anchors = [item for name in rule.group_by for item in source.columns[name]["inputs"]]
    columns[GROUP_KEY] = {"target": GROUP_KEY, "operator": "group_identity", "inputs": anchors,
                          "source": anchors[0]["source"], "field": anchors[0]["field"]}
    descriptors[GROUP_KEY] = {"id": GROUP_KEY, "semantic": "group_identity", "description": "根据认证分组值确定",
                              "type": "text", "unit": None, "nullable": False, "values": [],
                              "operator": "group_identity", "minimum": None, "maximum": None}
    return output, lineage, [descriptors[key] for key in (GROUP_KEY, *selection.fields)], [
        columns[key] for key in (GROUP_KEY, *selection.fields)]


def composed_artifact(base, main, binding, request, selection, secondary, *, partners=()):
    source = inputs(base, main, secondary, selection)
    if partners:
        from .dataset_federation import merged_sources

        paths, plans = merged_sources(source, base, partners, selection)
        source.rows = [(row, origin) for row, origin, _ in paths]
        source.composition = {"method": "certified_namespace", "base_versions": [base["id"], *(x[0]["id"] for x in partners)],
                              "joins": [document(item) for item in selection.federation], "records": len(paths)}
    original = main["dictionary"]
    source_primary = original["primary_key"]
    checks = predicates(source, selection)
    grouped = original["semantic_definition"]["groups"]
    groups = [item for item in grouped if item["id"] in selection.groups and item["output"] in selection.fields]
    if len(groups) != len(selection.groups):
        raise ValueError("记录级分组必须在主基座有认证定义和输出。")
    records = [(row, origin) for row, origin in source.rows if all(
        row[field] is not None and fn(scalar_value(row[field], kind, subtype), expected)
        for field, fn, kind, subtype, expected in checks)]
    if selection.aggregate:
        primary = GROUP_KEY
        data, origins, fields, columns = group_rows(records, source, selection, source_primary)
        grain = "每组一行 · " + "、".join(selection.aggregate.group_by)
    else:
        primary, grain = source_primary, original["row_grain"]
        if primary not in selection.fields or set(selection.fields) - source.fields.keys():
            raise ValueError("输出必须保留主基座行主键，只能使用已认证字段。")
        data = [{key: row[key] for key in selection.fields} for row, _ in records]
        origins = [{"output_key": row[primary], "inputs": origin} for row, origin in records]
        fields = [source.fields[key] for key in selection.fields]
        columns = [source.columns[key] for key in selection.fields]
    quality = main["quality"]
    filtered = quality["filtered"] + len(source.rows) - len(records)
    recheck = {"row_accounting": quality["source_records"] == len(records) + filtered + quality["quarantined"],
               "primary_key_unique": len(data) == len({item[primary] for item in data}),
               "source_lineage_complete": all(item[primary] == origin["output_key"] and origin["inputs"]
                                              for item, origin in zip(data, origins, strict=True))}
    info = {**binding, "snapshots": source.snapshots, "relationships": source.relationships,
            "filters": [{**document(rule), "inputs": source.columns[rule.field]["inputs"]} for rule in selection.filters],
            "groups": [{**item, "inputs": source.columns[item["output"]]["inputs"]} for item in groups],
            "revises": request.get("revises"), "purpose_ref": request["purpose_ref"]}
    if source.composition:
        info["composition"] = source.composition
    if selection.aggregate:
        info["aggregation"] = {**document(selection.aggregate), "input_records": len(records), "output_groups": len(data)}
    if partners:
        from .dataset_federation import compare_federation

        shadow, references = compare_federation(main, selection, paths, plans, data)
        for row, origin in zip(data, origins, strict=True):
            key = canonical({name: row[name] for name in selection.fields})
            if references[key] != set(map(canonical, origin["inputs"])):
                raise ValueError("跨基座影子执行发现输出血缘不一致。")
        info["shadow"] = shadow
    return {"data": data, "lineage": {"executor": EXECUTOR, "columns": columns, "rows": origins, "builder": info},
            "dictionary": {**original, "fields": fields, "primary_key": primary, "row_grain": grain,
                           "semantic_definition": {**original["semantic_definition"], "groups": groups}},
            "quality": {**quality, "accepted": len(data), "filtered": filtered, "input_records": len(records),
                        "recheck": recheck, "passed": quality["passed"] and all(recheck.values())
                        and (not secondary or secondary[1]["quality"]["passed"])
                        and all(item[1]["quality"]["passed"] for item in partners)}}
