"""Project bounded key operations onto scratch join columns without editing source snapshots."""

from .contracts import FieldRef, KeyPair, Link
from .sources import record_value, typed


def pair_steps(link):
    slots = ((link.left.field, link.right.field), *((pair.left, pair.right) for pair in link.pairs))
    by_slot = {item.pair: item for item in link.key_preparation}
    return [(left, right, getattr(by_slot.get(index), "left", None), getattr(by_slot.get(index), "right", None))
            for index, (left, right) in enumerate(slots)]


def prepared_kind(field, operation):
    if operation is None:
        return field.type
    if field.type == "text" or field.type == "integer" and operation.op == "decimal_text":
        return "text"
    return None


def transformed_value(value, operation):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if operation.op == "decimal_text":
        text = str(value).strip()
        if len(text) > 128 or not text.isascii() or not text.isdecimal():
            raise ValueError("invalid decimal identifier")
        return text.lstrip("0") or "0"
    value = value.strip()
    if operation.op == "casefold":
        return value.casefold()
    if operation.op == "split":
        parts = value.split(operation.separator, operation.parts)
        if len(parts) != operation.parts or any(not item.strip() for item in parts):
            raise ValueError("invalid identifier shape")
        return parts[operation.index].strip()
    return value


def project(snapshot, columns, end, group_start):
    inputs = [snapshot.fields[name] for name, _ in columns]
    names = [f"k{index}" for index in range(len(columns))]
    fields = {key: field.model_copy(update={"type": prepared_kind(field, operation), "path": (key,)})
              for key, field, (_, operation) in zip(names, inputs, columns, strict=True)}
    if end:
        fields["end"] = snapshot.fields[end].model_copy(update={"path": ("end",)})
    records, invalid, collisions, observed = [], 0, 0, {}
    compare = any(operation is not None for _, operation in columns[group_start:])
    for row in snapshot.records:
        raw = [record_value(row, field) for field in inputs]
        values = list(raw)
        try:
            for index, (_, operation) in enumerate(columns):
                if operation is not None and raw[index] is not None:
                    if not typed(raw[index], inputs[index].type):
                        raise ValueError("invalid identifier type")
                    values[index] = transformed_value(raw[index], operation)
        except ValueError:
            invalid += 1
            continue
        if compare:
            key = tuple(values[group_start:])
            if all(typed(value, fields[name].type) for name, value in zip(names[group_start:], key, strict=True)):
                original = tuple(raw[group_start:])
                collisions += observed.setdefault(key, original) != original
        content = dict(zip(names, values, strict=True))
        if end:
            content["end"] = record_value(row, snapshot.fields[end])
        records.append({"ref": row["ref"], "data": content})
    return snapshot.model_copy(update={"fields": fields, "records": records}), invalid, collisions


def prepare(left, right, link):
    steps = pair_steps(link)
    start = int(link.method == "effective")
    lhs, invalid_left, left_collisions = project(left, [(a, t) for a, _, t, _ in steps], None, start)
    rhs, invalid_right, right_collisions = project(right, [(b, t) for _, b, _, t in steps], link.valid_to, start)
    native = Link(left=FieldRef(source=left.source, field="k0"), right=FieldRef(source=right.source, field="k0"),
                  reason=link.reason, cardinality="many_to_one", method=link.method,
                  pairs=tuple(KeyPair(left=f"k{i}", right=f"k{i}") for i in range(1, len(steps))),
                  valid_to="end" if link.valid_to else None)
    checks = {"left_invalid_rows": invalid_left, "right_invalid_rows": invalid_right,
              "left_colliding_rows": left_collisions, "right_colliding_rows": right_collisions}
    return lhs, rhs, native, checks
