"""Small portable adaptations. Provenance and scope are recorded in docs/agent-harness/open.md."""
import re
from collections import Counter

from ..store import canonical
from .runtime import Audit, Tool


def _values(table, field):
    return [row["data"][field] for row in table["records"]]


def _present(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _pairs(data):
    base, *others = data["tables"]
    col = data["params"]["column"]
    field = base["fields"][col]
    for index, other in enumerate(others, 1):
        for name, candidate in other["fields"].items():
            ns, other_ns = field["namespace"], candidate["namespace"]
            if field["type"] != candidate["type"] or (ns and other_ns and ns != other_ns):
                continue
            yield index, name, bool(ns and ns == other_ns)


def _rank(data, preset):
    # LakeBench feedback.Geometry.compatibility: value intersection / union.
    tables = data["tables"]
    left = set(filter(_present, _values(tables[0], data["params"]["column"])))
    matches = []
    for index, name, declared in _pairs(data):
        right = set(filter(_present, _values(tables[index], name)))
        shared = len(left & right)
        if shared:
            matches.append({"input": index, "column": name, "declared": declared, "shared": shared,
                            "union": len(left) + len(right) - shared})
    return sorted(matches, key=_order)[:10]


def _order(item):
    return (-int(item["declared"]), -item["shared"] / item["union"], item["input"], item["column"])


def _rank_audit(data, preset, output):
    tables = data["tables"]
    lhs = Counter(v for v in _values(tables[0], data["params"]["column"]) if _present(v))
    expected = []
    for i, name, declared in _pairs(data):
        rhs = Counter(v for v in _values(tables[i], name) if _present(v))
        common = sum(key in lhs for key in rhs)
        if common:
            expected.append(dict(input=i, column=name, declared=declared, shared=common,
                                 union=len(lhs.keys() | rhs.keys())))
    return Audit(verified=canonical(output) == canonical(sorted(expected, key=_order)[:10]),
                 counts={"candidates": len(expected), "sources": len(tables) - 1})


rank_links = Tool("rank_links", "1", "Rank declared roles and distinct value overlap across sources",
                  ("tables", "params"), "ranking", "read_frozen", {"jaccard": "Exact nonblank overlap"},
                  _rank, _rank_audit)


def _integer(data, preset):
    # AutoDCWorkflow cleaner.tidy_number narrowed to unambiguous integer quantities.
    col, target = data["params"]["column"], data["params"]["target"]
    result = []
    for record in data["tables"][0]["records"]:
        row = record["data"]
        text = row[col].strip() if isinstance(row[col], str) else ""
        if len(text) > 26 or not re.fullmatch(r"[+-]?(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)", text):
            return None
        value = int(text.replace(",", ""))
        if not -(2**63) <= value < 2**63:
            return None
        result.append({**row, target: value})
    return result or None


def _integer_audit(data, preset, output):
    col, target = data["params"]["column"], data["params"]["target"]
    records = data["tables"][0]["records"]
    expected = []
    invalid = 0
    for record in records:
        row = record["data"]
        text = row[col].strip() if isinstance(row[col], str) else ""
        try:
            if not text or len(text) > 26 or not text.isascii():
                raise ValueError
            number = int(text.replace(",", ""))
            sign = text[0] if text[0] in "+-" else ""
            if (not -(2**63) <= number < 2**63 or
                    text not in (sign + str(abs(number)), sign + format(abs(number), ","))):
                raise ValueError
        except ValueError:
            invalid += 1
            continue
        expected.append({**row, target: number})
    usable = bool(records) and not invalid
    return Audit(verified=canonical(output) == canonical(expected if usable else None), usable=usable,
                 counts={"rows": len(records), "invalid": invalid})


parse_integer = Tool("parse_integer", "1", "Append an exact integer quantity; preserve all original cells",
                     ("tables", "params"), "parsed", "transform",
                     {"strict": "Whole column, optional thousands commas, no unit conversion"},
                     _integer, _integer_audit)


def _label(value):
    # MaDI games_role_fusion_1202.{key,modal}, preserving non-Latin letters and digits.
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKC", value or "").casefold() if c.isalnum())


def _votes(row, params):
    return [row[params[k]] for k in ("first", "second", "third")]


def _modal(data, preset):
    result = []
    params = data["params"]
    for record in data["tables"][0]["records"]:
        row = record["data"]
        values = _votes(row, params)
        counts = Counter(filter(None, map(_label, values)))
        winner = next((k for k, n in counts.items() if n >= 2), None)
        if winner is None:
            return None
        selected = next(v for v in values if _label(v) == winner)
        result.append({**row, params["target"]: selected})
    return result or None


def _modal_audit(data, preset, output):
    params = data["params"]
    records = data["tables"][0]["records"]
    conflicts, expected = 0, []
    for record in records:
        row = record["data"]
        values = _votes(row, params)
        keys = list(map(_label, values))
        matches = [v for v, key in zip(values, keys, strict=True) if key and keys.count(key) >= 2]
        if not matches:
            conflicts += 1
        else:
            expected.append({**row, params["target"]: matches[0]})
    usable = bool(records) and not conflicts
    return Audit(verified=canonical(output) == canonical(expected if usable else None), usable=usable,
                 counts={"rows": len(records), "no_majority": conflicts})


vote_labels = Tool("vote_labels", "1", "Append first spelling with two of three agreeing label fields",
                   ("tables", "params"), "voted", "transform",
                   {"majority": "Text labels only. Reject the whole batch on lack of consensus."},
                   _modal, _modal_audit)
