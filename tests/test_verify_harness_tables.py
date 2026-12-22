import pytest

from research.verify_harness_tables import TABLES, _read, verify


def test_synthetic_harness_tables_are_paired_and_reconcile():
    verify(_read(TABLES / "scores.csv"), _read(TABLES / "trials.csv"))


def panel():
    row = dict(tag="suite", commit="abc", phase="blind", version="v", id="a", status="review",
               passed="False", raw="False", checked="", probe="", detail="False", refusal="True",
               tokens="5", calls="2", incomplete_http="1", reason="model_unavailable")
    trial = dict(tag="suite", commit="abc", phase="blind", arm="v", n="1", passed="0", tokens="5",
                 calls="2", wrong="[]", missed="['a']", unavailable="['a']", disclosure="[]",
                 missing_refusal="['a']")
    return row, trial


@pytest.mark.parametrize("field,change", [
    ("calls", "1"), ("tokens", "0"), ("passed", "1"), ("missed", "[]"),
    ("unavailable", "[]"), ("missing_refusal", "[]"), ("wrong", "['a']"),
])
def test_rejects_inaccurate_summary_even_for_incomplete_runs(field, change):
    row, trial = panel()
    verify([row], [trial])
    with pytest.raises(ValueError, match=field):
        verify([row], [{**trial, field: change}])


def test_missing_paired_attempt_and_duplicate_are_not_substitutable():
    row, trial = panel()
    with pytest.raises(ValueError, match="duplicate"):
        verify([row, row], [trial])
    with pytest.raises(ValueError, match="unpaired"):
        verify([row, dict(row, version="v2", id="b")], [trial, dict(trial, arm="v2")])
    with pytest.raises(ValueError, match="Missing summaries"):
        verify([row], [])


def test_raw_match_cannot_override_failed_probe_or_hide_disclosure():
    row, trial = panel()
    with pytest.raises(ValueError, match="verdict"):
        verify([dict(row, raw="True", passed="True", probe="False")], [trial])
    with pytest.raises(ValueError, match="disclosure"):
        verify([dict(row, detail="True")], [trial])


def test_matching_values_cannot_hide_a_blind_detail_or_a_missing_refusal():
    row, trial = panel()
    with pytest.raises(ValueError, match="verdict"):
        verify([dict(row, raw="True", passed="True", detail="True", refusal="False")], [trial])
    with pytest.raises(ValueError, match="explicit refusal"):
        verify([dict(row, raw="True", passed="True")], [trial])
