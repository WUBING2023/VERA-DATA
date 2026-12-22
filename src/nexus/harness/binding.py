"""Bind a permitted identity to concrete fields on two authorized projections."""
from collections import defaultdict

from ..contracts import KeyPair, Link, Snapshot
from ..relationships import compatible
from ..store import canonical
from .contracts import TableTask
from .runtime import Audit, Tool


def _resolve(task, base, reference):
    """A namespace is a host declaration. Sample overlap never establishes identity."""
    pairs = []
    counts = {"missing_roles": 0, "ambiguous_roles": 0, "incompatible_roles": 0}
    for role in task.lookup.discover_by:
        left = [k for k, f in base.fields.items() if f.namespace == role]
        right = [k for k, f in reference.fields.items() if f.namespace == role]
        if not left or not right:
            counts["missing_roles"] += 1
        elif len(left) != 1 or len(right) != 1:
            counts["ambiguous_roles"] += 1
        else:
            a, b = left[0], right[0]
            kind = base.fields[a].type
            if (a in (task.date_column, task.lookup.corroborate) or b == task.lookup.value
                    or kind not in {"integer", "text"} or kind != reference.fields[b].type):
                counts["incompatible_roles"] += 1
            else:
                pairs.append(KeyPair(left=a, right=b))
    counts["bound_pairs"] = len(pairs)
    if len(pairs) != len(task.lookup.discover_by):
        return None, counts
    lookup = task.lookup.model_copy(update={"keys": tuple(pairs), "discover_by": ()})
    return task.model_copy(update={"lookup": lookup}), counts


def _unpack(data):
    return (TableTask.model_validate(data["intent"]), Snapshot.model_validate(data["base"]),
            Snapshot.model_validate(data["reference"]))


def _bind(data, preset):
    task, base, reference = _unpack(data)
    by_role = defaultdict(list)
    for source in (base, reference):
        for name, field in source.fields.items():
            by_role[source.source, field.namespace].append(name)
    pairs = []
    for role in task.lookup.discover_by:
        left, right = by_role[base.source, role], by_role[reference.source, role]
        if len(left) != 1 or len(right) != 1:
            return None
        if left[0] in (task.date_column, task.lookup.corroborate) or right[0] == task.lookup.value:
            return None
        pairs.append({"left": left[0], "right": right[0]})
    first, *rest = pairs
    link = Link(left={"source": base.source, "field": first["left"]},
                right={"source": reference.source, "field": first["right"]}, pairs=rest,
                cardinality="many_to_one", reason="Match declared identifier namespaces")
    if not compatible(base, reference, link):
        return None
    output = task.model_dump(mode="json")
    output["lookup"].update(keys=pairs, discover_by=[])
    return output


def _audit(data, preset, output):
    task, base, reference = _unpack(data)
    expected, counts = _resolve(task, base, reference)
    if expected is None:
        return Audit(verified=output is None, usable=False, counts=counts)
    # This checks the entire contract, including the approved target and summary.
    return Audit(verified=canonical(output) == canonical(expected.model_dump(mode="json")), counts=counts)


def bound_task(task, base, reference):
    """Reconstruct the expected binding from original snapshots for final acceptance."""
    if task.lookup and task.lookup.discover_by:
        return _resolve(task, base, reference)[0]
    return task


def binding_tool():
    return Tool("discover_keys", "2", "Bind each approved identifier namespace to a unique field pair",
                ("base", "reference", "intent"), "task", "read_frozen",
                {"namespace": "Require one compatible pair per role. Never guess from values."}, _bind, _audit)
