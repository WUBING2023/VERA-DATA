"""Validate actual input handles at the tool boundary."""
import pytest

from nexus.harness.__main__ import example, grants
from nexus.harness.workspace import Workspace


def session():
    base = example()[0]
    base.fields["day"].namespace = "identifier"
    return Workspace({"orders": base}, grants()["scope"], {"orders": {"day", "units"}}, 8)


def test_identifier_edit_never_authorized():
    w = session()
    result = w.call("normalize_date", ["orders"], {"column": "day"}, correct=True)
    assert result["reason"] == "invalid_binding" and not w.trace


def test_repeated_ungranted_write_never_executes():
    w = session()
    for _ in range(2):
        w.call("parse_integer", ["orders"], {"column": "amount", "target": "private"}, correct=True)
    assert not w.results and not w.trace and w.remaining == 6


def test_rebinding_after_failure_does_not_repeat_verified_parent():
    w = session()
    w.call("parse_integer", ["orders"], {"column": "amount", "target": "units"})
    bad = w.call("summarize_groups", ["orders"], {"group": "site", "sum_integer": "units"})
    assert bad["reason"] == "invalid_binding"
    good = w.call("summarize_groups", ["out1"], {"group": "site", "sum_integer": "units"})
    assert good["status"] == "candidate" and len(w.trace) == 2


def test_grain_persists_through_a_filter():
    w = session()
    w.call("summarize_groups", ["orders"], {"group": "site"})
    w.call("probe_relation", ["out1"], {"column": "group", "keep": "present"})
    result = w.call("daily_balance", ["out2"], {})
    assert "detail" in result["correction"] and len(w.trace) == 2


def test_summary_is_valid_input_to_numeric_reporting():
    w = session()
    w.call("summarize_groups", ["orders"], {"group": "site"})
    response = w.call("column_stats", ["out1"], {"column": "rows"})
    assert "median" in response["report_fields"] and "mode" in response["report_fields"]
    assert w.results[response["result"]]["median"] == 1


def test_completed_result_survives_successful_exploration():
    w = session()
    w.call("profile_table", ["orders"], {})
    w.call("column_stats", ["orders"], {"column": "amount"})
    w.finish(["out1"])
    assert w.terminal.value == w.results["out1"]


@pytest.mark.parametrize("inputs", [["orders", "out1"], ["out1", "out1"], []])
def test_invalid_delivery(inputs):
    w = session()
    w.call("profile_table", ["orders"], {})
    assert w.finish(inputs)["status"] == "blocked"
