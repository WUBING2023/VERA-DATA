from decimal import Decimal

from nexus.evidence_linkage import LinkEvidence, resolve_evidence_pairs
from nexus.ontology_normalization import normalize_date, normalize_quantity


def test_multiple_passes_recover_entity_with_different_title_and_missing_context():
    left = [LinkEvidence.from_values("Longitudinal Review of Granular Fermentation", context=(2022, "Faraday Review"))]
    right = [LinkEvidence.from_values("Review of Longitudinal Granular Fermentations", context=(2022, None))]
    candidates = []
    matches, evidence = resolve_evidence_pairs(left, right, lambda i, j: candidates.append((i, j)))
    assert candidates == [(0, 0)]
    assert [(i, j) for i, j, _ in matches] == [(0, 0)]
    assert evidence["corroborated_fuzzy"] == 1


def test_scope_conflict_and_duplicate_label_prevent_automatic_merge():
    a = LinkEvidence.from_values("Cedar Harbor", scope=("east",), context=(2024,))
    other_scope = LinkEvidence.from_values("Cedar Harbor", scope=("west",), context=(2024,))
    matches, evidence = resolve_evidence_pairs([a], [other_scope], lambda *_: None)
    assert matches == []
    assert evidence["scope_conflict"] == 1
    matches, evidence = resolve_evidence_pairs([a], [a, a], lambda *_: None)
    assert matches == []
    assert evidence["ambiguous_competitor"] == 1


def test_normalization_preserves_ambiguity_and_units():
    assert normalize_quantity("1,75 kg", "g") == Decimal("1750")
    assert normalize_quantity("10 Mbps", "MB/s") == Decimal("1.25")
    assert normalize_quantity("10 MBps", "MB/s") == Decimal("10")
    assert normalize_quantity("1,250", "g", "g") is None
    assert normalize_quantity("10 kg", "mm") is None
    assert normalize_date("15/02/2024") == "2024-02-15"
    assert normalize_date("06/02/2024") is None
    assert normalize_date("2024-02") == "2024-02"
