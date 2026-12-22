"""Private row checks and aggregate evidence for autonomy decisions."""

import re
from collections import Counter

from .autonomy_metadata import column_metadata, is_missing, schema_for
from .autonomy_quality import discover_quality, measure_quality
from .autonomy_transform import (
    DECIMAL_TEXT,
    INTEGER_TEXT,
    MAX_PRECISION,
    canonical_atom,
    code_key,
    compile_mapping,
    decimal_value,
    target_kind,
    transform_value,
    unit_id,
    unit_label,
)
from .contracts import Snapshot
from .relationships import time_parts
from .sources import observed_type, record_value, typed


CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,31}")
ZERO_PADDED = re.compile(r"[+-]?0[0-9]+")
METADATA_FIELDS = {"declared_type", "physical_type", "description", "comment", "unit", "semantic", "namespace",
                   "nullable", "primary_key", "not_null", "unique"}


def count_shapes(value: str, shapes: Counter) -> None:
    if len(value) <= 64:
        stamp = time_parts(value)
        if stamp:
            shapes["iso_date" if stamp[0] == "date" else "iso_datetime"] += 1
            if stamp[0] == "zoned":
                shapes["timezone_aware"] += 1
    if len(value) <= MAX_PRECISION and DECIMAL_TEXT.fullmatch(value):
        if INTEGER_TEXT.fullmatch(value):
            shapes["integer_text"] += 1
            if ZERO_PADDED.fullmatch(value):
                shapes["leading_zero"] += 1
        else:
            shapes["decimal_text"] += 1
    if CODE.fullmatch(value):
        shapes["code_like"] += 1
    if any(char.isalpha() for char in value) and any(char.isdigit() for char in value):
        shapes["mixed_letters_digits"] += 1
    if value.casefold() in {"true", "false", "yes", "no", "y", "n", "0", "1"}:
        shapes["boolean_text"] += 1
    for delimiter, label in (("|", "pipe"), (":", "colon"), ("/", "slash"), ("-", "hyphen"), (";", "semicolon")):
        if delimiter in value:
            shapes["delimited_" + label] += 1


def count_numeric(value, signs: Counter, magnitudes: Counter) -> None:
    try:
        number = decimal_value(value, text=True)
    except ValueError:
        return
    signs["negative" if number < 0 else "zero" if not number else "positive"] += 1
    if number:
        # These labels are fixed log-scale buckets, never observed bounds.
        bracket = min(12, max(-12, number.adjusted()))
        magnitudes[str(bracket)] += 1


def inspect_snapshot(snapshot: Snapshot, metadata: dict | None = None) -> dict:
    """Describe physical and observed field evidence without row values or extrema."""
    schema = schema_for(metadata, snapshot.source)
    result = {}
    for name, field in snapshot.fields.items():
        types, shapes, signs, magnitudes, lengths = (Counter() for _ in range(5))
        distinct = set()
        null_count = blank_count = typed_count = 0
        for row in snapshot.records:
            value = record_value(row, field)
            if value is None:
                null_count += 1
                continue
            if isinstance(value, str) and not value.strip():
                blank_count += 1
                continue
            types[observed_type(value) or "unsupported"] += 1
            typed_count += int(typed(value, field.type))
            try:
                distinct.add(canonical_atom(value))
            except ValueError:
                pass
            if isinstance(value, str):
                length = len(value)
                lengths[next((bucket for end, bucket in ((4, "1-4"), (8, "5-8"), (16, "9-16"), (32, "17-32"))
                              if length <= end), "33+")] += 1
                count_shapes(value.strip(), shapes)
            if type(value) in (int, float) or isinstance(value, str) and len(value) <= MAX_PRECISION:
                count_numeric(value, signs, magnitudes)
        declared = {key: value for key, value in column_metadata(schema, snapshot.source, name).items()
                    if key in METADATA_FIELDS and value is not None}
        for key in ("description", "semantic", "namespace"):
            if getattr(field, key) is not None:
                declared.setdefault(key, getattr(field, key))
        result[name] = {
            "path": list(field.path), "type": field.type, **declared,
            "count": len(snapshot.records) - null_count - blank_count,
            "null_count": null_count, "blank_count": blank_count,
            "typed_records": typed_count, "distinct_count": len(distinct),
            "type_counts": dict(sorted(types.items())), "shapes": dict(sorted(shapes.items())),
            "text_length_bins": dict(lengths), "numeric_signs": dict(signs),
            "numeric_magnitude_bins": dict(sorted(magnitudes.items())),
        }
    profile = {"source": snapshot.source, "connector": snapshot.connector,
               "record_count": len(snapshot.records), "fields": result,
               **{name: schema[name] for name in ("primary_key", "unique_keys") if name in schema}}
    if "foreign_keys" in schema:
        allowed = {"fields", "target_source", "target_table", "target_fields", "target_schema", "on_update", "on_delete"}
        profile["foreign_keys"] = [{key: value for key, value in item.items() if key in allowed}
                                   for item in (schema.get("foreign_keys") or ()) if isinstance(item, dict)]
    return profile


def mapping_inputs(mapping: dict, snapshots: dict[str, Snapshot]) -> list[tuple[Snapshot, str]]:
    inputs = []
    for item in mapping["inputs"]:
        if not isinstance(item, dict) or not isinstance(item.get("source"), str) or not isinstance(item.get("field"), str):
            raise ValueError("invalid_field_reference")
        snapshot = snapshots.get(item["source"])
        if snapshot is None or item["field"] not in snapshot.fields:
            raise ValueError("unknown_mapping_field")
        inputs.append((snapshot, item["field"]))
    return inputs


def mapping_declarations(mapping, target, inputs, metadata) -> tuple[dict, list[str]]:
    names = [column_metadata(metadata, snapshot.source, field) for snapshot, field in inputs]
    declared_semantics = [note.get("semantic") or snapshot.fields[field].semantic
                          for note, (snapshot, field) in zip(names, inputs, strict=True)]
    semantic = target.get("semantic") or target.get("name") or target.get("id")
    semantic_declared = len(inputs) == 1 and bool(semantic) and declared_semantics[0] == semantic
    evidence = {"semantic_declared": semantic_declared, "unit_declared": False, "enum_declared": False}
    issues = []
    op, params = mapping["op"], mapping.get("params", {})

    if op == "unit":
        stated_unit = names[0].get("unit")
        if stated_unit is None:
            issues.append("source_unit_unverified")
        else:
            try:
                evidence["unit_declared"] = unit_id(stated_unit) == unit_id(params["from_unit"])
            except ValueError:
                pass
            if not evidence["unit_declared"]:
                issues.append("source_unit_conflict")
        if target.get("unit") is None:
            issues.append("target_unit_unverified")
    elif op == "scaled_product":
        expected = [unit_label(unit) for unit in params["input_units"]]
        for profile, required in zip(names, expected, strict=True):
            stated = profile.get("unit")
            if stated is None:
                issues.append("source_unit_unverified")
            else:
                try:
                    matches = unit_label(stated) == required
                except ValueError:
                    matches = False
                if not matches:
                    issues.append("source_unit_conflict")
        evidence["unit_declared"] = not issues
        issues = sorted(set(issues))
    elif op == "elapsed":
        # The execution check derives the duration basis from matched, parsed dates or zoned timestamps.
        evidence["unit_declared"] = True
    elif target.get("unit") is not None:
        # Applying an unchanged scalar to a unit-bearing target still asserts its unit.
        stated_unit = names[0].get("unit") if len(inputs) == 1 else None
        if not isinstance(stated_unit, str):
            issues.append("source_unit_unverified")
        else:
            try:
                same = unit_id(stated_unit) == unit_id(target["unit"])
            except ValueError:
                same = stated_unit.strip() == target["unit"].strip()
            evidence["unit_declared"] = same
            if not same:
                issues.append("source_unit_conflict")
    if op == "enum":
        snapshot, field = inputs[0]
        codebook = names[0].get("codes", snapshot.fields[field].codes)
        if not isinstance(codebook, dict) or not codebook:
            issues.append("codebook_unverified")
        else:
            proposals = params["codes"]
            try:
                conflicts = any(code in codebook and canonical_atom(proposals[code]) != canonical_atom(codebook[code])
                                for code in proposals)
            except ValueError:
                conflicts = True
            if conflicts:
                issues.append("declared_codebook_conflict")
            else:
                evidence["enum_declared"] = proposals.keys() <= codebook.keys()
                if not evidence["enum_declared"]:
                    issues.append("codebook_unverified")
    return evidence, issues


def measure_mapping(mapping: dict, target: dict, snapshots: dict[str, Snapshot], metadata: dict | None = None, *,
                    rows=None) -> dict:
    """Check conversion on actual frozen rows; joins must supply their own row alignment."""
    try:
        apply = compile_mapping(mapping, target)
        inputs = mapping_inputs(mapping, snapshots)
        cross_source = len({snapshot.source for snapshot, _ in inputs}) > 1
        if cross_source and rows is None:
            raise ValueError("alignment_required")
    except (TypeError, ValueError) as error:
        return {
            "valid": False, "supported": False, "checked": 0, "converted": 0, "missing": 0, "invalid": 0,
            "coverage": 0.0, "evidence": {}, "issues": [str(error) if isinstance(error, ValueError) else "invalid_mapping"],
        }
    if rows is None:
        snapshot = inputs[0][0]
        columns = [snapshot.fields[field] for _, field in inputs]
        rows = ([record_value(row, field) for field in columns] for row in snapshot.records)
    evidence, issues = mapping_declarations(mapping, target, inputs, metadata)
    outcomes = Counter()
    failure_reasons = Counter()
    code_atoms = {}
    encoded_collisions = 0
    loss_of_padding = 0
    op = mapping["op"]
    kind = target_kind(target)
    for values in rows:
        if not isinstance(values, (list, tuple)) or len(values) != len(inputs):
            outcomes["invalid"] += 1
            failure_reasons["invalid_mapping_arity"] += 1
            continue
        if any(is_missing(value) for value in values):
            outcomes["missing"] += 1
            continue
        try:
            converted = apply(values)
            if op == "enum":
                key = code_key(values[0])
                atom = canonical_atom(values[0])
                if code_atoms.setdefault(key, atom) != atom:
                    encoded_collisions += 1
            if op == "cast" and kind in {"integer", "number", "decimal"} and isinstance(values[0], str):
                loss_of_padding += int(bool(ZERO_PADDED.fullmatch(values[0].strip())))
            if converted is not None:
                outcomes["converted"] += 1
            else:
                outcomes["missing"] += 1
        except (TypeError, ValueError) as error:
            outcomes["invalid"] += 1
            failure_reasons[str(error) if isinstance(error, ValueError) else "invalid_mapping_value"] += 1
    checked = sum(outcomes.values())
    converted, missing, invalid = (outcomes[name] for name in ("converted", "missing", "invalid"))
    if encoded_collisions:
        issues.append("scalar_code_collision")
    if loss_of_padding:
        issues.append("leading_zero_identifier_risk")
    if invalid:
        issues.append("conversion_failures")
    if missing and target.get("nullable") is not True:
        issues.append("required_input_missing")
    contradictions = {"source_unit_conflict", "declared_codebook_conflict", "scalar_code_collision"}
    structurally_valid = contradictions.isdisjoint(issues)
    operation_verified = converted > 0 and invalid == 0 and encoded_collisions == 0
    # An operation can preserve types and still be mapped to the wrong business concept.
    return {
        "valid": structurally_valid, "supported": operation_verified and not issues,
        "checked": checked, "converted": converted, "missing": missing, "invalid": invalid,
        "coverage": converted / checked if checked else 0.0,
        "evidence": {
            **evidence, "operation_verified": operation_verified, "alignment": "provided" if cross_source else "same_row",
            "failure_reasons": dict(sorted(failure_reasons.items())), "encoded_collisions": encoded_collisions,
            "leading_zero_values": loss_of_padding,
        },
        "issues": issues,
    }


__all__ = ["inspect_snapshot", "compile_mapping", "transform_value", "measure_mapping", "measure_quality",
           "discover_quality"]
