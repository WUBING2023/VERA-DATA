"""Deterministic, allowlisted transforms for autonomy proposals."""

import math
import re
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from typing import Callable

from .relationships import time_parts
from .sources import typed


KINDS = {"text", "integer", "number", "decimal", "boolean", "date", "datetime", "enum"}
KIND_ALIASES = {"string": "text", "float": "number", "timestamp": "datetime", "bool": "boolean"}
INTEGER_TEXT = re.compile(r"[+-]?[0-9]+")
DECIMAL_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
MAX_DECIMAL_MAGNITUDE = 120
MAX_PRECISION = 160


def canonical_kind(value) -> str:
    if not isinstance(value, str):
        raise ValueError("invalid_kind")
    kind = KIND_ALIASES.get(value.lower(), value.lower())
    if kind not in KINDS:
        raise ValueError("invalid_kind")
    return kind


def target_kind(target: dict) -> str:
    return canonical_kind(target.get("kind", target.get("type")))


def decimal_value(value, *, text: bool = False) -> Decimal:
    if type(value) not in (int, float, Decimal):
        if not text or not isinstance(value, str):
            raise ValueError("invalid_numeric_value")
        value = value.strip()
        if len(value) > MAX_PRECISION or not DECIMAL_TEXT.fullmatch(value):
            raise ValueError("invalid_numeric_value")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, OverflowError):
        raise ValueError("invalid_numeric_value") from None
    if not number.is_finite() or abs(number.as_tuple().exponent) > MAX_PRECISION or (
        abs(number.adjusted()) > MAX_DECIMAL_MAGNITUDE
    ):
        raise ValueError("numeric_value_out_of_bounds")
    return number


def canonical_atom(value):
    """Construct a type-sensitive key for supported scalar values."""
    if isinstance(value, str):
        return (str, value)
    if type(value) is bool:
        return (bool, value)
    if type(value) is int:
        return (int, value)
    if type(value) is float and math.isfinite(value):
        return (float, value)
    raise ValueError("invalid_scalar")


def code_key(value) -> str:
    canonical_atom(value)
    if type(value) is bool:
        return str(value).lower()
    if type(value) not in (str, int):
        raise ValueError("invalid_code_type")
    return str(value)


def kind_value(value, kind: str, *, coerce: bool = False):
    if kind == "enum":
        canonical_atom(value)
        return value
    if kind == "text":
        if coerce and type(value) in (bool, int, float, Decimal):
            value = str(value).lower() if type(value) is bool else str(value)
        if isinstance(value, str) and value.strip():
            return value
    elif kind == "integer":
        if coerce and type(value) in (str, float, Decimal):
            number = decimal_value(value, text=True)
            if number == number.to_integral_value() and (type(value) is not float or abs(value) <= 2**53):
                value = int(number)
        if typed(value, "integer"):
            return value
    elif kind == "number":
        if coerce and type(value) in (str, Decimal):
            number = decimal_value(value, text=True)
            value = int(number) if number == number.to_integral_value() else float(number)
        if typed(value, "number"):
            return value
    elif kind == "decimal":
        # Existing snapshots represent database DECIMAL scalars as decimal text.
        return format(decimal_value(value, text=True), "f")
    elif kind == "boolean":
        if coerce and type(value) in (int, str):
            value = {"true": True, "false": False, "1": True, "0": False}.get(str(value).strip().lower())
        if type(value) is bool:
            return value
    elif kind in {"date", "datetime"} and isinstance(value, str):
        value = value.strip() if coerce else value
        parts = time_parts(value) if len(value) <= 64 else None
        if parts and ((kind == "date" and parts[0] == "date") or (kind == "datetime" and parts[0] != "date")):
            return value
    raise ValueError("target_type_mismatch")


@dataclass(frozen=True)
class Unit:
    dimension: str
    factor: Fraction
    offset: Fraction = Fraction(0)


def units() -> dict[str, Unit]:
    result = {}
    families = {
        "length": {"m": 1, "mm": "0.001", "cm": "0.01", "km": 1000, "um": "0.000001", "in": "0.0254",
                   "ft": "0.3048"},
        "mass": {"kg": 1, "mg": "0.000001", "g": "0.001", "t": 1000, "ug": "0.000000001", "lb": "0.45359237"},
        "time": {"s": 1, "ms": "0.001", "us": "0.000001", "ns": "0.000000001", "min": 60, "h": 3600, "day": 86400},
        "ratio": {"ratio": 1, "%": "0.01", "ppm": "0.000001", "bp": "0.0001"},
        "volume": {"l": 1, "ml": "0.001", "ul": "0.000001", "m3": 1000},
    }
    for dimension, factors in families.items():
        result.update({name: Unit(dimension, Fraction(scale)) for name, scale in factors.items()})
    result.update({"c": Unit("temperature", Fraction(1)),
                   "f": Unit("temperature", Fraction(5, 9), Fraction(-32)),
                   "k": Unit("temperature", Fraction(1), Fraction("-273.15"))})
    for currency in ("usd", "cny", "eur", "gbp"):
        result[currency] = Unit("currency_" + currency, Fraction(1))
        result[currency + "_minor"] = Unit("currency_" + currency, Fraction(1, 100))
    result["jpy"] = result["jpy_minor"] = Unit("currency_jpy", Fraction(1))
    return result


UNITS = units()
UNIT_ALIASES = {
    "meter": "m", "metre": "m", "meters": "m", "metres": "m", "millimeter": "mm", "millimetre": "mm",
    "millimeters": "mm", "millimetres": "mm", "centimeter": "cm", "centimetre": "cm", "centimeters": "cm",
    "centimetres": "cm", "kilometer": "km", "kilometre": "km", "kilometers": "km", "kilometres": "km",
    "tonne": "t", "tonnes": "t", "kilogram": "kg", "kilograms": "kg", "gram": "g", "grams": "g",
    "milligram": "mg", "milligrams": "mg", "litre": "l", "liter": "l", "litres": "l", "liters": "l",
    "millilitre": "ml", "milliliter": "ml", "millilitres": "ml", "milliliters": "ml", "m³": "m3",
    "seconds": "s", "second": "s", "sec": "s", "milliseconds": "ms", "millisecond": "ms", "minutes": "min",
    "minute": "min", "hours": "h", "hour": "h", "hr": "h", "days": "day", "d": "day", "percent": "%",
    "percentage": "%", "fraction": "ratio", "basis_point": "bp", "basis_points": "bp", "bps": "bp",
    "°c": "c", "degc": "c", "celsius": "c", "°f": "f", "degf": "f", "fahrenheit": "f", "kelvin": "k",
    "usd_cent": "usd_minor", "usd_cents": "usd_minor", "cny_fen": "cny_minor", "eur_cent": "eur_minor",
    "eur_cents": "eur_minor", "gbp_pence": "gbp_minor",
}


def unit_id(value) -> str:
    if not isinstance(value, str):
        raise ValueError("unknown_unit")
    value = value.strip().lower().replace("μ", "u").replace("µ", "u").replace(" ", "_").replace("-", "_")
    name = UNIT_ALIASES.get(value, value)
    if name not in UNITS:
        raise ValueError("unknown_unit")
    return name


def unit_label(value) -> str:
    # Calculation labels are compared as text. The unit conversion registry in unit_id stays closed.
    if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z%\u3400-\u9fff][A-Za-z0-9_/% .\u3400-\u9fff-]{0,23}", value.strip()):
        raise ValueError("invalid_unit_label")
    try:
        return unit_id(value)
    except ValueError:
        return value.strip().casefold()


def scaled_product(params, target, kind):
    units = params.get("input_units")
    power = params.get("scale_power")
    if (not isinstance(units, list) or len(units) != 2 or type(power) is not int or not -9 <= power <= 9
            or kind not in {"integer", "number", "decimal"}):
        raise ValueError("invalid_scaled_product")
    for unit in units:
        unit_label(unit)
    if unit_label(params.get("output_unit")) != unit_label(target.get("unit")):
        raise ValueError("target_unit_mismatch")

    def convert(values):
        with localcontext() as context:
            context.prec = 2 * MAX_PRECISION + 10
            product = (decimal_value(values[0], text=True) * decimal_value(values[1], text=True)).scaleb(power)
        return decimal_value(product)

    return convert


def elapsed(params, target, kind):
    label = unit_id(params.get("unit"))
    unit = UNITS[label]
    if unit.dimension != "time" or unit_id(target.get("unit")) != label or kind not in {"integer", "number", "decimal"}:
        raise ValueError("invalid_duration_unit")

    def convert(values):
        times = [time_parts(value) if isinstance(value, str) and len(value) <= 64 else None for value in values]
        if any(value is None for value in times) or times[0][0] != times[1][0] or times[0][0] == "local":
            raise ValueError("duration_requires_comparable_dates_or_zoned_times")
        (_, start, start_ns), (_, end, end_ns) = times
        seconds = Fraction((end - start) * 86400) if times[0][0] == "date" else Fraction((end - start) * 1000 + end_ns - start_ns, 10**9)
        result = seconds / unit.factor
        if result < 0 or kind == "integer" and result.denominator != 1:
            raise ValueError("invalid_duration_range_or_precision")
        with localcontext() as context:
            context.prec = 50
            return Decimal(result.numerator) / Decimal(result.denominator)

    return convert


def unit_conversion(params: dict, target: dict, kind: str) -> Callable:
    incoming = unit_id(params.get("from_unit"))
    outgoing = unit_id(params.get("to_unit"))
    source, destination = UNITS[incoming], UNITS[outgoing]
    if target.get("unit") is not None and unit_id(target["unit"]) != outgoing:
        raise ValueError("target_unit_mismatch")
    if source.dimension != destination.dimension or kind not in {"integer", "number", "decimal"}:
        raise ValueError("incompatible_unit_conversion")

    def convert(values):
        coordinate = (Fraction(decimal_value(values[0], text=True)) + source.offset) * source.factor
        converted = coordinate / destination.factor - destination.offset
        if converted.denominator == 1:
            return converted.numerator
        if kind == "integer":
            raise ValueError("non_integral_conversion")
        with localcontext() as context:
            context.prec = 50
            return Decimal(converted.numerator) / Decimal(converted.denominator)

    return convert


def enum_conversion(params: dict, target: dict, kind: str) -> Callable:
    codes = params.get("codes")
    if not isinstance(codes, dict) or not codes or len(codes) > 256:
        raise ValueError("invalid_codebook")
    if any(not isinstance(code, str) or not code or len(code) > 128 for code in codes):
        raise ValueError("invalid_codebook")
    if kind == "enum" and not target_domain(target, kind):
        raise ValueError("target_enum_required")
    for value in codes.values():
        validate_target(value, target, kind)

    def convert(values):
        key = code_key(values[0])
        if key not in codes:
            raise ValueError("code_unmapped")
        return codes[key]

    return convert


def split_conversion(params: dict) -> Callable:
    separator = params.get("separator")
    index = params.get("index")
    parts = params.get("parts")
    if not isinstance(separator, str) or not 1 <= len(separator) <= 12 or type(index) is not int or not 0 <= index < 32:
        raise ValueError("invalid_split")
    if parts is not None and (type(parts) is not int or not index < parts <= 32):
        raise ValueError("invalid_split")

    def convert(values):
        value = values[0]
        if not isinstance(value, str):
            raise ValueError("split_requires_text")
        tokens = value.split(separator, 32)
        if len(tokens) <= index or parts is not None and len(tokens) != parts or len(tokens) == 33:
            raise ValueError("split_shape_mismatch")
        return tokens[index]

    return convert


def concat_conversion(params: dict, kind: str) -> Callable:
    separator = params.get("separator", "")
    if not isinstance(separator, str) or len(separator) > 12 or kind not in {"text", "enum"}:
        raise ValueError("invalid_concat")

    def convert(values):
        tokens = [kind_value(value, "text", coerce=True) for value in values]
        return separator.join(tokens)

    return convert


def bucket_conversion(params: dict, kind: str) -> Callable:
    boundaries, labels = params.get("boundaries"), params.get("labels")
    if (kind not in {"text", "enum"} or not isinstance(boundaries, list) or not 1 <= len(boundaries) <= 24
            or not isinstance(labels, list) or len(labels) != len(boundaries) + 1
            or any(not isinstance(label, str) or not 1 <= len(label.strip()) <= 80 for label in labels)
            or len(set(labels)) != len(labels)):
        raise ValueError("invalid_group_buckets")
    points = [decimal_value(value, text=True) for value in boundaries]
    if points != sorted(set(points)):
        raise ValueError("non_increasing_group_boundaries")

    def convert(values):
        return labels[bisect_right(points, decimal_value(values[0], text=True))]

    return convert


def period_conversion(params: dict, kind: str) -> Callable:
    digits = {"year": 4, "month": 7, "day": 10}.get(params.get("grain")) if isinstance(params.get("grain"), str) else None
    if not digits or kind != "text":
        raise ValueError("invalid_group_period")

    def convert(values):
        value = values[0].strip() if isinstance(values[0], str) else None
        if not value or len(value) > 64 or not time_parts(value):
            raise ValueError("group_period_requires_iso_date_or_timestamp")
        return value[:digits]

    return convert


def target_atom(value, kind: str):
    return (Decimal, decimal_value(value, text=True)) if kind == "decimal" else canonical_atom(value)


def target_domain(target: dict, kind: str):
    values = target.get("enum", target.get("values", ()))
    if values is None:
        return frozenset()
    if not isinstance(values, (list, tuple)) or len(values) > 256:
        raise ValueError("invalid_target_domain")
    return frozenset(target_atom(kind_value(value, kind), kind) for value in values)


def validate_target(value, target: dict, kind: str, *, coerce: bool = False, domain=None):
    if value is None:
        if target.get("nullable", False) is True:
            return None
        raise ValueError("missing_input")
    value = kind_value(value, kind, coerce=coerce)
    # Coercions must still return the requested physical type.
    if kind == "boolean" and type(value) is not bool:
        raise ValueError("target_type_mismatch")
    domain = target_domain(target, kind) if domain is None else domain
    if domain and target_atom(value, kind) not in domain:
        raise ValueError("outside_target_domain")
    if kind in {"integer", "number", "decimal"}:
        lower, upper = target.get("minimum"), target.get("maximum")
        if lower is not None or upper is not None:
            actual = decimal_value(value, text=True)
            if lower is not None and actual < decimal_value(lower, text=True):
                raise ValueError("below_target_range")
            if upper is not None and actual > decimal_value(upper, text=True):
                raise ValueError("above_target_range")
    return value


MAPPING_PARAMETERS = {
    "copy": set(), "cast": set(), "unit": {"from_unit", "to_unit"}, "enum": {"codes"},
    "split": {"separator", "index", "parts"}, "concat": {"separator"},
    "bucket": {"boundaries", "labels"}, "period": {"grain"},
    "scaled_product": {"input_units", "output_unit", "scale_power"}, "elapsed": {"unit"},
}


def compile_mapping(mapping: dict, target: dict) -> Callable:
    """Compile a typed transform and its explicitly declared output contract."""
    if not isinstance(mapping, dict) or not isinstance(target, dict):
        raise ValueError("invalid_mapping")
    op, target_id = mapping.get("op"), target.get("name", target.get("id"))
    if not isinstance(op, str) or op not in MAPPING_PARAMETERS or mapping.get("target") != target_id or not target_id:
        raise ValueError("invalid_mapping_target_or_operation")
    unit = target.get("unit")
    if unit is not None and (not isinstance(unit, str) or not unit.strip()):
        raise ValueError("invalid_target_unit")
    inputs, params = mapping.get("inputs"), mapping.get("params", {})
    if not isinstance(params, dict) or set(params) - MAPPING_PARAMETERS[op]:
        raise ValueError("invalid_mapping_parameters")
    if not isinstance(inputs, (list, tuple)):
        raise ValueError("invalid_mapping_inputs")
    size = len(inputs)
    expected = {"concat": range(2, 9), "scaled_product": (2,), "elapsed": (2,)}.get(op, (1,))
    if size not in expected:
        raise ValueError("invalid_mapping_arity")
    kind = target_kind(target)
    domain = target_domain(target, kind)
    if kind == "enum" and not domain:
        raise ValueError("target_enum_required")
    if op == "unit":
        operation = unit_conversion(params, target, kind)
    elif op == "enum":
        operation = enum_conversion(params, target, kind)
    elif op == "split":
        operation = split_conversion(params)
    elif op == "concat":
        operation = concat_conversion(params, kind)
    elif op == "bucket":
        operation = bucket_conversion(params, kind)
    elif op == "period":
        operation = period_conversion(params, kind)
    elif op == "scaled_product":
        operation = scaled_product(params, target, kind)
    elif op == "elapsed":
        operation = elapsed(params, target, kind)
    else:
        def operation(values):
            return values[0]

    coerce = op in {"cast", "split", "unit", "scaled_product", "elapsed"}

    def apply(values):
        if len(values) != size:
            raise ValueError("invalid_mapping_arity")
        missing = any(value is None or isinstance(value, str) and not value.strip() for value in values)
        value = None if missing else operation(values)
        return validate_target(value, target, kind, coerce=coerce, domain=domain)

    return apply


def transform_value(mapping: dict, values: list, target: dict):
    """Execute a single frozen row; invalid input raises a concise ValueError."""
    return compile_mapping(mapping, target)(values)
