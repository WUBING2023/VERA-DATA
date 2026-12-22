"""Execute a reviewed data plan and produce the existing Nexus delivery bundle."""

from collections import Counter, defaultdict

from .autonomy_measurement import compile_mapping
from .autonomy_planning import quality_key, recognized_kind
from .store import digest


AUTONOMY_EXECUTOR = "nexus-autonomy-1"


def field_descriptor(target: dict, standard_field=None) -> dict:
    kind = recognized_kind(target["kind"])
    if target["kind"] == "enum" and target["enum"]:
        kinds = {type(value) for value in target["enum"]}
        kind = {int: "integer", float: "number", bool: "boolean"}.get(next(iter(kinds)), "text") if len(kinds) == 1 else "text"
    return {"id": target["name"], "type": kind, "semantic": target.get("semantic") or target["name"],
            "description": target["description"], "operator": "copy", "nullable": target["nullable"],
            "values": target.get("enum", []), "minimum": standard_field.minimum if standard_field else None,
            "maximum": standard_field.maximum if standard_field else None, "unit": target.get("unit")}


def classifier(session, plan, assessment, confirmed):
    violations = defaultdict(list)
    rules = []
    for rule in plan.quality:
        key = quality_key(rule)
        evidence = assessment["quality"][key]
        enforced = evidence["supported"] or key in confirmed
        if rule.kind == "outlier":
            enforced = False
        if enforced:
            for ref in evidence.get("violation_refs", ()):
                violations[(rule.source, ref)].append(key)
        rules.append({"id": key, "rule": rule.model_dump(mode="json"), "enforced": enforced,
                      **{name: value for name, value in evidence.items() if name != "violation_refs"}})
    return violations, rules


def assert_registered_range(value, field) -> None:
    if value is None or field is None or field.minimum is None and field.maximum is None:
        return
    from decimal import Decimal

    number = Decimal(str(value))
    if (field.minimum is not None and number < Decimal(str(field.minimum)) or
            field.maximum is not None and number > Decimal(str(field.maximum))):
        raise ValueError("映射值不满足登记标准的范围。")


def materialize(session, plan, assessment: dict, refs: dict, confirmed=()) -> dict:
    root, primary = assessment["root"], assessment["primary_key"]
    targets = assessment["targets"]
    standard = session.standards.get(assessment["standard_ref"])
    standard_fields = {field.id: field for field in standard.fields} if standard else {}
    mappings = {mapping.target: mapping for mapping in plan.mappings}
    compiled = {field["name"]: compile_mapping(mappings[field["name"]].model_dump(mode="json"), field) for field in targets}
    links, needed, _ = session.topology(plan, root)
    positions = session.align(root, links)
    violations, rules = classifier(session, plan, assessment, set(confirmed))
    pending, exceptions, filtered = [], [], 0
    for root_index, row in enumerate(positions):
        entry = session.snapshots[root].records[root_index]
        row_ref = entry["ref"]
        if not needed.issubset(row):
            exceptions.append({"ref": row_ref, "disposition": "quarantined", "reasons": ["unmatched_relationship"]})
            continue
        lineage = [{"source": source, "snapshot": refs[source], "record": session.snapshots[source].records[position]["ref"]}
                   for source, position in row.items()]
        rule_ids = [key for item in lineage for key in violations.get((item["source"], item["record"]), ())]
        if rule_ids:
            exceptions.append({"ref": row_ref, "disposition": "quarantined", "reasons": rule_ids})
            continue
        data = {}
        errors = []
        for name, convert in compiled.items():
            try:
                data[name] = convert(list(session.aligned_values(mappings[name], row)))
                assert_registered_range(data[name], standard_fields.get(name))
            except ValueError:
                errors.append(f"{name}:invalid_mapping_result")
        if data.get(primary) is None and not errors:
            errors.append("null_primary_key")
        if errors:
            exceptions.append({"ref": row_ref, "disposition": "quarantined", "reasons": errors})
            continue
        if standard and any(data.get(item.field) != item.equals for item in standard.required_filters):
            filtered += 1
            continue
        pending.append((data, lineage, row_ref))

    multiplicity = Counter(item[0][primary] for item in pending)
    data, row_lineage = [], []
    for row, inputs, ref in pending:
        if multiplicity[row[primary]] != 1:
            exceptions.append({"ref": ref, "disposition": "quarantined", "reasons": ["conflicting_primary_key"]})
            continue
        data.append(row)
        row_lineage.append({"output_key": row[primary], "inputs": inputs})
    fields = [field_descriptor(target, standard_fields.get(target["name"])) for target in targets]
    columns = []
    for target in targets:
        mapping = mappings[target["name"]]
        first = mapping.inputs[0]
        columns.append({"target": target["name"], "source": first.source, "field": first.field,
                        "path": list(session.snapshots[first.source].fields[first.field].path), "operator": mapping.op,
                        "inputs": [ref.model_dump(mode="json") for ref in mapping.inputs]})
    grain = standard.row_grain if standard else f"one record per {root} primary key"
    ref = standard.ref if standard else "autonomy-" + digest(targets)[:18] + "@1"
    root_count = len(session.snapshots[root].records)
    recheck = {"row_accounting": len(data) + len(exceptions) + filtered == root_count,
               "primary_key_unique": len(row_lineage) == len({item["output_key"] for item in row_lineage}),
               "source_lineage_complete": len(data) == len(row_lineage), "has_rows": bool(data)}
    quality = {"standard_ref": ref, "source_records": root_count, "accepted": len(data), "filtered": filtered,
               "quarantined": len(exceptions), "duplicates_removed": 0, "rules": rules, "exceptions": exceptions,
               "recheck": recheck, "passed": all(recheck.values())}
    return {"data": data, "dictionary": {"standard_ref": ref, "row_grain": grain, "primary_key": primary, "fields": fields},
            "quality": quality, "lineage": {"executor": AUTONOMY_EXECUTOR, "columns": columns, "rows": row_lineage}}
