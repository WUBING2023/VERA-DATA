"""Read-only quality evaluation and discovery on frozen snapshots."""

import operator
import re
from collections import Counter
from decimal import localcontext
from statistics import quantiles

from .autonomy_metadata import column_metadata, is_missing, schema_for
from .autonomy_transform import canonical_atom, canonical_kind, decimal_value, kind_value
from .relationships import time_parts
from .sources import record_value
from .store import digest


QUALITY_PARAMETERS = {
    "not_null": {"blank_as_missing"},
    "unique": set(),
    "type": {"kind"},
    "range": {"minimum", "maximum"},
    "enum": {"values"},
    "compare": {"operator", "kind"},
    "reference": {"target_source", "target_fields"},
    "cross_source_compare": {"target_source", "target_fields"},
    "outlier": set(),
}
COMPARISONS = {"lt": operator.lt, "le": operator.le, "eq": operator.eq, "ne": operator.ne,
               "ge": operator.ge, "gt": operator.gt}
SUGGESTIONS = {
    "not_null": "verify_missing_value_at_source",
    "unique": "review_duplicate_rows_before_deduplication",
    "type": "review_declared_type_and_safe_cast",
    "range": "verify_unit_and_expected_bounds",
    "enum": "review_authoritative_codebook",
    "compare": "review_both_values_and_business_order",
    "reference": "verify_reference_key_and_effective_scope",
    "cross_source_compare": "verify_authoritative_value_and_its_business_scope",
    "outlier": "inspect_extreme_before_change",
}


def observed_rows(snapshot, fields):
    columns = [snapshot.fields[field] for field in fields]
    return [(row["ref"], tuple(record_value(row, column) for column in columns)) for row in snapshot.records]


def key(values):
    return tuple(canonical_atom(value) for value in values)


def known_kind(column: dict) -> str | None:
    semantic_type = column.get("semantic_type")
    if isinstance(semantic_type, str):
        try:
            return canonical_kind(semantic_type)
        except ValueError:
            return None
    declaration = column.get("declared_type") or column.get("physical_type")
    if not isinstance(declaration, str):
        return None
    declaration = declaration.lower().partition("(")[0].strip()
    if declaration in {"date"}:
        return "date"
    if declaration.startswith(("timestamp", "datetime")):
        return "datetime"
    if declaration in {"boolean", "bool"}:
        return "boolean"
    if re.search(r"\b(?:tinyint|smallint|mediumint|bigint|int[248]?|integer|serial|bigserial|smallserial)\b", declaration):
        return "integer"
    if declaration.startswith(("real", "float", "double")):
        return "number"
    if declaration.startswith(("decimal", "numeric")):
        return "decimal"
    if declaration.startswith(("varchar", "character", "char", "nchar", "nvarchar", "text", "clob", "uuid")):
        return "text"
    return None


def range_bounds(params: dict):
    minimum, maximum = params.get("minimum"), params.get("maximum")
    if minimum is None and maximum is None:
        raise ValueError("range_bounds_required")
    low = decimal_value(minimum, text=True) if minimum is not None else None
    high = decimal_value(maximum, text=True) if maximum is not None else None
    if low is not None and high is not None and low > high:
        raise ValueError("inverted_range")
    return low, high


def enum_keys(values) -> frozenset:
    if not isinstance(values, (tuple, list)) or not 1 <= len(values) <= 256:
        raise ValueError("invalid_quality_domain")
    return frozenset(canonical_atom(value) for value in values)


def parsed_time(value):
    return time_parts(value) if isinstance(value, str) and len(value) <= 64 else None


def compare(params: dict, values: tuple) -> bool:
    left, right = values
    comparison = params["operator"]
    selected = params.get("kind", "auto")
    numeric = {"number", "decimal", "integer"}
    both_numeric = type(left) in (int, float) and type(right) in (int, float)
    if selected in numeric or selected == "auto" and both_numeric:
        text = selected in numeric
        return COMPARISONS[comparison](decimal_value(left, text=text), decimal_value(right, text=text))
    if selected in {"date", "datetime", "auto"}:
        first, second = parsed_time(left), parsed_time(right)
        if first or second or selected != "auto":
            if not first or not second or first[0] != second[0]:
                raise ValueError("incomparable_dates")
            if selected == "date" and first[0] != "date" or selected == "datetime" and first[0] == "date":
                raise ValueError("incomparable_dates")
            return COMPARISONS[comparison](first[1:], second[1:])
    if comparison not in {"eq", "ne"}:
        raise ValueError("incomparable_values")
    if selected in {"text", "boolean", "enum"}:
        left, right = kind_value(left, selected), kind_value(right, selected)
    return COMPARISONS[comparison](canonical_atom(left), canonical_atom(right))


def comparison_target(params, snapshots, count):
    source, fields = params.get("target_source"), params.get("target_fields")
    if not isinstance(source, str) or source not in snapshots:
        raise ValueError("unknown_reference_target")
    snapshot = snapshots[source]
    if (not isinstance(fields, (list, tuple)) or len(fields) != count
            or any(not isinstance(field, str) or field not in snapshot.fields for field in fields)
            or len(set(fields)) != len(fields)):
        raise ValueError("invalid_reference_fields")
    return snapshot, fields


def target_keys(params, snapshots, count):
    snapshot, fields = comparison_target(params, snapshots, count)
    universe = set()
    for _, values in observed_rows(snapshot, fields):
        if any(is_missing(value) for value in values):
            continue
        try:
            universe.add(key(values))
        except ValueError:
            continue
    return universe


def indexed_values(params, snapshots, count, source):
    target, columns = comparison_target(params, snapshots, count)
    if target.source == source:
        raise ValueError("cross_source_target_required")
    lookup = {}
    for _, values in observed_rows(target, columns):
        if any(is_missing(value) for value in values[:-1]):
            continue
        identifier = key(values[:-1])
        if identifier in lookup:
            raise ValueError("cross_source_target_key_not_unique")
        lookup[identifier] = values[-1]
    return lookup


def quartiles(rows):
    numeric = []
    for _, values in rows:
        if is_missing(values[0]):
            continue
        try:
            numeric.append(decimal_value(values[0], text=True))
        except ValueError:
            continue
    if len(numeric) < 12:
        return None
    with localcontext() as context:
        context.prec = 50
        lower, _, upper = quantiles(numeric, n=4, method="inclusive")
        spread = upper - lower
        return (lower - 3 * spread, upper + 3 * spread) if spread else None


def declared_rule(kind, source, fields, params, metadata) -> bool:
    schema = schema_for(metadata, source)
    columns = [column_metadata(metadata, source, field) for field in fields]
    first = columns[0]
    primary = schema.get("primary_key") or ()
    if kind == "not_null":
        return not params.get("blank_as_missing", False) and all(
            note.get("nullable") is False or note.get("not_null") is True or name in primary
            for name, note in zip(fields, columns, strict=True)
        )
    if kind == "unique":
        return any(isinstance(item, (list, tuple)) and set(item) == set(fields)
                   for item in [primary, *(schema.get("unique_keys") or ())]) or (
                       len(fields) == 1 and first.get("unique") is True)
    if kind == "type":
        return known_kind(first) == canonical_kind(params["kind"])
    if kind == "range":
        try:
            return range_bounds(first) == range_bounds(params)
        except ValueError:
            return False
    if kind == "enum":
        try:
            return enum_keys(first.get("values", first.get("enum"))) == enum_keys(params.get("values"))
        except ValueError:
            return False
    if kind == "reference":
        target_primary = tuple(schema_for(metadata, params["target_source"]).get("primary_key") or ())
        for foreign in schema.get("foreign_keys") or ():
            if not isinstance(foreign, dict) or foreign.get("target_source") != params["target_source"]:
                continue
            reference_fields = tuple(foreign.get("target_fields") or ())
            if reference_fields and all(value is None for value in reference_fields):
                reference_fields = target_primary
            if tuple(foreign.get("fields") or ()) == fields and reference_fields == tuple(params["target_fields"]):
                return True
        return False
    if kind in {"compare", "cross_source_compare"}:
        return any(isinstance(item, dict) and item.get("kind") == kind and tuple(item.get("fields") or ()) == fields
                   and item.get("params") == params for item in (schema.get("quality_rules") or ()))
    return False


def rule_shape(rule, snapshots) -> tuple:
    if not isinstance(rule, dict):
        raise ValueError("invalid_quality_rule")
    kind, source, fields = rule.get("kind"), rule.get("source"), rule.get("fields")
    params = rule.get("params", {})
    if not isinstance(kind, str) or kind not in QUALITY_PARAMETERS:
        raise ValueError("unknown_quality_rule")
    if not isinstance(source, str) or source not in snapshots:
        raise ValueError("unknown_quality_source")
    snapshot = snapshots[source]
    if (not isinstance(fields, (list, tuple)) or not 1 <= len(fields) <= 8
            or any(not isinstance(field, str) or field not in snapshot.fields for field in fields)
            or len(set(fields)) != len(fields)):
        raise ValueError("invalid_quality_fields")
    required = 2 if kind == "compare" else 1
    if kind == "cross_source_compare" and len(fields) < 2:
        raise ValueError("cross_source_key_and_value_required")
    if kind not in {"not_null", "unique", "reference", "cross_source_compare"} and len(fields) != required:
        raise ValueError("invalid_quality_arity")
    if not isinstance(params, dict) or set(params) - QUALITY_PARAMETERS[kind]:
        raise ValueError("invalid_quality_parameters")
    if kind == "not_null" and type(params.get("blank_as_missing", False)) is not bool:
        raise ValueError("invalid_missing_policy")
    return kind, snapshot, tuple(fields), params


def compile_rule(kind, snapshot, params, rows, snapshots, count):
    if kind == "not_null":
        if params.get("blank_as_missing"):
            return lambda values: not any(is_missing(value) for value in values)
        return lambda values: all(value is not None for value in values)
    if kind == "type":
        physical = canonical_kind(params.get("kind"))

        def has_kind(values):
            value = values[0]
            if physical == "boolean" and snapshot.connector == "sqlite" and type(value) is int:
                return value in {0, 1}
            kind_value(value, physical)
            return True

        return has_kind
    if kind in {"range", "outlier"}:
        bounds = range_bounds(params) if kind == "range" else quartiles(rows)
        if bounds is None:
            return None
        low, high = bounds

        def in_range(values):
            number = decimal_value(values[0], text=True)
            return (low is None or number >= low) and (high is None or number <= high)

        return in_range
    if kind == "enum":
        allowed = enum_keys(params.get("values"))
        return lambda values: canonical_atom(values[0]) in allowed
    if kind == "compare":
        op = params.get("operator")
        if not isinstance(op, str) or op not in COMPARISONS:
            raise ValueError("invalid_comparison")
        mode = params.get("kind", "auto")
        if mode != "auto":
            params = {**params, "kind": canonical_kind(mode)}
        return lambda values: compare(params, values)
    if kind == "reference":
        allowed = target_keys(params, snapshots, count)
        return lambda values: key(values) in allowed
    if kind == "cross_source_compare":
        indexed = indexed_values(params, snapshots, count, snapshot.source)

        def values_agree(values):
            other = indexed.get(key(values[:-1]))
            if is_missing(other):
                return None
            return canonical_atom(values[-1]) == canonical_atom(other)

        return values_agree
    duplicates = Counter()
    for _, values in rows:
        if not any(is_missing(value) for value in values):
            try:
                duplicates[key(values)] += 1
            except ValueError:
                continue
    return lambda values: duplicates[key(values)] == 1


def measure_quality(rule: dict, snapshots: dict, metadata: dict | None = None) -> dict:
    """Evaluate a rule without repairing data; row references stay inside the evaluator."""
    try:
        kind, snapshot, fields, params = rule_shape(rule, snapshots)
        rows = observed_rows(snapshot, fields)
        passes = compile_rule(kind, snapshot, params, rows, snapshots, len(fields))
        declared = declared_rule(kind, snapshot.source, fields, params, metadata)
    except (ValueError, TypeError) as error:
        return {"valid": False, "supported": False, "checked": 0, "eligible": 0,
                "violations": 0, "violation_refs": [], "evidence": {},
                "issues": [str(error) if isinstance(error, ValueError) else "invalid_quality_rule"]}
    violations = []
    eligible = invalid_values = not_comparable = 0
    if passes is not None:
        for ref, values in rows:
            if kind != "not_null" and any(is_missing(value) for value in values):
                continue
            try:
                accepted = passes(values)
            except (ValueError, TypeError):
                invalid_values += 1
                if kind in {"outlier", "cross_source_compare"}:
                    continue
                accepted = False
            if accepted is None:
                not_comparable += 1
                continue
            eligible += 1
            if not accepted:
                violations.append(ref)
    issues = []
    if not eligible:
        issues.append("insufficient_observations")
    if not declared:
        issues.append("rule_requires_policy_confirmation")
    return {
        "valid": True, "supported": bool(eligible and declared), "checked": len(rows), "eligible": eligible,
        "violations": len(violations), "violation_refs": violations,
        "evidence": {"eligible": eligible, "policy_declared": declared,
                     "method": "iqr_3x" if kind == "outlier" else "exact",
                     "invalid_type_or_shape": invalid_values,
                     "reference_not_comparable": not_comparable,
                     "violating_rate": len(violations) / eligible if eligible else 0.0},
        "issues": issues, "suggestion": SUGGESTIONS[kind] if violations else None,
    }


def discover_quality(snapshots: dict, metadata: dict | None = None, *, profiles: dict | None = None) -> list[dict]:
    """Suggest declared rules first, and label statistically nominated rules as review-only."""
    from .autonomy_measurement import inspect_snapshot

    proposals = []
    seen = set()

    def insert(rule, empirical=False):
        code = digest(rule)
        if code in seen:
            return False
        result = measure_quality(rule, snapshots, metadata)
        if result["valid"] and (not empirical or result["violations"] > 0):
            seen.add(code)
            proposals.append({**rule, "review_only": not result["supported"]})
            return True
        return False

    for source, snapshot in snapshots.items():
        schema = schema_for(metadata, source)
        primary = schema.get("primary_key") or ()
        for fields in [primary, *(schema.get("unique_keys") or ())]:
            if fields:
                insert({"kind": "unique", "source": source, "fields": list(fields), "params": {}})
        for foreign in schema.get("foreign_keys") or ():
            if not isinstance(foreign, dict):
                continue
            target_source = foreign.get("target_source")
            target_fields = foreign.get("target_fields") or ()
            if target_fields and all(value is None for value in target_fields):
                target_fields = schema_for(metadata, target_source).get("primary_key") or ()
            if target_source and target_fields:
                insert({"kind": "reference", "source": source, "fields": list(foreign.get("fields") or ()),
                        "params": {"target_source": target_source, "target_fields": list(target_fields)}})
        declared_checks = schema.get("quality_rules") or ()
        for item in declared_checks:
            if isinstance(item, dict) and item.get("kind") in {"compare", "cross_source_compare"}:
                insert({"kind": item["kind"], "source": source, "fields": item.get("fields"),
                        "params": item.get("params", {})})
        profile = (profiles or {}).get(source) or inspect_snapshot(snapshot, schema)
        rows = profile["record_count"]
        empirical_count = 0
        for field, stats in profile["fields"].items():
            note = column_metadata(schema, source, field)
            if field in primary or note.get("nullable") is False or note.get("not_null") is True:
                insert({"kind": "not_null", "source": source, "fields": [field], "params": {}})
            if note.get("unique") is True:
                insert({"kind": "unique", "source": source, "fields": [field], "params": {}})
            inferred_kind = known_kind(note)
            if inferred_kind is not None:
                insert({"kind": "type", "source": source, "fields": [field], "params": {"kind": inferred_kind}})
            limits = {item: note[item] for item in ("minimum", "maximum") if note.get(item) is not None}
            if limits:
                insert({"kind": "range", "source": source, "fields": [field], "params": limits})
            declared_enum = note.get("values", note.get("enum"))
            if declared_enum:
                insert({"kind": "enum", "source": source, "fields": [field], "params": {"values": declared_enum}})
            if empirical_count >= 20 or rows < 12:
                continue
            if 0 < rows - stats["count"] <= rows / 10:
                empirical_count += insert({"kind": "not_null", "source": source, "fields": [field],
                                           "params": {"blank_as_missing": True}}, empirical=True)
            if stats["count"] > 0 and stats["count"] * 0.9 <= stats["distinct_count"] < stats["count"]:
                empirical_count += insert({"kind": "unique", "source": source, "fields": [field], "params": {}},
                                          empirical=True)
            if inferred_kind in {"integer", "number", "decimal"} and field not in primary:
                empirical_count += insert({"kind": "outlier", "source": source, "fields": [field], "params": {}},
                                          empirical=True)
    return proposals
