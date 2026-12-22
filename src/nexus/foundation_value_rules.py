"""Evidence-backed refinements of already standardized data."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import ast
import json
import re
from typing import Any, Mapping

from .ontology_normalization import decimal_number, normalize_date


@dataclass(frozen=True, slots=True)
class ValueRuleChange:
    raw: Any
    value: str
    rule: str
    evidence: Mapping[str, Any]


def date_projection(raw, *, allow_interval_start=False):
    """Project ISO partial dates only under an explicit export policy."""
    text = str(raw).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}[ T]", text):
        try:
            datetime.fromisoformat(text)
        except ValueError:
            return None
    parsed = normalize_date(raw)
    if parsed is None:
        return None
    if len(parsed) == 10:
        return ValueRuleChange(raw, parsed, "date_exact", {"precision": "day"})
    if not allow_interval_start:
        return None
    if len(parsed) == 4:
        start = date(int(parsed), 1, 1)
        end = date(start.year + 1, 1, 1) if start.year < 9999 else None
        precision = "year"
    else:
        start = date.fromisoformat(parsed + "-01")
        if start.month != 12:
            end = date(start.year, start.month + 1, 1)
        else:
            end = date(start.year + 1, 1, 1) if start.year < 9999 else None
        precision = "month"
    return ValueRuleChange(raw, start.isoformat(), "date_interval_start",
                           {"precision": precision, "earliest": start.isoformat(),
                            "end_exclusive": end.isoformat() if end else None})


_CONTINUATION_GLYPHS = bytes(range(0x80, 0xC0)).decode("cp1252", errors="ignore")
MOJIBAKE = re.compile(rf"(?:[ÃÂâï][\x80-\xbf{re.escape(_CONTINUATION_GLYPHS)}])")
PUNCTUATION = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "…": "..."})


def repair_text_encoding(text, *, ascii_punctuation=False):
    """Repair a reversible UTF-8 decode with strictly fewer corruption markers."""
    if not isinstance(text, str):
        return None
    original = text
    for _ in range(2):
        before = len(MOJIBAKE.findall(text))
        if not before:
            break
        for encoding in ("cp1252", "latin-1"):
            try:
                repaired = text.encode(encoding).decode("utf-8")
            except UnicodeError:
                continue
            if len(MOJIBAKE.findall(repaired)) < before:
                text = repaired
                break
        else:
            break
    if text == original:
        return None
    return text.translate(PUNCTUATION) if ascii_punctuation else text


def canonical_text_list(raw, *, ascii_punctuation=False, repair=True):
    """Decode flat text arrays while honoring order and keeping repeated items."""
    if isinstance(raw, str):
        text = raw.strip()
        if not text.startswith("[") or len(text) > 65_536:
            return None
        try:
            values = json.loads(text)
        except ValueError:
            try:
                node = ast.parse(text, mode="eval").body
            except (SyntaxError, ValueError, MemoryError):
                return None
            if not isinstance(node, ast.List) or not all(isinstance(x, ast.Constant) for x in node.elts):
                return None
            values = [entry.value for entry in node.elts]
    else:
        values = raw
    if not isinstance(values, list) or len(values) > 512 or not all(isinstance(x, str) for x in values):
        return None
    if repair:
        values = [repair_text_encoding(item, ascii_punctuation=ascii_punctuation) or item for item in values]
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


_INCH = r"""(?:"|''|″|inches\b|inch\b|in\b)"""
_FORM_FACTOR = re.compile(rf"(?P<size>[1-9]\d?\.\d)\s*(?:-\s*)?{_INCH}", re.I)
_CONNECTION = re.compile(r"\b(?:USB\s*-?\s*(?:Type\s*-?\s*)?|Type\s*-?\s*)([ABC])\b", re.I)
_BUS = re.compile(r"(?P<family>SATA|SAS)\s*(?P<qualifier>(?:I{1,3}|[123])|(?:1\.5|3(?:\.0)?|6(?:\.0)?|12(?:\.0)?|24(?:\.0)?)\s*(?:Gb/s|Gbps))", re.I)
_USB_EQUIVALENT = re.compile(r"USB\s*(?:3\.0|3\.[12]\s+Gen\s*1)(?:\s*\(USB\s*3\.0\))?", re.I)


def canonical_hardware_form(text, forms, *, compound=False):
    """Normalize notation without discarding an interface or physical variant."""
    match = _FORM_FACTOR.match(text) if compound else _FORM_FACTOR.fullmatch(text)
    if match and f"{match['size']}-inch" in forms:
        suffix = text[match.end():]
        if not suffix or suffix.startswith(" "):
            return f"{match['size']}-inch{suffix}"
    if not compound:
        if f"{text}-inch" in forms:
            return f"{text}-inch"
        if match := re.fullmatch(r"(M\.2)\s*\((22\d{2,3})\)", text, re.I):
            if "M.2" in forms:
                return f"M.2 {match[2]}"
        if match := re.fullmatch(r"(single|dual|triple)-slot", text, re.I):
            return f"{match[1].capitalize()} Slot"
    return None


def canonical_hardware_interface(text):
    """Normalize USB connector names, including mixed interface descriptions."""
    return _CONNECTION.sub(lambda match: f"USB Type-{match[1].upper()}", text)


def canonical_hardware_bus(text, families):
    """Project recognized SATA/SAS specifications to a requested family."""
    if "USB" in families and _USB_EQUIVALENT.fullmatch(text):
        return "USB 3.0"
    if match := _BUS.fullmatch(text):
        family = match["family"].upper()
        if family in families:
            return family
    return None


def canonical_colors(text):
    """Canonicalize separators and case for simple labels without translating them."""
    if not re.fullmatch(r"[A-Za-z ]+(?:\s*[,/+;]\s*[A-Za-z ]+)*", text):
        return None
    parts = [" ".join(part.split()) for part in re.split("[,/+;]", text)]
    return "/".join(part.title() if part.islower() or part.isupper() else part for part in parts)


_STORAGE = re.compile(r"(?<![\w.])([0-9]+(?:[.,][0-9]{1,2})?)\s*[- ]?\s*(MiB|GiB|TiB|MB|GB|TB)(?![\w/])")
_STORAGE_TO_GB = {"MiB": Decimal(1) / 1024, "GiB": Decimal(1), "TiB": Decimal(1024),
                  "MB": Decimal(".001"), "GB": Decimal(1), "TB": Decimal(1000)}


def corroborated_storage_scale(raw, context, *, video_memory=False):
    """Resolve scale only with agreement from explicit quantities in the same record.

    A catalog may use a bare value in its native unit. Only known decimal or
    binary scale factors are considered. Multiple inconsistent quantities
    abstain, including contradictory values between fields.
    """
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(raw).strip()):
        return None
    amount = decimal_number(str(raw).strip())
    if not amount:
        return None
    evidence = {}
    for location, text in context.items():
        if not isinstance(text, str):
            continue
        explicit = set()
        for numeral, unit in _STORAGE.findall(text):
            number = decimal_number(numeral)
            if number:
                explicit.add(number * _STORAGE_TO_GB[unit])
        if explicit:
            evidence[location] = explicit
    quantities = set().union(*evidence.values())
    if len(quantities) != 1:
        return None
    target = next(iter(quantities))
    scales = (Decimal(".001"), Decimal(1) / 1024) if video_memory else (Decimal(1000), Decimal(1024), Decimal(1000) / 1024)
    factor = target / amount
    if factor in scales:
        return target, {"source_fields": tuple(evidence), "factor": str(factor), "unit": "GB"}
    return None
