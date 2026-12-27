"""Isolate the optional training-derived tie breaker from execution and scoring."""

from dataclasses import replace

import pytest

from nexus.algorithms.sql_grounding.committee import Candidate, Observation, Recommendation
from nexus.algorithms.sql_grounding.role_prior import fit_roles, prefer_role, structure


def _example():
    old = "SELECT operatorId FROM routes"
    new = "SELECT operatorName FROM routes"
    baseline = Recommendation(old, "retained", "one", {}, 2, 1, 0)
    source = [Candidate("one", "one", old), Candidate("two", "two", new)]
    readings = {old: Observation("ok", "A"), new: Observation("ok", "B")}
    prior = {feature: 0.5 for feature in structure(old)}
    prior.update(key=0.01, label=0.99)
    return baseline, source, readings, prior


def test_prefers_supported_output_role_when_unlocked():
    base, source, observed, prior = _example()
    pick = prefer_role(base, base.sql, source, observed, prior)
    assert pick.action == "shape_and_support"
    assert pick.sql == source[1].sql
    assert pick.direct_votes == 1
    assert pick.source == "two"
    prior.update(key=0.5, label=0.5)
    assert prefer_role(base, base.sql, source, observed, prior) == base


def test_does_not_override_grounding_or_empty_or_weaker_candidate():
    base, source, observed, prior = _example()
    locked = replace(base, action="preserve_verified_transform")
    assert prefer_role(locked, base.sql, source, observed, prior) == locked
    weaker = source + [Candidate("three", "three", base.sql)]
    assert prefer_role(base, base.sql, weaker, observed, prior) == base
    # Repeated drafting by the same source cannot outweigh a separate direct vote.
    duplicate = source + [Candidate("draft", "two", source[1].sql, "draft")]
    assert prefer_role(base, base.sql, duplicate, observed, prior) == base
    observed[source[1].sql] = Observation("empty")
    assert prefer_role(base, base.sql, source, observed, prior) == base


def test_unknown_supervision_is_refused_before_parse(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text("Untrusted placeholder", encoding="utf-8")
    with pytest.raises(ValueError, match="Unknown training source"):
        fit_roles(path, [])
