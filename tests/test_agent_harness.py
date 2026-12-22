from dataclasses import replace
import json

import httpx
import pytest

from nexus.harness.__main__ import example, grants
from nexus.harness.request import Option, run_request
from nexus.harness.runtime import Audit, LocalModelPolicy, Tool, run
from nexus.harness.tables import TableTask, run_table
from nexus.model import ChatModel


def test_goal_prunes_unrelated_methods_without_an_llm():
    base, _, _ = example()
    before = base.model_dump()
    profile = run_table(TableTask(), base, **grants())
    assert profile.value["site"] == {"distinct": 2, "missing": 0}
    assert [x["tool"] for x in profile.trace] == ["profile_table"]
    dates = run_table(TableTask(date_column="day"), base, **grants())
    assert [x["tool"] for x in dates.trace] == ["normalize_date"]
    assert [r["day"] for r in dates.value] == ["2026-12-15", "2026-12-16"]
    assert base.model_dump() == before


@pytest.mark.parametrize("variant,path", [
    ("unique", ["single", "exact"]),
    ("local_ids", ["single", "composite", "exact"]),
    ("ambiguous", ["single", "composite"]),
    ("wrong_site", ["single", "composite"]),
])
def test_same_task_adapts_to_the_actual_data(variant, path):
    base, ref, lookup = example(variant)
    result = run_table(TableTask(lookup=lookup), base, ref, **grants())
    assert [r["preset"] for r in result.trace] == path
    if path[-1] == "exact":
        assert result.status == "candidate"
        assert result.value == [{**row["data"], "level": label}
                                for row, label in zip(base.records, ["silver", "gold"], strict=True)]
        assert result.trace[-1]["inputs"]["link"] == result.trace[-2]["artifact"]
    else:
        assert result.status == "review" and result.value is None
        if variant == "wrong_site":
            assert result.trace[0]["counts"]["scope_conflicts"] == 1
            assert result.trace[0]["counts"]["missing"] == 0


@pytest.mark.parametrize("invalid", ["01/02/2026", "2026-01", "2026-12-16T09:00:00", "2026/02/30"])
def test_uncertain_date_blocks_composition(invalid):
    base, ref, lookup = example()
    base.records[0]["data"]["day"] = invalid
    result = run_table(TableTask(lookup=lookup, date_column="day"), base, ref, **grants())
    assert result.status == "review" and result.value is None
    assert len(result.trace) == 1


def test_combined_task_preserves_grain_and_can_change_order():
    base, ref, lookup = example()
    task = TableTask(lookup=lookup, date_column="day")

    def composite_first(context):
        return next((k for k, v in context["actions"].items() if v["preset"] == "composite"),
                    next(iter(context["actions"])))

    a = run_table(task, base, ref, **grants())
    b = run_table(task, base, ref, policy=composite_first, **grants())
    assert [t["preset"] for t in a.trace] == ["strict", "single", "composite", "exact"]
    assert [t["preset"] for t in b.trace] == ["composite", "strict", "exact"]
    assert a.value == b.value
    assert b.value[0] == {"order": "o1", "customer": "1", "site": "A", "day": "2026-12-15",
                          "amount": "120", "level": "silver"}


def test_unprivileged_or_expired_actions_never_yield_output():
    base, ref, lookup = example()
    task = TableTask(lookup=lookup)
    result = run_table(task, base, ref, **(grants() | {"allowed": frozenset({"read_frozen"})}))
    assert result.trace == [] and result.value is None
    with pytest.raises(ValueError):
        run_table(task, base, ref, **(grants() | {"writable": frozenset()}))
    result = run_table(task, base, ref, max_steps=1, **grants())
    assert result.reason == "budget_exhausted" and result.value is None
    for invalid in ("publish", {"sql": "select 1"}, "r0_a0"):
        out = run_table(task, base, ref, policy=lambda ctx: invalid, **grants())
        assert out.reason == "invalid_action" and out.value is None


def test_unapproved_overwrite_wrong_namespace_and_blank_key():
    base, ref, lookup = example("unique")
    with pytest.raises(ValueError):
        run_table(TableTask(lookup=lookup.model_copy(update={"target": "day"})), base, ref, **grants())
    ref.fields["id"].namespace, base.fields["customer"].namespace = "X", "Y"
    with pytest.raises(ValueError):
        run_table(TableTask(lookup=lookup), base, ref, **grants())
    ref.fields["id"].namespace = "Y"
    ref.records[0]["data"]["id"] = base.records[0]["data"]["customer"] = ""
    assert run_table(TableTask(lookup=lookup), base, ref, **grants()).status == "review"


def test_local_model_wire_selects_goal_and_tools_without_cells(monkeypatch):
    base, ref, lookup = example()
    observed = []
    options = {"days": Option("Normalize dates", TableTask(date_column="day")),
               "level": Option("Enrich customer level", TableTask(lookup=lookup))}

    def post(url, **kwargs):
        payload = kwargs["json"]
        context = json.loads(payload["messages"][1]["content"])
        observed.append(context)
        assert "silver" not in str(context) and "2026/12/15" not in str(context)
        if "request" in context:
            action = "goal1"
        else:
            action = next(iter(context["actions"]))
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": json.dumps({"action": action})}}]})

    monkeypatch.setattr(httpx, "post", post)
    policy = LocalModelPolicy(ChatModel("http://localhost/v1", "stub", "unused"))
    out = run_request("Enrich customer level", options, base, ref, policy=policy, **grants())
    assert out.status == "candidate" and out.value[1]["level"] == "gold"
    assert len(observed) == 4
    assert observed[2]["history"][0]["counts"]["duplicates"] == 1
    with pytest.raises(ValueError):
        LocalModelPolicy(ChatModel("https://example.invalid/v1", "stub", "unused"))


def test_register_an_unrelated_capability_without_changing_controller():
    params = dict(inputs={"numbers": [3, 4]}, goal="total", allowed=frozenset({"read_frozen"}),
                  scope=grants()["scope"], accept=lambda value: value == 7)
    tool = Tool("sum_numbers", "1", "Sum local values", ("numbers",), "total",
                "read_frozen", {"integer": "Integers only"}, lambda inputs, p: sum(inputs["numbers"]),
                lambda inputs, p, out: Audit(verified=out == 7))
    assert run(tools=[tool], **params).value == 7
    with pytest.raises(ValueError):
        run(tools=[tool, tool], **params)
    wrong = replace(tool, execute=lambda inputs, p: 6)
    failed = run(tools=[wrong], **params)
    assert failed.reason == "verification_failed" and failed.value is None
    dishonest = replace(wrong, verify=lambda *args: Audit(verified=True))
    blocked = run(tools=[dishonest], **params)
    assert blocked.reason == "terminal_check_failed" and blocked.value is None


def test_registered_alternative_cannot_change_an_unapproved_column():
    base, _, _ = example()
    task = TableTask(date_column="day")

    def invalid_normalizer(inputs, preset):
        rows = [r["data"] for r in inputs["base"]["records"]]
        rows[0].update(day="2026-12-15", amount="0")
        rows[1].update(day="2026-12-16")
        return rows

    alternative = Tool("alternative", "1", "Alternative date method", ("base", "task"), "normalized",
                       "transform", {"default": "dates"}, invalid_normalizer, lambda *args: Audit(verified=True))
    out = run_table(task, base, policy=lambda ctx: next(k for k, a in ctx["actions"].items()
                    if a["tool"] == "alternative"), extra_tools=[alternative], **grants())
    assert out.reason == "terminal_check_failed" and out.value is None
    assert base.records[0]["data"]["amount"] == "120"


def test_precheck_is_enforced_before_invocation():
    called = []
    tool = Tool("probe", "1", "Ineligible", ("input",), "summary", "read_frozen",
                {"default": "No"}, lambda *args: called.append(True), lambda *args: Audit(verified=True),
                precheck=lambda data, p: False)
    result = run(tools=[tool], inputs={"input": 1}, goal="summary", scope=grants()["scope"],
                 allowed=frozenset({"read_frozen"}), accept=lambda x: True)
    assert not called and result.status == "blocked"


def test_unavailable_model_and_unknown_goal_never_enter_planner():
    from nexus.model import ModelError

    base, _, _ = example()
    menu = {"profile": Option("Profile only", TableTask())}

    def unavailable(ctx):
        raise ModelError("unavailable")

    for policy, code in ((unavailable, "model_unavailable"), (lambda ctx: "review", "clarify_goal"),
                         (lambda ctx: "unlisted", "invalid_goal")):
        result = run_request("test", menu, base, policy=policy, **grants())
        assert result.reason == code and not result.trace
