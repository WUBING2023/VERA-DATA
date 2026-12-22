"""Typed observations and reproducible field-level decisions."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import re
from typing import Any, Iterable, Mapping

from .ontology_normalization import NUMERIC, UNITS, decimal_number, documented_unit, normalize_date, normalize_quantity


@dataclass(frozen=True, slots=True)
class ScaleEvidence:
    source_unit: str
    target_unit: str
    nonzero_rows: int
    original_in_range: int
    converted_in_range: int
    use_target_scale: bool


def measure_declared_scale(values: Iterable, source_unit, target_unit, minimum, maximum):
    """Challenge an implicit scale with the permitted range of the target contract."""
    if (source_unit not in UNITS or target_unit not in UNITS or minimum is None or maximum is None
            or UNITS[source_unit][0] != UNITS[target_unit][0]):
        return None
    factor = Decimal(UNITS[source_unit][1]) / Decimal(UNITS[target_unit][1])
    if factor < 1000:
        return None
    low, high = Decimal(str(minimum)), Decimal(str(maximum))
    seen = original = converted = 0
    parse_cache = {}
    for value in values:
        if value is None or value == "":
            continue
        text = str(value).strip()
        if text not in parse_cache:
            item = NUMERIC.fullmatch(text)
            parse_cache[text] = decimal_number(item[1]) if item and not item[2] else None
        amount = parse_cache[text]
        if not amount:
            continue
        seen += 1
        original += low <= amount <= high
        converted += low <= amount * factor <= high
    supported = seen >= 16 and original * 20 >= seen * 19 and converted * 20 <= seen
    return ScaleEvidence(source_unit, target_unit, seen, original, converted, supported)


@dataclass(frozen=True, slots=True)
class FieldPolicy:
    kind: str = "string"
    target_unit: str | None = None
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    enum: tuple[str, ...] = ()
    relative_tolerance: Decimal = Decimal(0)
    source_priority: Mapping[str, int] = field(default_factory=dict)
    effective_at: str | None = None
    allow_tie_fallback: bool = False


@dataclass(frozen=True, slots=True)
class ValueObservation:
    source: str
    record_id: str
    raw: Any
    value: Any
    rule: str
    evidence: Mapping[str, Any] = field(default_factory=dict)
    valid_from: str | None = None
    valid_until: str | None = None


def canonical_timestamp(value):
    """Normalize an absolute instant only when the raw value supplies its own offset."""
    try:
        timestamp = datetime.fromisoformat(str(value).strip())
        if timestamp.tzinfo is not None:
            return timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError):
        pass
    return None


def transform_observation(source, record_id, raw, policy, *, source_unit=None, scale=None, aliases=None,
                          fallback=None, source_locator=None, valid_from=None, valid_until=None):
    """Retain original source value and record only the conversion that actually ran."""
    evidence = {"location": source_locator} if source_locator else {}
    choice, rule = raw, "identity"
    if raw is None or raw == "":
        choice, rule = "", "missing"
    elif (policy.kind in {"integer", "number"} and (policy.target_unit is not None or source_unit is not None)):
        declared = documented_unit(source_unit) if source_unit else None
        match = NUMERIC.fullmatch(str(raw).strip())
        explicit = documented_unit(match[2]) if match and match[2] else None
        effective = declared
        unknown_declaration = bool(source_unit and not declared and not explicit)
        amount = None if unknown_declaration else normalize_quantity(raw, policy.target_unit, effective)
        if (scale and scale.use_target_scale and scale.source_unit == declared
                and scale.target_unit == policy.target_unit and match and not match[2]
                and policy.minimum is not None and policy.maximum is not None):
            bare = decimal_number(match[1])
            if bare is not None and amount is not None and policy.minimum <= bare <= policy.maximum:
                if not policy.minimum <= amount <= policy.maximum:
                    amount, effective = bare, policy.target_unit
                    rule = "declared_scale_conflicts_with_target_range"
                    evidence.update(declared_unit=declared, effective_unit=effective, target_unit=policy.target_unit,
                                    profiled_rows=scale.nonzero_rows, original_in_range=scale.original_in_range,
                                    converted_in_range=scale.converted_in_range)
                elif bare != amount:
                    evidence["also_in_range_without_scaling"] = True
        if amount is not None and (policy.kind != "integer" or amount == amount.to_integral_value()):
            choice = format(amount, "f")
            if rule == "identity":
                rule = "explicit_unit_conversion" if explicit else "declared_unit_conversion" if declared else "numeric_form"
            evidence.update(source_unit=explicit or effective, target_unit=policy.target_unit)
        else:
            choice, rule = (fallback if fallback is not None else raw), "input_retained_for_review"
            if source_unit or match and match[2]:
                evidence["unverified_unit"] = source_unit if unknown_declaration else (match[2] if match and match[2] else source_unit)
    elif policy.kind in {"date", "date-time"}:
        value = normalize_date(raw) if policy.kind == "date" else canonical_timestamp(raw)
        if value is not None:
            choice, rule = value, "typed_date" if policy.kind == "date" else "offset_to_utc"
        else:
            choice, rule = (fallback if fallback is not None else raw), "input_retained_for_review"
    elif aliases and isinstance(raw, str) and raw.strip().casefold() in aliases:
        choice, rule = aliases[raw.strip().casefold()], "registered_vocabulary"
    elif fallback is not None and fallback != raw:
        choice, rule = fallback, "registered_legacy_conversion"
    return ValueObservation(source, record_id, raw, choice, rule, evidence, valid_from, valid_until)


def decimal_cell(value):
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    return decimal_number(text) if re.fullmatch(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text) else None


def instant(value):
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        value += "T00:00:00+00:00"
    canonical = canonical_timestamp(value)
    if canonical:
        return datetime.fromisoformat(canonical.replace("Z", "+00:00"))
    return None


def eligible_value(item, policy):
    value = item.value
    if value is None or value == "":
        return None, "missing"
    if "unverified_unit" in item.evidence:
        return None, "unit_not_verified"
    if policy.effective_at and (item.valid_from or item.valid_until):
        at, start, end = map(instant, (policy.effective_at, item.valid_from, item.valid_until))
        if at is None or item.valid_from and start is None or item.valid_until and end is None:
            return None, "invalid_effective_time"
        if start and at < start or end and at >= end:
            return None, "outside_effective_period"
    if policy.kind in {"integer", "number"}:
        number = decimal_cell(value)
        if number is None or policy.kind == "integer" and number != number.to_integral_value():
            return None, "invalid_numeric_type"
        if policy.minimum is not None and number < policy.minimum or policy.maximum is not None and number > policy.maximum:
            return None, "outside_target_range"
        return number, None
    if policy.kind == "date" and (normalize_date(value) != value or len(str(value)) != 10):
        return None, "invalid_date"
    if policy.kind == "date-time" and canonical_timestamp(value) is None:
        return None, "timezone_missing_or_invalid"
    if policy.enum and value not in policy.enum:
        return None, "outside_registered_vocabulary"
    return [value] if isinstance(value, (dict, list)) else value, None


@dataclass(frozen=True, slots=True)
class FusionDecision:
    value: Any
    selected: ValueObservation | None
    supporting_sources: tuple[str, ...]
    conflicts: tuple[ValueObservation, ...]
    rejected: tuple[tuple[ValueObservation, str], ...]
    reason: str


def _compatible(first, second, tolerance):
    if isinstance(first, Decimal) and isinstance(second, Decimal) and tolerance:
        return abs(first - second) <= max(abs(first), abs(second)) * tolerance
    return first == second


def fuse_observations(observations, policy: FieldPolicy):
    """Choose an observed value and retain corroboration, conflicts and rejections."""
    if policy.effective_at is not None and instant(policy.effective_at) is None:
        raise ValueError("The field's effective time must be an ISO date or an offset-aware timestamp.")
    groups, rejected, candidates = [], [], []
    for item in observations:
        value, issue = eligible_value(item, policy)
        if issue:
            if issue != "missing":
                rejected.append((item, issue))
            continue
        candidates.append((item, value))
    if policy.relative_tolerance and policy.kind in {"integer", "number"}:
        candidates.sort(key=lambda pair: (pair[1], pair[0].source, pair[0].record_id))
    for item, value in candidates:
        for group in groups:
            if all(_compatible(value, compared, policy.relative_tolerance) for _, compared in group):
                group.append((item, value))
                break
        else:
            groups.append([(item, value)])
    if not groups:
        return FusionDecision("", None, (), (), tuple(rejected), "no_eligible_value")
    priority = policy.source_priority
    def group_rank(group):
        priorities = {item.source: priority.get(item.source, 0) for item, _ in group}
        return len(priorities), max(priorities.values())
    groups.sort(key=group_rank, reverse=True)
    selected_group, *others = groups
    sources = tuple(dict.fromkeys(item.source for item, _ in selected_group))
    conflicts = tuple(item for group in others for item, _ in group)
    tied = bool(others and group_rank(selected_group) == group_rank(others[0]))
    if tied and not policy.allow_tie_fallback:
        candidates = tuple(item for item, _ in selected_group) + conflicts
        return FusionDecision("", None, (), candidates, tuple(rejected), "unresolved_conflict")
    selected = max((item for item, _ in selected_group), key=lambda item: priority.get(item.source, 0))
    reason = ("tied_fallback" if tied else "source_agreement" if len(sources) > 1
              else "field_source_priority" if others else "single_eligible_observation")
    return FusionDecision(selected.value, selected, sources, conflicts, tuple(rejected), reason)
