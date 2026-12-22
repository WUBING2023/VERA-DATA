from nexus.contracts import FieldRef, KeyPair, Link, Snapshot
from nexus.governance import include_exact_proposals, join_evidence, joins_needing_review
from nexus.relationship_discovery import include_proposed
from nexus.relationships import effective_match, exact_composite, fuzzy_match, relationship_id, time_value
from nexus.sources import discover_fields


def snapshot(source, data):
    records = [{"ref": f"row:{index}", "data": row} for index, row in enumerate(data, start=1)]
    return Snapshot(source=source, connector="ndjson", resource=source, fields=discover_fields(records), records=records)


def link(a, b, method="exact", pairs=(), end=None):
    return Link(left=FieldRef(source="events", field=a), right=FieldRef(source="lookup", field=b),
                reason="Evidence", cardinality="many_to_one", method=method,
                pairs=tuple(KeyPair(left=k, right=v) for k, v in pairs), valid_to=end)


def test_composite_only_matches_complete_unique_tuple():
    rows = [{"day": "2024-01-01", "term": "3y"},
            {"day": "2024-01-01", "term": "5y"},
            {"day": "2024-01-02", "term": "3y"},
            {"day": "2024-01-02", "term": "5y"}]
    left = snapshot("events", [rows[3], rows[0], {"day": rows[1]["day"], "term": None}])
    right = snapshot("lookup", rows)
    relation = link("day", "day", pairs=(("term", "term"),))
    assert exact_composite(left, right, relation).targets == [3, 0, None]
    assert relationship_id(relation) == relationship_id(link("term", "term", pairs=(("day", "day"),)))
    assert set(link("day", "day").model_dump()) == {"left", "right", "cardinality", "reason"}
    repeated = snapshot("lookup", [*rows, rows[0]])
    evidence = include_proposed({"events": left, "lookup": repeated}, [], [relation])[0]
    assert evidence["matches"] == 0 and evidence["right_duplicate_keys"] == 1


def test_fuzzy_blocking_ties_and_threshold():
    left = snapshot("events", [
        {"name": "GREENMOUNT COFEE CO.", "zip": "1"},
        {"name": "Union Grill", "zip": "2"},
        {"name": "Some Bakery", "zip": "2"},
        {"name": "Union Grill", "zip": "3"},
    ])
    right = snapshot("lookup", [
        {"name": "Greenmount Coffee Co", "zip": "1"},
        {"name": "GREENMOUNT COFEE CO.", "zip": "3"},
        {"name": "UNION GRILL", "zip": "2"},
        {"name": "Union Grill.", "zip": "2"},
    ])
    relation = link("name", "name", method="fuzzy", pairs=(("zip", "zip"),))
    result = fuzzy_match(left, right, relation)
    assert result.targets == [0, None, None, None]
    assert 90 <= result.scores[0]["score"] < 100
    assert result.exceptions == {1: "ambiguous_relationship", 2: "fuzzy_below_threshold", 3: "fuzzy_below_threshold"}


def test_effective_uses_group_and_exclusive_end_with_gaps():
    left = snapshot("events", [
        {"group": "a", "day": "2024-01-02"},
        {"group": "a", "day": "2024-01-03"},
        {"group": "a", "day": "2024-01-04"},
        {"group": "b", "day": "2024-01-03"},
        {"group": "a", "day": "2023-12-31"},
        {"group": "a", "day": "not dated"},
    ])
    right = snapshot("lookup", [
        {"group": "b", "start": "2024-01-02", "end": None},
        {"group": "a", "start": "2024-01-04", "end": None},
        {"group": "a", "start": "2024-01-01", "end": "2024-01-03"},
    ])
    relation = link("day", "start", method="effective", pairs=(("group", "group"),), end="end")
    result = effective_match(left, right, relation)
    assert result.targets == [2, None, 1, 0, None, None]
    assert result.exceptions == {1: "outside_effective_period", 5: "invalid_relationship_time"}


def test_effective_quarantines_overlapping_history_and_preserves_other_partitions():
    left = snapshot("events", [{"group": "a", "when": "2024-01-02T09:00:00-03:00"},
                               {"group": "b", "when": "2024-01-02T13:00:00+01:00"}])
    right = snapshot("lookup", [
        {"group": "a", "start": "2024-01-01T00:00:00Z", "end": "2024-01-03T00:00:00Z"},
        {"group": "a", "start": "2024-01-02T11:00:00Z", "end": None},
        {"group": "b", "start": "2024-01-02T12:00:00Z", "end": None},
    ])
    relation = link("when", "start", method="effective", pairs=(("group", "group"),), end="end")
    result = effective_match(left, right, relation)
    assert result.targets == [None, 2]
    assert result.conflicting_groups == 1
    assert result.exceptions == {0: "conflicting_validity"}
    candidates = join_evidence({"events": left, "lookup": right}, discover=True)
    assert include_proposed({"events": left, "lookup": right}, candidates, [relation])[-1]["types_match"]


def test_effective_requires_one_time_grain_per_partition():
    left = snapshot("events", [{"when": "2024-01-03"}])
    right = snapshot("lookup", [{"start": "2024-01-01"}, {"start": "2024-01-02T10:00:00Z"}])
    result = effective_match(left, right, link("when", "start", method="effective"))
    assert result.targets == [None]
    assert result.exceptions == {0: "conflicting_validity"}


def test_effective_distinguishes_nanoseconds_in_utc_and_far_future():
    left = snapshot("events", [{"when": point} for point in (
        "2024-01-01T00:00:00.000000100Z",       # Before start in the same microsecond.
        "2024-01-01T01:00:00.000000500+01:00", # Inclusive start.
        "2024-01-01T00:00:00.000000850Z",
        "2024-01-01T00:00:00.000000900Z",       # Exclusive end.
    )])
    right = snapshot("lookup", [{"start": "2024-01-01T00:00:00.000000500Z",
                                 "end": "2024-01-01T00:00:00.000000900Z"}])
    result = effective_match(left, right, link("when", "start", method="effective", end="end"))
    assert result.targets == [None, 0, 0, None] and result.exceptions[3] == "outside_effective_period"
    assert time_value("2024-01-01T00:00:00.000000900+00:00:00.000000400") == time_value("2024-01-01T00:00:00.000000500Z")
    assert time_value("2025-01-01T00:00:00+00:00:00.000001001") == time_value("2024-12-31T23:59:59.999998999Z")
    assert time_value("2025-01-01T00:00:00-00:00:00.000001001") == time_value("2025-01-01T00:00:00.000001001Z")
    assert time_value("9998-01-01T00:00:00.000000100Z") < time_value("9998-01-01T00:00:00.000000101Z")
    assert time_value("2024-01-01T00:00:00.1234567891Z") is None


def test_coincident_numbering_only_gets_trust_from_a_shared_namespace():
    relation = link("local_id", "customer_code")
    left = snapshot("events", [{"local_id": f"{number:04d}"} for number in range(1, 5)])
    right = snapshot("lookup", [{"customer_code": f"{number:04d}"} for number in range(1, 5)])

    class Plan:
        join = relation
        extra_joins = []

    evidence = join_evidence({"events": left, "lookup": right})
    assert joins_needing_review(Plan(), evidence, strict_relationships=True)[0]["reason"] == "unverified_identifier_scope"

    def shared(snapshot, name):
        field = snapshot.fields[name].model_copy(update={"namespace": "customer-directory"})
        return snapshot.model_copy(update={"fields": {name: field}})

    evidence = join_evidence({"events": shared(left, "local_id"), "lookup": shared(right, "customer_code")})
    assert not joins_needing_review(Plan(), evidence, strict_relationships=True)


def test_selected_exact_key_is_measured_even_when_both_fields_have_meanings():
    relation = link("member", "reference")
    values = ("alpha-ref", "beta-ref", "gamma-ref")
    left = snapshot("events", [{"member": value} for value in values])
    right = snapshot("lookup", [{"reference": value} for value in values])

    def registered(snapshot, name, meaning):
        field = snapshot.fields[name].model_copy(update={"semantic": meaning})
        return snapshot.model_copy(update={"fields": {name: field}})

    left = registered(left, "member", "membership-number")
    same = {"events": left, "lookup": registered(right, "reference", "membership-number")}
    different = {"events": left, "lookup": registered(right, "reference", "shipment-number")}
    assert not join_evidence(same)
    verified = include_exact_proposals(same, [], [relation])
    ambiguous = include_exact_proposals(different, [], [relation])
    assert verified[0]["matches"] == ambiguous[0]["matches"] == 3
    assert not verified[0].get("conflicting_identifier_meanings") and ambiguous[0]["conflicting_identifier_meanings"]
