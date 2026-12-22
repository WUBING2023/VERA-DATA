from decimal import Decimal
import pytest

from nexus.foundation_linkage import cluster_records
from nexus.foundation_values import FieldPolicy, ValueObservation, fuse_observations
from nexus.foundation_values import measure_declared_scale, transform_observation


def test_public_range_disproves_implicit_double_scaling_and_preserves_explicit_units():
    policy = FieldPolicy("integer", "USD", Decimal(0), Decimal("4000000000"))
    profile = measure_declared_scale([5000000] * 16, "billion USD", "USD", policy.minimum, policy.maximum)
    assert profile.use_target_scale and profile.original_in_range == 16 and profile.converted_in_range == 0
    observed = transform_observation("local", "1", "5000000", policy, source_unit="billion USD", scale=profile)
    assert observed.raw == observed.value == "5000000"
    assert observed.rule == "declared_scale_conflicts_with_target_range"
    explicit = transform_observation("local", "2", "2 billion USD", policy, source_unit="billion USD", scale=profile)
    assert explicit.value == "2000000000" and explicit.rule == "explicit_unit_conversion"
    assert not measure_declared_scale([2] * 16, "billion USD", "USD", policy.minimum, policy.maximum).use_target_scale


def test_scale_guard_does_not_change_a_row_with_two_feasible_interpretations():
    policy = FieldPolicy("integer", "USD", Decimal(0), Decimal("3000000"))
    sample = [200000] * 19 + ["0.001"]
    profile = measure_declared_scale(sample, "billion USD", "USD", policy.minimum, policy.maximum)
    assert profile.use_target_scale
    observed = transform_observation("ledger", "x", "0.001", policy, source_unit="billion USD", scale=profile)
    assert observed.value == "1000000.000"
    assert observed.evidence["also_in_range_without_scaling"]


def test_typed_time_observations_require_offsets_and_preserve_source_and_conflicts():
    policy = FieldPolicy("date-time")
    a = transform_observation("east", "3", "2024-05-01T08:00:00+08:00", policy)
    b = transform_observation("west", "46", "2024-05-01T00:00:00Z", policy)
    bad = transform_observation("old", "9", "2024-05-01T08:00:00", policy)
    result = fuse_observations([a, bad, b], policy)
    assert result.value == "2024-05-01T00:00:00Z"
    assert result.supporting_sources == ("east", "west")
    assert result.rejected == ((bad, "timezone_missing_or_invalid"),)


def test_a_conflicting_older_record_cannot_win_by_source_priority():
    policy = FieldPolicy("integer", source_priority={"old": 5}, effective_at="2024-12-31")
    stale = ValueObservation("old", "1", "450", "450", "identity", valid_until="2024-12-31")
    current = ValueObservation("new", "2", "600", "600", "identity")
    chosen = fuse_observations([stale, current], policy)
    assert chosen.selected == current
    assert chosen.rejected == ((stale, "outside_effective_period"),)
    diverging = ValueObservation("other", "3", "850", "850", "identity")
    assert fuse_observations([current, diverging], policy).reason == "unresolved_conflict"


def test_title_is_only_candidate_evidence_and_conflicting_scope_is_not_merged():
    left = [("a1", {"label": "Horizon Pump", "area": "east", "code": "ZX16"}),
            ("a2", {"label": "Cedar Panel"})]
    right = [("b1", {"label": "Horizon Pump", "area": "east", "code": "ZX16"}),
             ("b2", {"label": "Horizon Pump", "area": "west", "code": "ZX16"}),
             ("b3", {"label": "Cedar Panel"})]
    candidates, matches = [], []
    fields = ("label", ("code",), ("area",), ())
    clusters, evidence = cluster_records({"a": left, "b": right}, fields,
        lambda a, b: candidates.append((a, b)), lambda a, b, _: matches.append((a, b)))
    assert len(clusters) == 4
    assert {("a1", "b2"), ("a2", "b3")} <= set(candidates)
    assert matches == [("a1", "b1")]
    assert evidence["pair_evidence"]["a/b"]["scope_conflict"] == 1


def test_authoritative_keys_veto_same_label_in_the_same_scope():
    left = [("a", {"label": "Horizon Pump", "region": "east", "registration": "A-100"})]
    right = [("b", {"label": "Horizon Pump", "region": "east", "registration": "A-999"})]
    candidates, matches = [], []
    fields = ("label", ("registration",), ("region",), ())
    clusters, report = cluster_records({"a": left, "b": right}, fields,
        lambda a, b: candidates.append((a, b)), lambda a, b, _: matches.append((a, b)),
        authoritative_anchors=("registration",))
    assert candidates == [("a", "b")] and matches == []
    assert len(clusters) == 2 and report["pair_evidence"]["a/b"]["scope_conflict"] == 1


def test_numeric_tolerance_is_stable_and_does_not_chain_unrelated_values():
    samples = [ValueObservation("a", "1", "100", "100", "identity"),
               ValueObservation("b", "2", "100.9", "100.9", "identity"),
               ValueObservation("c", "3", "101.8", "101.8", "identity")]
    policy = FieldPolicy("number", relative_tolerance=Decimal(".01"))
    first, second = fuse_observations(samples, policy), fuse_observations(reversed(samples), policy)
    assert first == second
    assert first.supporting_sources == ("a", "b") and first.conflicts == (samples[-1],)
    with pytest.raises(ValueError, match="effective time"):
        fuse_observations(samples, FieldPolicy("number", effective_at="invalid"))


def test_mismatched_and_unknown_units_remain_visible_without_becoming_target_values():
    policy = FieldPolicy("integer", "USD")
    choices = [transform_observation(src, "1", "1250", policy, source_unit=src) for src in ("EUR", "kg")]
    result = fuse_observations(choices, policy)
    assert result.selected is None
    assert [reason for _, reason in result.rejected] == ["unit_not_verified", "unit_not_verified"]
    assert [value.evidence["unverified_unit"] for value in choices] == ["EUR", "kg"]
