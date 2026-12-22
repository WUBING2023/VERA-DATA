"""Regression cases for namespace discovery, step accounting and goal selection."""
from pathlib import Path

import pytest

from nexus.harness.__main__ import example, grants
from nexus.harness.contracts import Lookup, TableTask
from nexus.harness.local import Job, execute
from nexus.harness.tables import run_table


def inventory():
    root = Path(__file__).resolve().parents[1] / "docs/agent-harness/inventory"
    return Job.model_validate_json((root / "job.json").read_bytes()), root


def test_inventory_discovery_is_an_input_to_an_audited_join():
    job, root = inventory()
    name, result = execute(job, root, goal="totals")
    assert name == "totals" and result.status == "candidate"
    assert [t["preset"] for t in result.trace] == ["namespace", "single", "composite", "exact", "exact"]
    discovery, single, composite, append, summary = result.trace
    assert discovery["artifact"] == single["inputs"]["task"] == composite["inputs"]["task"]
    assert single["counts"]["not_evaluated"] == 3 and single["counts"]["missing"] == 0
    assert composite["artifact"] == append["inputs"]["link"]
    assert append["artifact"] == summary["inputs"]["enriched"]
    assert result.value == [{"group": "parts", "rows": 1, "sum": 5}, {"group": "tools", "rows": 2, "sum": 20}]


@pytest.mark.parametrize("issue", ["missing_roles", "ambiguous_roles", "incompatible_roles"])
def test_uncertain_identity_never_reaches_lookup(issue):
    base, ref, _ = example("unique")
    base.fields["customer"].namespace = "client"
    if issue != "missing_roles":
        ref.fields["id"].namespace = "client"
    if issue == "ambiguous_roles":
        base.fields["order"].namespace = "client"
    if issue == "incompatible_roles":
        ref.fields["id"].type = "integer"
        for r in ref.records:
            r["data"]["id"] = int(r["data"]["id"])
    task = TableTask(lookup=Lookup(discover_by=("client",), value="tier", target="level"))
    result = run_table(task, base, ref, **grants())
    assert result.status == "review" and result.value is None
    assert len(result.trace) == 1 and result.trace[0]["counts"][issue] == 1


def test_sibling_steps_reserved_even_when_policy_prefers_single_key():
    base, ref, lookup = example()
    task = TableTask(date_column="day", lookup=lookup)
    result = run_table(task, base, ref, policy=lambda ctx: next(
        (k for k, a in ctx["actions"].items() if a["tool"] == "measure_link"), next(iter(ctx["actions"]))),
        max_steps=3, **grants())
    assert [step["preset"] for step in result.trace] == ["composite", "strict", "exact"]
    assert result.status == "candidate"


def test_free_text_is_only_sent_for_routing_and_refusal_reads_no_files(tmp_path):
    job, root = inventory()
    raw = "profile only, request 123"
    name, result = execute(job, tmp_path, requirement=raw, policy=lambda ctx: "review")
    assert name is None and result.reason == "clarify_goal"

    def policy(ctx):
        if "request" in ctx:
            assert ctx["request"] == raw and "M001" not in str(ctx)
            return "goal0"
        assert raw not in str(ctx) and "M001" not in str(ctx)
        assert ctx["approved_goal"] == job.goals["profile"].description
        return next(iter(ctx["actions"]))

    name, result = execute(job, root, requirement=raw, policy=policy)
    assert name == "profile" and result.status == "candidate"
