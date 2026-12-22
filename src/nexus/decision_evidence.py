"""Describe measured relationship choices without promoting any candidate to delivery."""

from typing import Annotated

from pydantic import StringConstraints

from .autonomy_contracts import Confidence
from .autonomy_planning import document
from .autonomy_relationship import relation_key
from .autonomy_transform import canonical_atom
from .conditional_governance import MAX_PREVIEW_ROWS, association_refs
from .contracts import Contract, Note
from .optimization_investigation import association_candidates, facts, RELATION_FACTS
from .relationships import relationship_id
from .sources import record_value


ChoiceId = Annotated[str, StringConstraints(pattern=r"^association_[0-9a-f]{24}$")]


class DecisionChoice(Contract):
    candidate_id: ChoiceId | None
    confidence: Confidence
    reason: Note


def role_columns(session, source, protected):
    found = {}
    for field, shape in session.schemas.get(source, {}).get("fields", {}).items():
        if (not shape.get("semantic") or not shape.get("namespace") or field not in session.snapshots[source].fields
                or f"{source}.{field}" in protected):
            continue
        key = (shape["semantic"], shape["namespace"], session.snapshots[source].fields[field].type)
        found.setdefault(key, []).append(field)
    return {key: columns[0] for key, columns in found.items() if len(columns) == 1}


def scope_observations(session, choice, targets, protected):
    """Measure role-consistent evidence outside the candidate key, with no row values in the result."""
    left, right = choice.left.source, choice.right.source
    left_roles, right_roles = (role_columns(session, source, protected) for source in (left, right))
    lhs, rhs = session.snapshots[left], session.snapshots[right]
    operands = association_refs(choice)
    results = []
    for role in sorted(left_roles.keys() & right_roles.keys())[:4]:
        a, b = left_roles[role], right_roles[role]
        item = {"semantic": role[0], "namespace": role[1], "left_field": a, "right_field": b}
        if operands.intersection((f"{left}.{a}", f"{right}.{b}")):
            results.append({**item, "status": "uses_candidate_field"})
            continue
        compared = different = missing = 0
        for record, target in zip(lhs.records, targets, strict=True):
            if target is None:
                continue
            first, second = record_value(record, lhs.fields[a]), record_value(rhs.records[target], rhs.fields[b])
            if first is None or second is None or first == "" or second == "":
                missing += 1
                continue
            try:
                different += canonical_atom(first) != canonical_atom(second)
            except ValueError:
                missing += 1
                continue
            compared += 1
        results.append({**item, "status": "independent_role_observation", "checked_pairs": compared,
                        "different_role_values": different, "missing_witness_values": missing})
    return results


def measured_choices(session, proposal, protected=(), *, independent_scope=False):
    if sum(len(source.records) for source in session.snapshots.values()) > MAX_PREVIEW_ROWS:
        return (), {"status": "row_limit", "choices": [], "comparisons": []}
    verifier = session.relationships
    active = [item for item in proposal.associations if item.use_for_delivery]
    choices, ids, seen, pairs = [], [], set(), []
    for item in [*active, *association_candidates(session, proposal)]:
        if association_refs(item).intersection(protected):
            continue
        try:
            link = item.execution_link()
        except ValueError:
            continue
        endpoints = (link.left.source, link.right.source)
        if pairs and endpoints != pairs[0]:
            continue
        fingerprint = relationship_id(link), item.cardinality
        if fingerprint in seen or not verifier.compatible(link):
            continue
        seen.add(fingerprint)
        choices.append(item)
        ids.append(relation_key(item))
        pairs.append(endpoints)
        if len(choices) == 5:
            break
    tested = verifier.verify(tuple(choices), [], set()) if choices else {}
    readings, positions = [], []
    for item, key in zip(choices, ids, strict=True):
        evidence = tested[key]
        live_support = bool(evidence.get("admin_evidence"))
        status = ("invalid" if not evidence["valid"] else "supported" if evidence["supported"] and live_support
                  else "requires_scope_evidence")
        targets = verifier.outcome(item.execution_link()).targets
        result = {"id": key, "relationship": document(item), "status": status,
                  "facts": {**facts(evidence, RELATION_FACTS), "identity_basis": evidence.get("admin_evidence", []),
                            "exceptions": evidence.get("exceptions", {})}}
        if independent_scope:
            result["scope_observations"] = scope_observations(session, item, targets, protected)
        readings.append(result)
        positions.append(targets)
    comparisons = []
    for index, right in enumerate(positions[1:], start=1):
        shared = different = left_only = right_only = 0
        for first, second in zip(positions[0], right, strict=True):
            if first is not None and second is not None:
                shared += 1
                different += first != second
            left_only += first is not None and second is None
            right_only += first is None and second is not None
        comparisons.append({"reference": ids[0], "alternate": ids[index], "both_matched": shared,
                            "different_entity_rows": different, "reference_only": left_only, "alternate_only": right_only})
    eligible = [row["id"] for row in readings if row["status"] == "supported"]
    return tuple(choices), {"status": "advisory", "choices": readings, "comparisons": comparisons,
                            "independently_supported": eligible}
