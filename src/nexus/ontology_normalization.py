"""Conservative conversions whose dimensional or taxonomy evidence is explicit."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re


NUMERIC = re.compile(r"^([-+]?\d[\d,. ]*)(?:\s*([^\d\s].*))?$")
UNITS = {
    "mm": ("length", "1"), "cm": ("length", "10"), "m": ("length", "1000"),
    "in": ("length", "25.4"), "inch": ("length", "25.4"), "inches": ("length", "25.4"),
    '"': ("length", "25.4"), "g": ("mass", "1"), "kg": ("mass", "1000"),
    "lb": ("mass", "453.59237"), "lbs": ("mass", "453.59237"),
    "GB": ("storage", "1"), "TB": ("storage", "1000"), "MB": ("storage", "0.001"),
    "MB/s": ("rate", "1"), "GB/s": ("rate", "1000"), "Mbps": ("rate", "0.125"),
    "Gbps": ("rate", "125"), "MBps": ("rate", "1"), "GBps": ("rate", "1000"),
    "s": ("time", "1"), "sec": ("time", "1"), "seconds": ("time", "1"),
    "min": ("time", "60"), "minutes": ("time", "60"), "ms": ("time", "0.001"),
    "USD": ("currency_usd", "1"), "USD million": ("currency_usd", "1000000"),
    "million USD": ("currency_usd", "1000000"), "USD billion": ("currency_usd", "1000000000"),
    "billion USD": ("currency_usd", "1000000000"),
}


def documented_unit(value):
    text = " ".join(str(value).strip().split())
    if text in UNITS:
        return text
    # Capitalization is meaningful for bit/byte throughput.
    aliases = {"millimeters": "mm", "millimetres": "mm", "centimeters": "cm", "grams": "g",
               "kilograms": "kg", "us dollars": "USD", "usd": "USD", "billion us dollars": "billion USD"}
    return aliases.get(text.casefold())


def decimal_number(value):
    text = value.strip().replace("\u00a0", " ").replace("\u202f", " ")
    if " " in text:
        if not re.fullmatch(r"[-+]?\d{1,3}(?: \d{3})+(?:[.,]\d+)?", text):
            return None
        text = text.replace(" ", "")
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind(".") and re.fullmatch(r"[-+]?\d{1,3}(?:\.\d{3})+,\d+", text):
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"[-+]?\d{1,3}(?:,\d{3})+\.\d+", text):
            text = text.replace(",", "")
        else:
            return None
    elif "," in text:
        if re.fullmatch(r"[-+]?\d{1,3}(?:,\d{3}){2,}", text):
            text = text.replace(",", "")
        elif text.count(",") == 1 and len(text.rsplit(",", 1)[1]) != 3:
            text = text.replace(",", ".")
        else:
            return None
    try:
        result = Decimal(text)
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def normalize_quantity(value, target_unit, documented_source=None):
    text = str(value).strip()
    if target_unit == "s" and re.fullmatch(r"\d{1,4}:\d{2}(?::\d{2})?", text):
        parts = [int(part) for part in text.split(":")]
        if all(part < 60 for part in parts[1:]):
            return Decimal(sum(part * 60 ** i for i, part in enumerate(reversed(parts))))
        return None
    match = NUMERIC.fullmatch(text)
    if not match:
        return None
    magnitude = decimal_number(match[1])
    if magnitude is None:
        return None
    explicit = match[2].strip() if match[2] else None
    source = documented_unit(explicit) if explicit else documented_source
    if explicit and source is None:
        return None
    if not source:
        return magnitude
    if target_unit is None:
        return None
    category, scale = UNITS[source]
    target_category, target_scale = UNITS[target_unit]
    return magnitude * Decimal(scale) / Decimal(target_scale) if category == target_category else None


def normalize_date(value):
    text = str(value).strip()
    if re.fullmatch(r"\d{4}(-\d{2})?", text):
        if len(text) == 4 and int(text) > 0 or len(text) == 7 and 1 <= int(text[5:]) <= 12 and int(text[:4]) > 0:
            return text
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[ T])", text):
        try:
            return date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            return None
    if match := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text):
        a, b, year = map(int, match.groups())
        if a <= 12 and b <= 12 and a != b:
            return None
        month, day = (b, a) if a > 12 else (a, b)
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    for fmt in ("%Y/%m/%d", "%Y.%m.%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%B %d %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None
