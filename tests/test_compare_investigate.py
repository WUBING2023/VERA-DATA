"""Offline comparison must keep complete, independent trial cohorts."""
from collections import Counter

import pytest

from research import compare_investigate as study


def test_score_gives_each_domain_one_vote_and_includes_misses():
    rate, rates = study._score({("a", 1): [1]*5, ("b", 1): [0]*5, ("b", 2): [1, 0, 0, 0, 0]})
    assert rates == {"a": 1.0, "b": 0.1}
    assert rate == pytest.approx(0.55)


@pytest.fixture
def batches(monkeypatch):
    rows = {}
    for i in range(10):
        right = int(i >= 6)
        cohort = str(i // 5)
        rows[i] = [
            {("demo", 1): [right]}, {("demo", 1): ("body", ("file",), "judge", "manifest")},
            Counter({"correct": right, "empty": 1-right, "missing_receipts": int(i == 5)}),
            ("3.12", 216, 4, "deepseek-flash", "{}"), (cohort, cohort, cohort), f"seal-{i}",
        ]
    monkeypatch.setattr(study, "_trial", lambda path, seen, audit: rows[path])
    return rows


def test_paired_comparison_does_not_remove_empty_or_incomplete_receipts(batches):
    report = study.compare(range(5), range(5, 10))
    assert report["before"]["all_missed"] == 1
    assert report["after"]["totals"] == {"correct": 4, "empty": 1, "missing_receipts": 1}
    assert report["delta_pp"] == pytest.approx(80)
    assert report["improved"] == 1 and report["after"]["all_five"] == 0
    assert not report["submitted"]


@pytest.mark.parametrize("field", ["body", "file", "judge", "manifest", "model", "budget"])
def test_rejects_different_comparison_conditions(batches, field):
    for i in range(5):
        r = batches[i]
        if field in ("model", "budget"):
            options = list(r[3])
            options[3 if field == "model" else 2] = "other"
            r[3] = tuple(options)
        else:
            details = list(r[1]["demo", 1])
            details[["body", "file", "judge", "manifest"].index(field)] = "other"
            r[1]["demo", 1] = tuple(details)
    with pytest.raises(ValueError, match="settings differ"):
        study.compare(range(5), range(5, 10))


def test_rejects_subset_duplicate_and_mixed_builds(batches):
    with pytest.raises(ValueError, match="five separate"):
        study.compare(range(4), range(5, 10))
    with pytest.raises(ValueError, match="Reused trial"):
        study.compare([0, 1, 2, 3, 3], range(5, 10))
    with pytest.raises(ValueError, match="across cohorts"):
        study.compare(range(5), range(5))
    batches[3][4] = batches[7][4]
    with pytest.raises(ValueError, match="Mixed inputs"):
        study.compare(range(5), range(5, 10))


def test_rejects_control_before_reading_receipts(tmp_path):
    (tmp_path / "run-nonofficial.json").write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="interventions"):
        study._trial(tmp_path / "run", set())


def _projection(names, query):
    return {"source_preparation": {"observed_catalog": dict.fromkeys(names)},
            "steps": [{"action": {"sql": query}}]}


def test_catalog_audit_flags_lost_physical_names_without_counting_ctes_or_unselected_queries():
    old, new = study.CatalogAudit(), study.CatalogAudit()
    sql = "WITH part AS (SELECT x FROM Items) SELECT x FROM part"
    key = ("db", 5)
    old.observe(key, _projection(["Items", "orders"], sql), 0, True)
    old.observe(key, _projection(["Items", "orders"], "SELECT x FROM Items"), 0, False)
    new.observe(key, _projection(["Orders", "derived"], "ignored"), None, False)
    report = old.compare(new)
    assert report["affected"] == 2 and report["affected_correct"] == 1
    assert report["changes"][0]["hidden_used"] == ["items"]
    assert report["changes"][0]["added"] == ["derived"]
    assert "SELECT" not in str(report)


def test_catalog_audit_does_not_confuse_more_choices_with_loss_of_a_table():
    old, new = study.CatalogAudit(), study.CatalogAudit()
    old.observe(("db", 3), _projection(["a"], "SELECT x FROM A"), 0, True)
    new.observe(("db", 3), _projection(["a", "b"], ""), None, False)
    assert old.compare(new)["affected_correct"] == 0
    with pytest.raises(ValueError, match="Unstable relation"):
        new.observe(("db", 3), _projection(["b"], ""), None, False)


def test_catalog_audit_fails_on_an_invalid_archived_query():
    audit = study.CatalogAudit()
    with pytest.raises(ValueError, match="unknown_table"):
        audit.observe(("db", 1), _projection(["orders"], "SELECT x FROM missing"), 0, True)
