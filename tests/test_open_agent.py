"""Contract cases for a planner supplied by the host. No network or benchmark imports."""
import json
from pathlib import Path

from nexus.harness.agent import plan_request
from nexus.harness.local import LocalWorkspace, plan_files
from nexus.harness.methods import Empty, Method
from nexus.harness.runtime import Audit, Tool
from nexus.harness.__main__ import example, grants


ROOT = Path(__file__).resolve().parents[1] / "docs/agent-harness/open"


def inventory():
    return LocalWorkspace.model_validate_json((ROOT / "workspace.json").read_bytes())


def test_three_source_chain_with_no_goals_and_no_raw_cells_in_planner_context():
    calls = iter(json.loads((ROOT / "example-plan.json").read_text()))
    contexts = []

    def choose(context):
        text = json.dumps(context)
        assert all(value not in text for value in ('"Alpha"', '"P1"', '"1,200"', 'teams.csv'))
        assert "goals" not in context
        contexts.append(json.loads(text))
        return next(calls)

    result = plan_files(inventory(), ROOT, "统计负责组的出库数量", choose)
    assert result.status == "candidate"
    assert result.value == [{"group": "Alpha", "rows": 2, "sum": 1208}, {"group": "Beta", "rows": 1, "sum": 5}]
    assert len(result.trace) == 11
    assert contexts[1]["history"][0]["observation"][0]["column"] == "item"
    assert "out1" not in contexts[1]["tables"]
    assert contexts[2]["tables"]["out2"]["columns"]["quantity"]["type"] == "integer"
    assert contexts[-1]["remaining"] == 3


def test_action_cannot_deliver_input_edit_an_existing_field_or_inject_a_path():
    for call in (
        {"tool": "finish", "inputs": ["dispatch"]},
        {"tool": "parse_integer", "inputs": ["dispatch"], "params": {"column": "units", "target": "sku"}},
        {"tool": "parse_integer", "inputs": ["dispatch"], "params": {"column": "units", "target": "secret"}},
        {"tool": "profile_table", "inputs": ["dispatch"], "params": {"file": "other"}},
        {"tool": "shell", "inputs": ["dispatch"]},
    ):
        result = plan_files(inventory(), ROOT, "inspect", lambda _, action=call: action)
        assert result.status == "blocked" and result.value is None


def test_alternative_after_non_numeric_column_and_no_partial_fallback():
    failed = {"tool": "parse_integer", "inputs": ["teams"], "params": {"column": "owner_a", "target": "team"}}
    calls = iter([{"tool": "profile_table", "inputs": ["dispatch"]}, failed, {"tool": "finish", "inputs": ["out1"]}])
    result = plan_files(inventory(), ROOT, "check", lambda _: next(calls))
    assert result.reason == "incomplete_plan" and result.value is None

    def choose(ctx):
        if not ctx["history"]:
            return failed
        if ctx["history"][-1]["status"] == "review":
            assert ctx["history"][-1]["evidence"][0]["counts"]["invalid"] == 2
            return {"tool": "parse_integer", "inputs": ["dispatch"], "params": {"column": "units", "target": "quantity"}}
        return {"tool": "finish", "inputs": ["out2"]}

    result = plan_files(inventory(), ROOT, "parse units", choose)
    assert result.value[0]["quantity"] == 1200


def test_new_method_needs_no_goal_entry_or_controller_branch():
    base, _, _ = example()
    tool = Tool("count_rows", "1", "Count", ("tables", "params"), "count", "read_frozen",
                {"exact": "all rows"}, lambda d, p: len(d["tables"][0]["records"]),
                lambda d, p, v: Audit(verified=v == sum(1 for _ in d["tables"][0]["records"])))
    method = Method("count_rows", "Count rows", "contributed", Empty, (1, 1), lambda t, p: tool)
    calls = iter([{"tool": "count_rows", "inputs": [base.source]}, {"tool": "finish", "inputs": ["out1"]}])
    result = plan_request("多少条？", {base.source: base}, scope=grants()["scope"], methods=[method],
                          writable={}, max_steps=1, planner=lambda ctx: next(calls))
    assert result.value == 2 and result.trace[0]["origin"] == "contributed"


def test_local_details_can_be_used_privately_without_releasing_the_table():
    config = inventory().model_copy(update={"allow_row_tables": False})
    prepare = {"tool": "parse_integer", "inputs": ["dispatch"], "params": {"column": "units", "target": "quantity"}}
    actions = iter([prepare, {"tool": "finish", "inputs": ["out1"]}])
    denied = plan_files(config, ROOT, "Give me the rows", lambda _: next(actions))
    assert denied.reason == "row_table_denied" and denied.value is None
    actions = iter(json.loads((ROOT / "example-plan.json").read_text()))
    accepted = plan_files(config, ROOT, "Summarize by group", lambda _: next(actions))
    assert accepted.status == "candidate" and accepted.value[0]["sum"] == 1208


def test_row_table_policy_rejects_truthy_strings():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        LocalWorkspace.model_validate({**inventory().model_dump(), "allow_row_tables": "false"})
