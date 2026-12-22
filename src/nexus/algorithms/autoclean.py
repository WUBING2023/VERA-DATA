"""AutoDC portable scope and type inference, ported from cleaner and typed_repairs.

This module only plans a fixed set of operations. Never accept code or an
expression string from a person, a rule store, or a model for execution.
"""
from collections import Counter, defaultdict
from datetime import date, timezone
import re
import unicodedata
from dateutil.parser import parse

ENGINE = {"facets": [], "mode": "row-based"}


def text_transform(column, expression):
    return {"op": "core/text-transform", "description": f"Transform {column}", "engineConfig": ENGINE,
            "columnName": column, "expression": expression, "onError": "keep-original",
            "repeat": False, "repeatCount": 1}


def mass_edit(column, replacements):
    return {"op": "core/mass-edit", "description": f"Normalize variants in {column}", "engineConfig": ENGINE,
            "columnName": column, "expression": "value", "edits": replacements}


NUMBER = re.compile(r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?\Z")
PLAIN_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\Z")
DATE = re.compile(r"(?:[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}|[0-9]{1,2}[-/][0-9]{1,2}[-/][0-9]{2,4})(?:(?:T| )[0-9: .+\-Z]+)?\Z")
ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
STOP = set("a an and any as at based by did does each for from had has how in is it of on or per the to was were what which with year".split())
CATEGORY = set("category city county gender status state type class carrier airline region owner result service risk label color".split())
IDENTIFIER = set("id zip postal code phone fips url email address".split())
MEASUREMENT = set("amount charge price count total cost mean average number quantity volume height weight length duration rate".split())
ALIASES = (
    {"src", "carrier", "airline"}, {"date", "day", "time", "year"},
    {"amount", "funding", "dollar", "price", "cost"}, {"job", "employment", "position"},
    {"organization", "sponsor", "owner"}, {"quantity", "count", "number"},
)


def canonical_token(token):
    if token.endswith("ies") and len(token) > 3:
        return token[:-3] + "y"
    if token.endswith("s") and not token.endswith(("ss", "us", "is", "fips")) and len(token) > 3:
        return token[:-1]
    return token


def words(value):
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    split = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", split)
    return {canonical_token(w) for w in re.findall(r"[a-z0-9]+", split.casefold())}


def tidy_number(value):
    value = value.strip()
    if PLAIN_NUMBER.fullmatch(value):
        return value
    text = re.sub(r"(?i)^(?:USD|EUR|GBP|CAD|AUD)\s*|\s*(?:USD|EUR|GBP|CAD|AUD)$", "", value).strip()
    text = re.sub(r"^([$€£])\s*", "", text)
    if NUMBER.fullmatch(text):
        return text.replace(",", "")
    return None


def skeleton(value):
    parts = unicodedata.normalize("NFKC", value).casefold()
    return "".join(c for c in parts if c.isalnum())


def replacements(pairs):
    target = defaultdict(list)
    for source, dest in sorted(pairs.items()):
        if source != dest:
            target[dest].append(source)
    return [{"from": values, "fromBlank": False, "fromError": False, "to": value}
            for value, values in sorted(target.items())]


def category_edits(values):
    counts = Counter(values)
    groups = defaultdict(list)
    for value in counts:
        key = skeleton(value)
        if len(key) >= 4:
            groups[key].append(value)
    swaps = {}
    for variants in groups.values():
        if len(variants) < 2:
            continue
        ranked = sorted(variants, key=lambda text: (-counts[text], text))
        canonical, other = ranked[:2]
        if counts[canonical] > counts[other]:
            swaps.update({value: canonical for value in ranked[1:]})
    return replacements(swaps)


def profile_operations(column, values):
    values = [value for value in values if value.strip()]
    if not values:
        return []
    header_terms = words(column)
    clean = [v.strip() for v in values]
    operations = []
    if clean != values:
        operations.append(text_transform(column, "value.trim()"))
    # Preserve identifier strings and leading zeros.
    if header_terms.intersection(IDENTIFIER):
        return operations
    if header_terms.intersection({"date", "time", "timestamp"}) and sum(bool(DATE.fullmatch(v)) for v in clean) >= .6 * len(clean):
        if any(not ISO.fullmatch(v) for v in clean):
            operations.append(text_transform(column, "value.toDate()"))
        return operations
    parsed = {v: tidy_number(v) for v in set(clean)}
    known_measure = bool(header_terms.intersection(MEASUREMENT))
    numeric_support = sum(parsed[v] is not None for v in clean) / len(clean)
    if numeric_support >= (.55 if known_measure else .85):
        edits = replacements({v: converted for v, converted in parsed.items() if converted is not None})
        if edits:
            operations.append(mass_edit(column, edits))
            operations.append(text_transform(column, "value.toNumber()"))
        return operations
    if header_terms.intersection(CATEGORY):
        eligible = [v for v in clean if any(c.isalpha() for c in v)]
        uppercase = sum(v.isupper() for v in eligible)
        if eligible and len(eligible) > uppercase >= .5 * len(eligible):
            operations.append(text_transform(column, "value.toUppercase()"))
            clean = [v.upper() for v in clean]
        edits = category_edits(clean)
        if edits:
            operations.append(mass_edit(column, edits))
    return operations


DECIMAL_WITH_UNIT = re.compile(r"([+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?)\s+([A-Za-z]{2,20})\.?\Z")
DATE_PREFIX = re.compile(r"(\d{1,4})([-/.])(\d{1,2})\2(\d{1,4})(?=\s|[Tt]|\Z)")
NAMED_MONTH = re.compile(r"(?:[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})(?=\s|\Z)")
PLAIN_YEAR = re.compile(r"(?:1[5-9]\d\d|20\d\d|21\d\d)(?:\.0+)?\Z")
TEMPORAL = {"date", "time", "timestamp", "start", "end", "first", "last", "appeared", "year"}


def unit_stem(unit):
    value = unit.casefold()
    if value.endswith(("shes", "ches", "xes", "zes", "sses")):
        return value[:-2]
    return canonical_token(value)


def numeric_unit(value, header):
    parsed = tidy_number(value)
    if parsed is not None:
        return parsed
    match = DECIMAL_WITH_UNIT.fullmatch(value)
    if match and unit_stem(match[2]) in header:
        return match[1].replace(",", "")
    return None


def date_order(values):
    evidence = set()
    for value in values:
        match = DATE_PREFIX.match(value)
        if match and len(match[1]) <= 2 and len(match[4]) == 4:
            first, second = int(match[1]), int(match[3])
            if first > 12 >= second:
                evidence.add(True)
            elif second > 12 >= first:
                evidence.add(False)
    return evidence.pop() if len(evidence) == 1 else None


def date_value(value, preferred_order):
    match = DATE_PREFIX.match(value)
    year_first = False
    day_first = False
    if match:
        year_first = len(match[1]) == 4 and len(match[4]) <= 2
        if year_first:
            try:
                date(int(match[1]), int(match[3]), int(match[4]))
            except ValueError:
                return None
        else:
            if len(match[4]) != 4 or len(match[1]) > 2:
                return None
            first, second = int(match[1]), int(match[3])
            if first <= 12 and second <= 12 and first != second and preferred_order is None:
                return None
            day_first = first > 12 or (first <= 12 and second <= 12 and preferred_order is True)
    elif NAMED_MONTH.match(value) is None:
        return None
    try:
        parsed = parse(value, yearfirst=year_first, dayfirst=day_first, fuzzy=False)
    except (OverflowError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def compiled_operations(column, initial, after_trim, parsed, expression):
    changes = replacements({v: dest for v, dest in parsed.items() if dest is not None})
    steps = [text_transform(column, "value.trim()")] if after_trim != initial else []
    if changes:
        steps.extend([mass_edit(column, changes), text_transform(column, expression)])
    return steps


def select_type(column, values):
    present = [v for v in values if v.strip()]
    normalized = [v.strip() for v in present]
    terms = words(column)
    if not present or terms.intersection(IDENTIFIER):
        return profile_operations(column, values)
    if terms.intersection(TEMPORAL):
        order = date_order(normalized)
        dates = {v: date_value(v, order) for v in set(normalized)}
        n_years = sum(bool(PLAIN_YEAR.fullmatch(v)) for v in normalized)
        if n_years >= .55 * len(normalized):
            year_edits = {v: str(date.year) for v, date in dates.items() if date is not None}
            if year_edits:
                return compiled_operations(column, present, normalized, year_edits, "value.toNumber()")
        elif sum(dates[v] is not None for v in normalized) >= .6 * len(normalized):
            formatted = {v: dt.isoformat().replace("+00:00", "Z") for v, dt in dates.items() if dt is not None}
            return compiled_operations(column, present, normalized, formatted, "value.toDate()")
    numeric_edits = {v: numeric_unit(v, terms) for v in set(normalized)}
    recognized = sum(numeric_edits[v] is not None for v in normalized)
    if recognized >= .65 * len(normalized) and any(w is not None and v != w for v, w in numeric_edits.items()):
        return compiled_operations(column, present, normalized, numeric_edits, "value.toNumber()")
    return profile_operations(column, values)
