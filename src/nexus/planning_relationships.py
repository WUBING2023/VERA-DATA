"""Prepare measured relationship candidates for the original governance workflow."""

from itertools import permutations, product

from .autonomy_contracts import Association, KeyPreparation, KeyTransform
from .conditional_governance import association_refs
from .contracts import FieldRef, KeyPair
from .relationships import relationship_id
from .sources import series_for


MAX_CANDIDATES = 6


def composite_candidates(session, protected):
    snapshots = session.snapshots
    if len(snapshots) > 4 or sum(len(item.records) for item in snapshots.values()) > 2_000:
        return []
    values = {}

    def atoms(source, field):
        key = source, field
        if key not in values:
            values[key] = set(series_for(snapshots[source], field).drop_nulls())
        return values[key]

    found = []
    for left, right in permutations(snapshots, 2):
        lookup = tuple(session.schemas.get(right, {}).get("primary_key", ()))
        if len(lookup) != 2 or any(f"{right}.{field}" in protected or field not in snapshots[right].fields for field in lookup):
            continue
        left_fields = [name for name in snapshots[left].fields if f"{left}.{name}" not in protected][:16]
        options = []
        for column in lookup:
            other = snapshots[right].fields[column]
            matches = [(len(atoms(left, key) & atoms(right, column)), key) for key in left_fields
                       if snapshots[left].fields[key].type == other.type and other.type in {"text", "integer"}]
            options.append([key for count, key in sorted(matches, reverse=True)[:2] if count])
        # Preserve the actual composite declaration, even if one component happens to be unique in this snapshot.
        for first, second in product(*options):
            if first != second:
                found.append(Association(left=FieldRef(source=left, field=first), right=FieldRef(source=right, field=lookup[0]),
                                         pairs=(KeyPair(left=second, right=lookup[1]),)))
        if all(snapshots[right].fields[field].type == "text" for field in lookup):
            for key in left_fields:
                if snapshots[left].fields[key].type != "text":
                    continue
                data = atoms(left, key)
                for separator in ("/", "|", ":", "-", "_"):
                    if not data or not all(value.count(separator) == 1 for value in data):
                        continue
                    parts = tuple({value.split(separator)[index].strip() for value in data} for index in (0, 1))
                    for order in ((0, 1), (1, 0)):
                        if not all(parts[index] & atoms(right, column) for index, column in zip(order, lookup, strict=True)):
                            continue
                        found.append(Association(
                            left=FieldRef(source=left, field=key), right=FieldRef(source=right, field=lookup[0]),
                            pairs=(KeyPair(left=key, right=lookup[1]),),
                            key_preparation=tuple(KeyPreparation(pair=slot, left=KeyTransform(
                                op="split", separator=separator, parts=2, index=index)) for slot, index in enumerate(order))))
    return found


def measured_relationships(session, protected):
    verifier = session.relationships
    candidates = composite_candidates(session, protected)
    suggestions = [Association.model_validate(item["definition"]) for item in verifier.suggestions()]
    candidates.extend(item for item in suggestions if item.method == "effective" or item.pairs)
    measured = {}
    singles = [item for item in suggestions if item.method == "exact" and not item.pairs and not item.supplement]
    for pool in (candidates, singles):
        for item in pool:
            if item.method not in {"exact", "effective"} or (item.method == "effective" and not item.valid_to):
                continue
            if association_refs(item) & protected:
                continue
            link = item.execution_link()
            key = relationship_id(link)
            if key in measured or not verifier.compatible(link):
                continue
            check = verifier.outcome(link)
            matches = sum(target is not None for target in check.targets)
            if (not matches or check.right_duplicate_keys or check.invalid_right_rows or check.conflicting_groups
                    or check.comparison_limit or any((check.key_preparation or {}).values())):
                continue
            lookup = set(session.schemas.get(link.right.source, {}).get("primary_key", ()))
            uses_composite_pk = (item.method == "exact" and len(lookup) > 1 and
                                 lookup == {item.right.field, *(pair.right for pair in item.pairs)})
            measured[key] = (item, matches, len(check.targets), uses_composite_pk)
        if measured and len(session.snapshots) <= 2:
            break
    ordered = sorted(measured.values(), key=lambda candidate: (
        candidate[1] / candidate[2], candidate[3], candidate[0].method == "effective", candidate[1]), reverse=True)
    return {f"r{index}": entry[:3] for index, entry in enumerate(ordered[:MAX_CANDIDATES], 1)}
