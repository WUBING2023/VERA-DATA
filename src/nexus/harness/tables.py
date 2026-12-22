"""Small flat-snapshot tool pack. Input field bindings come from an approved task."""
import re
from datetime import date

from ..contracts import Link, Snapshot
from ..foundation_value_rules import date_projection
from ..foundation_values import FieldPolicy, fuse_observations, transform_observation
from ..relationships import compatible, resolve
from ..sources import profile, typed
from ..store import canonical
from .analysis import accept_analysis, analysis_tools, expected_summary
from .binding import bound_task
from .contracts import Lookup, TableTask
from .runtime import Audit, Tool, run


def _rows(snapshot):
    return [record["data"] for record in snapshot.records]


def _missing(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _check_flat(snapshot):
    for name, field in snapshot.fields.items():
        if field.path != (name,):
            raise ValueError("Only flat snapshots are supported.")
    for row in _rows(snapshot):
        if set(row) != snapshot.fields.keys() or any(
            row[k] is not None and not (f.type == "text" and isinstance(row[k], str))
            and not typed(row[k], f.type) for k, f in snapshot.fields.items()
        ):
            raise ValueError("Mismatched snapshot fields or types.")


def _profile(inputs, preset):
    summary = profile(Snapshot.model_validate(inputs["base"]))
    return {k: {"missing": f["missing_or_wrong_type"], "distinct": f["distinct"]}
            for k, f in summary["fields"].items()}


def _profile_check(snapshot, result):
    rows = _rows(snapshot)
    return result == {k: {"missing": sum(_missing(r[k]) for r in rows),
                          "distinct": len({r[k] for r in rows if not _missing(r[k])})}
                      for k in snapshot.fields}


def _normalize(inputs, preset):
    column = inputs["task"]["date_column"]
    rows = _rows(Snapshot.model_validate(inputs["base"]))
    for row in rows:
        if row[column] is not None:
            change = date_projection(row[column])
            if change is None:
                return None
            row[column] = change.value
    return rows


def _expected_dates(snapshot, column):
    """Independent date policy. No partial dates, time loss or ambiguous month/day."""
    result = []
    for row in _rows(snapshot):
        raw = row[column]
        if raw is None:
            result.append(row)
            continue
        text = raw.strip()
        if match := re.fullmatch(r"([0-9]{4})([-./])([0-9]{1,2})\2([0-9]{1,2})", text):
            year, month, day = map(int, match.group(1, 3, 4))
        elif match := re.fullmatch(r"([0-9]{1,2})([-./])([0-9]{1,2})\2([0-9]{4})", text):
            a, b, year = map(int, match.group(1, 3, 4))
            if a != b and max(a, b) <= 12:
                return None
            month, day = (b, a) if a > 12 else (a, b)
        else:
            return None
        try:
            result.append({**row, column: date(year, month, day).isoformat()})
        except ValueError:
            return None
    return result


def _date_audit(inputs, preset, result):
    column = inputs["task"]["date_column"]
    expected = _expected_dates(Snapshot.model_validate(inputs["base"]), column)
    if expected is None or result is None:
        return Audit(verified=True, usable=False, counts={"unsupported_date": 1})
    return Audit(verified=canonical(expected) == canonical(result), counts={"rows": len(expected)})


def _link(spec, left, right, preset):
    first, *rest = spec.keys
    return Link(left={"source": left.source, "field": first.left},
                right={"source": right.source, "field": first.right},
                pairs=tuple(rest) if preset == "composite" else (),
                cardinality="many_to_one", reason="Check declared identity boundaries")


def _unpack(inputs):
    return (Lookup.model_validate(inputs["task"]["lookup"]), Snapshot.model_validate(inputs["base"]),
            Snapshot.model_validate(inputs["reference"]))


def _probe(inputs, preset):
    spec, left, right = _unpack(inputs)
    result = resolve(left, right, _link(spec, left, right, preset))
    return {"positions": result.targets, "duplicates": result.right_duplicate_keys}


def _index(spec, left, right, keys):
    """Check using Python tuples independently of Nexus' Polars implementation."""
    index = {}
    duplicates = 0
    for i, row in enumerate(_rows(right)):
        key = tuple(row[p.right] for p in keys)
        if any(_missing(x) for x in key):
            continue
        duplicates += int(key in index)
        index[key] = i
    positions = [None if duplicates else index.get(tuple(row[p.left] for p in keys))
                 for row in _rows(left)]
    reference = _rows(right)
    conflicts = sum(any(_missing(row[p.left]) or row[p.left] != reference[i][p.right] for p in spec.keys)
                    for row, i in zip(_rows(left), positions, strict=True) if i is not None)
    # A duplicate invalidates this entire join. Unexamined rows are not unmatched rows.
    unmatched = 0 if duplicates else positions.count(None)
    empty_values = sum(i is not None and _missing(reference[i][spec.value]) for i in positions)
    return positions, duplicates, conflicts, unmatched, empty_values


def _probe_audit(inputs, preset, result):
    spec, left, right = _unpack(inputs)
    keys = spec.keys if preset == "composite" else spec.keys[:1]
    positions, duplicates, conflicts, unmatched, empty_values = _index(spec, left, right, keys)
    return Audit(verified=canonical(result) == canonical({"positions": positions, "duplicates": duplicates}),
                 usable=bool(positions) and not (duplicates or conflicts or unmatched or empty_values),
                 counts={"rows": len(positions), "missing": unmatched + empty_values,
                         "unmatched": unmatched, "empty_values": empty_values,
                         "not_evaluated": len(positions) if duplicates else 0,
                         "duplicates": duplicates, "scope_conflicts": conflicts})


def _enrich(inputs, preset):
    spec, left, right = _unpack(inputs)
    rows = inputs.get("normalized", _rows(left))
    reference = _rows(right)
    return [{**row, spec.target: reference[i][spec.value]}
            for row, i in zip(rows, inputs["link"]["positions"], strict=True)]


def _expected(task, left, right, output):
    if not (task.lookup or task.date_column or task.summary):
        return _profile_check(left, output)
    rows = _expected_dates(left, task.date_column) if task.date_column else _rows(left)
    if rows is None:
        return False
    if spec := task.lookup:
        positions, duplicates, conflicts, unmatched, empty_values = _index(spec, left, right, spec.keys)
        if not positions or duplicates or conflicts or unmatched or empty_values:
            return False
        reference = _rows(right)
        rows = [{**r, spec.target: reference[i][spec.value]} for r, i in zip(rows, positions, strict=True)]
        if spec.corroborate:
            if any(not _missing(r[spec.corroborate]) and r[spec.corroborate] != r[spec.target] for r in rows):
                return False
    if task.summary:
        rows = expected_summary(task.summary, rows)
    return rows is not None and canonical(rows) == canonical(output)


def _enrich_audit(inputs, preset, result):
    spec, left, right = _unpack(inputs)
    task = TableTask.model_validate(inputs["task"]).model_copy(update={"summary": None})
    if spec.corroborate:
        ref = _rows(right)
        conflicts = sum(not _missing(r[spec.corroborate]) and r[spec.corroborate] != ref[i][spec.value]
                        for r, i in zip(_rows(left), inputs["link"]["positions"], strict=True))
        if conflicts:
            return Audit(verified=result is None, usable=False, counts={"value_conflicts": conflicts})
    return Audit(verified=_expected(task, left, right, result), counts={"rows": len(left.records)})


def _fuse(inputs, preset):
    spec, left, right = _unpack(inputs)
    policy = FieldPolicy()
    reference = _rows(right)
    output = []
    for i, (row, j) in enumerate(zip(inputs.get("normalized", _rows(left)), inputs["link"]["positions"], strict=True)):
        prior = row[spec.corroborate]
        decision = fuse_observations([
            transform_observation(left.source, str(i), None if _missing(prior) else prior, policy),
            transform_observation(right.source, str(j), reference[j][spec.value], policy),
        ], policy)
        if decision.selected is None:
            return None
        output.append({**row, spec.target: decision.value})
    return output


def table_tools(task):
    methods = {"single": "One exact key, verify all declared boundaries"}
    if task.lookup and len(task.lookup.keys or task.lookup.discover_by) > 1:
        methods["composite"] = "All declared key pairs, exact many-to-one"
    pair = ("base", "reference", "task")
    source = "enriched" if task.lookup else "normalized" if task.date_column else "base"
    fusion = task.lookup and task.lookup.corroborate
    return [
        Tool("profile_table", "1", "Count distinct and missing values", ("base",), "profile",
             "read_frozen", {"default": "Full snapshot"}, _profile,
             lambda inputs, p, out: Audit(verified=_profile_check(Snapshot.model_validate(inputs["base"]), out))),
        Tool("normalize_date", "1", "Normalize one approved date field", ("base", "task"), "normalized",
             "transform", {"strict": "Full numeric dates only"}, _normalize, _date_audit),
        Tool("measure_link", "2", "Verify key uniqueness, coverage and scope", pair, "link",
             "read_frozen", methods, _probe, _probe_audit,
             direct_preset="composite" if "composite" in methods else None),
        Tool("fuse_values" if fusion else "append_lookup", "1",
             "Require agreement between sources" if fusion else "Append a verified attribute without changing row grain",
             pair + ("link",) + (("normalized",) if task.date_column else ()), "enriched",
             "transform", {"exact": "One value per input row"}, _fuse if fusion else _enrich, _enrich_audit),
        *analysis_tools(source, bind=bool(task.lookup and task.lookup.discover_by)),
    ]


def run_table(task: TableTask, base: Snapshot, reference: Snapshot | None = None, *,
              scope, allowed, writable: frozenset[str], policy=None, max_steps=8, extra_tools=()):
    """Trusted host binds authorized snapshots, output whitelist, scope and effect grants."""
    if "read_frozen" not in allowed:
        raise ValueError("Snapshot read permission required.")
    # A delta compares two authorized snapshots by position. Discovery and
    # lookup bind by source name, so they still require distinct sources.
    if task.needs_reference and (reference is None or reference is base or
                                 (not task.compare_by and reference.source == base.source)):
        raise ValueError("A distinct authorized reference is required.")
    base = base.model_copy(deep=True)
    task = task.model_copy(deep=True)
    _check_flat(base)
    inputs = {"base": base.model_dump(mode="json"), "task": task.model_dump(mode="json")}
    goal = "profile"
    if col := task.date_column:
        if col not in writable or col not in base.fields or base.fields[col].type != "text":
            raise ValueError("An approved text column is required.")
        goal = "normalized"
    if task.needs_reference:
        reference = reference.model_copy(deep=True)
        _check_flat(reference)
        inputs["reference"] = reference.model_dump(mode="json")
    if spec := task.lookup:
        if (spec.target not in writable or spec.target in base.fields or spec.value not in reference.fields
                or any(k.left == task.date_column for k in spec.keys)
                or (spec.keys and not compatible(base, reference, _link(spec, base, reference, "composite")))):
            raise ValueError("Unauthorized target or incompatible key/attribute binding.")
        if spec.corroborate and (spec.corroborate not in base.fields or spec.corroborate == task.date_column
                                 or base.fields[spec.corroborate].type != "text"
                                 or reference.fields[spec.value].type != "text"):
            raise ValueError("Fusion requires comparable text fields.")
        if spec.discover_by:
            # Only a verified discovery step can supply the task consumed by downstream tools.
            inputs["intent"] = inputs.pop("task")
        goal = "enriched"
    if task.summary:
        kinds = {k: f.type for k, f in base.fields.items()}
        if task.lookup:
            kinds[task.lookup.target] = reference.fields[task.lookup.value].type
        if (kinds.get(task.summary.group) not in {"integer", "text"}
                or task.summary.sum_integer and kinds.get(task.summary.sum_integer) != "integer"):
            raise ValueError("Expected a group key and optional integer amount.")
        goal = "summary"
    if task.compare_by:
        kinds = {k: (f.type, f.namespace) for k, f in base.fields.items()}
        if (kinds != {k: (f.type, f.namespace) for k, f in reference.fields.items()}
                or task.compare_by not in kinds or kinds[task.compare_by][0] not in {"integer", "text"}):
            raise ValueError("Expected comparable snapshots with a shared identifier.")
        goal = "delta"
    if task.discover:
        goal = "suggestions"

    def accept(value):
        if task.discover or task.compare_by:
            return accept_analysis(task, inputs, value)
        expected = bound_task(task, base, reference)
        return expected is not None and _expected(expected, base, reference, value)

    return run(tools=[*table_tools(task), *extra_tools], inputs=inputs, goal=goal, scope=scope, allowed=allowed,
               policy=policy, max_steps=max_steps, accept=accept)
