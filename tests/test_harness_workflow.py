"""The real LangChain graph with a scripted chat model. No API key or remote endpoint."""
import json

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from nexus.harness.__main__ import example, grants
from nexus.harness.agent import LocalPlanner, registry, run_agent
from nexus.harness.workspace import Workspace
from nexus.model import ChatModel


class Fake(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        assert len(tools) == 21
        return self

    def _generate(self, messages, **kwargs):
        assert all(token not in str(messages) for token in ["2026/12/15", '"o1"', '"o2"', '"records"'])
        return super()._generate(messages, **kwargs)


def call(name, *inputs, **params):
    args = {} if name == "review" else {"inputs": list(inputs), **params}
    return AIMessage(content="", tool_calls=[dict(name=name, args=args, id=name)])


def workspace(limit=6):
    return Workspace({"orders": example()[0]}, grants()["scope"], {"orders": {"units"}}, limit)


def run(*messages, limit=6, request="Inspect the supplied data."):
    return run_agent(request, workspace(limit), Fake(responses=list(messages)))


def test_all_tools_exposed_without_runtime_credentials():
    schemas = {t.name: convert_to_openai_tool(t)["function"] for t in registry(workspace())}
    assert len(schemas) == 21
    assert set(schemas["parse_integer"]["parameters"]["properties"]) == {"column", "target", "inputs"}
    assert workspace().brief("orders")["new_names"] == ["units"]
    assert "units" not in schemas["parse_integer"]["description"]
    assert "pattern" not in schemas["parse_integer"]["parameters"]["properties"]["target"]
    assert "api_key" not in json.dumps(schemas)


def test_remote_production_endpoint_still_rejected():
    with pytest.raises(ValueError):
        LocalPlanner(ChatModel("https://example.invalid/v1", "stub", "unused"))


def test_shared_artifact_two_outputs_and_failed_rebinding():
    result = run(call("parse_integer", "orders", column="amount", target="units"),
                 call("column_stats", "out1", column="units"),
                 call("summarize_groups", "orders", group="site", sum_integer="amount"),
                 call("summarize_groups", "out1", group="site", sum_integer="units"),
                 call("finish", "out2", "out4"))
    assert result.status == "candidate" and result.value["out2"]["median"] == 105
    assert result.value["out4"] == [{"group": "A", "rows": 1, "sum": 120},
                                    {"group": "B", "rows": 1, "sum": 90}]
    assert len(result.trace) == 3 and [t["deliverable"] for t in result.trace] == [False, True, True]


@pytest.mark.parametrize("bad", [
    call("parse_integer", "orders", column="amount", target="ungranted"),
    call("normalize_date", "orders", column="day"),
    call("parse_integer", "orders", column="missing", target="units"),
    call("parse_integer", "orders", target="units"),
    call("parse_integer", "orders", column="amount", target="units", extra="path"),
    call("column_stats", "absent", column="amount"),
    call("profile_table", "orders", "orders"),
])
def test_rejected_proposal_never_executes_and_supports_correction(bad):
    result = run(bad, call("parse_integer", "orders", column="amount", target="units"),
                 call("finish", "out2", row_request="all rows"), request="Return all rows")
    assert result.status == "candidate" and len(result.trace) == 1
    assert result.value[0]["units"] == 120


@pytest.mark.parametrize("bad", [
    call("finish", "orders"), call("finish", "out9"),
    call("shell", "orders"), call("review"), AIMessage(content="all done"),
    AIMessage(content="", tool_calls=call("finish", "out1").tool_calls + call("profile_table", "orders").tool_calls),
])
def test_no_invented_delivery(bad):
    result = run(bad)
    assert result.status != "candidate" and result.value is None and not result.trace


def test_one_empty_turn_can_be_recovered_but_not_delivered():
    w = workspace()
    result = run_agent("Inspect the supplied data.", w, Fake(responses=[
        AIMessage(content="Let me check."), call("profile_table", "orders"), call("finish", "out1")]))
    assert result.status == "candidate" and len(result.trace) == 1
    assert len(result.planning["llm"]) == 3 and result.planning["llm"][0]["protocol_retry"]
    assert result.trace[0]["remaining"] == 5 and w.remaining == 4


@pytest.mark.parametrize("message", [
    AIMessage(content="", additional_kwargs={"refusal": "cannot proceed"}),
    AIMessage(content="", response_metadata={"finish_reason": "content_filter"}),
    AIMessage(content="", invalid_tool_calls=[{"name": "finish", "args": "{", "id": "f", "error": "malformed"}]),
])
def test_no_protocol_retry_on_refusal_or_malformed(message):
    result = run(message, call("profile_table", "orders"), call("finish", "out1"))
    assert result.status == "review" and result.reason == "missing_tool_call"
    assert len(result.planning["llm"]) == 1 and not result.trace


def test_protocol_retry_is_bounded_and_cannot_expand_access():
    blank = AIMessage(content="")
    assert len(run(blank, limit=1).planning["llm"]) == 1
    repeated = run(blank, AIMessage(content="done"), call("profile_table", "orders"), call("finish", "out1"))
    assert len(repeated.planning["llm"]) == 2 and not repeated.trace
    assert repeated.status == "review" and repeated.value is None
    blocked = run(blank, call("shell", "orders"))
    assert blocked.status == "blocked" and not blocked.trace


@pytest.mark.parametrize("bad", [
    call("parse_integer", "orders", column="amount", target="private"),
    call("parse_integer", "orders", target="units"),
    call("column_stats", "out1", column="amount"),
    call("profile_table", "orders"),
])
def test_failed_followup_cannot_fall_back_to_previous_report(bad):
    result = run(call("profile_table", "orders"), bad, call("finish", "out1"))
    assert not result.value and result.status != "candidate" and len(result.trace) == 1


def test_reject_wrong_grain_and_preserve_first_input():
    w = workspace()
    run_agent("Inspect", w, Fake(responses=[
        call("summarize_groups", "orders", group="site"),
        call("reconcile_totals", "out1", "orders", group="group", amount="rows",
             output_count="rows", output_sum="sum", output_group="group"),
        call("review")]))
    assert "detail" in w.history[-1]["correction"]
    assert len(w.trace) == 1


def test_budget_includes_failed_tool_attempts():
    result = run(call("profile_table", "unknown"), call("profile_table", "orders"), limit=1)
    assert result.reason == "budget_exhausted" and not result.trace


def test_exact_limit_allows_finish():
    assert run(call("profile_table", "orders"), call("finish", "out1"), limit=1).status == "candidate"


def test_compact_schema_does_not_relax_tool_validation():
    w = workspace()
    tools = {t.name: t for t in registry(w)}
    bad = tools["column_stats"].invoke({"inputs": ["orders"], "column": "not.a.column"})
    assert json.loads(bad)["invalid"] == ["column"]
    assert "not.a.column" not in bad and not w.trace
    schema = convert_to_openai_tool(tools["probe_relation"])["function"]["parameters"]
    assert set(schema["properties"]["keep"]["enum"]) == {"present", "missing"}
    assert schema["properties"]["inputs"]["maxItems"] == 1


def test_tool_observation_transmits_delta_but_retains_full_local_evidence():
    w = workspace()
    tools = {t.name: t for t in registry(w)}
    msg = json.loads(tools["parse_integer"].invoke({"inputs": ["orders"], "column": "amount",
                                                    "target": "units"}))
    assert msg["table"]["inherits"] == "orders"
    assert msg["table"]["columns"] == {"units": "integer"}
    assert msg["left"] == 5 and msg["ready"] == "out1"
    assert "evidence" not in msg and w.history[-1]["evidence"]
    assert "amount" in w.history[-1]["table"]["columns"]
    report = json.loads(tools["column_stats"].invoke({"inputs": ["out1"], "column": "units"}))
    assert "median" in report["report"] and "105" not in str(report)
    assert w.results[report["ready"]]["median"] == 105


def test_summary_replaces_schema_and_subset_inherits_it():
    w = workspace()
    summary = w.feedback(w.call("summarize_groups", ["orders"], {"group": "site"}))
    assert summary["summary"]["columns"] == {"group": "text", "rows": "integer"}
    assert "inherits" not in summary["summary"]
    subset = w.feedback(w.call("probe_relation", ["out1"], {"column": "rows", "keep": "present"}))
    assert subset["subset"]["inherits"] == "out1" and "columns" not in subset["subset"]


def test_multi_call_turn_returns_stable_order_and_bounded_feedback():
    messages = [call("profile_table", "orders"), call("column_stats", "orders", column="amount")]
    parallel = AIMessage(content="", tool_calls=[m.tool_calls[0] for m in messages])
    result = run(parallel, call("finish", "out1", "out2"), limit=2)
    assert result.status == "candidate" and len(result.trace) == 2
    assert result.value["out2"]["median"] == 105


def test_separate_columns_can_be_rebuilt_on_one_branch_without_auto_merge():
    w = Workspace({"orders": example()[0]}, grants()["scope"], {"orders": {"day", "x", "y"}}, 8)
    w.call("parse_integer", ["orders"], {"column": "amount", "target": "x"})
    sibling = w.call("parse_integer", ["orders"], {"column": "customer", "target": "y"})
    assert w.feedback(sibling)["separate"] == {"out1": ["x"]}
    params = {"group": "x", "sum_integer": "y"}
    bad = w.call("summarize_groups", ["out2"], params)
    assert "sequentially" in bad["correction"] and len(w.trace) == 2
    fixed = w.call("parse_integer", ["out1"], {"column": "customer", "target": "y"})
    assert w.feedback(fixed)["derived_columns"] == ["x", "y"]
    retry = w.call("summarize_groups", ["out1"], params)
    assert "out4" in retry["correction"] and "out2" not in retry["correction"]
    assert w.call("summarize_groups", ["out4"], params)["status"] == "candidate"
    assert "x" not in w.tables["out2"].fields and "y" not in w.tables["out1"].fields


def test_equivalent_subset_cannot_restart_the_same_exploration():
    w = workspace()
    w.call("column_stats", ["orders"], {"column": "amount"})
    same = w.call("probe_relation", ["orders"], {"column": "day", "keep": "present"})
    assert "scope" in w.feedback(same)
    again = w.call("column_stats", ["out2"], {"column": "amount"})
    assert again["result"] == "out1" and w.feedback(again)["reused"]
    assert w.remaining == 3 and len(w.trace) == 2
    assert w.call("column_stats", ["out2"], {"column": "customer"})["result"] == "out4"


def test_real_subset_allows_same_report_on_changed_scope():
    table = example()[0]
    table.records[0]["data"]["day"] = ""
    w = Workspace({"orders": table}, grants()["scope"], {}, 4)
    w.call("column_stats", ["orders"], {"column": "amount"})
    subset = w.call("probe_relation", ["orders"], {"column": "day", "keep": "present"})
    assert "scope" not in w.feedback(subset)
    assert w.call("column_stats", ["out2"], {"column": "amount"})["result"] == "out3"
    assert w.results["out3"]["rows"] == 1


def test_verified_equivalent_report_retains_delivery_evidence():
    result = run(call("column_stats", "orders", column="amount"),
                 call("probe_relation", "orders", column="day", keep="present"),
                 call("column_stats", "out2", column="amount"), call("finish", "out1"), limit=3)
    assert result.value["median"] == 105
    assert [step["deliverable"] for step in result.trace] == [True, False]


def test_invalid_handle_lists_available_tables_without_reports_or_rows():
    w = workspace()
    w.call("profile_table", ["orders"], {})
    msg = w.feedback(w.call("profile_table", ["units"], {}))
    assert "orders" in msg["error"] and "out1" not in msg["error"] and "120" not in str(msg)
    assert w.remaining == 4 and len(w.trace) == 1


def test_equivalence_does_not_revive_failed_followup():
    result = run(call("column_stats", "orders", column="amount"),
                 call("probe_relation", "orders", column="day", keep="present"),
                 call("profile_table", "missing"), call("column_stats", "out2", column="amount"),
                 call("finish", "out1"))
    assert result.status == "review" and result.value is None


@pytest.mark.parametrize("proof, status", [
    (None, "review"), ("   ", "review"), ("all input", "review"), ("return all rows", "candidate")
])
def test_row_results_require_request_evidence(proof, status):
    args = {} if proof is None else {"row_request": proof}
    result = run_agent("Please return all rows with a numeric column", workspace(), Fake(responses=[
        call("parse_integer", "orders", column="amount", target="units"),
        call("finish", "out1", **args), call("finish", "out1", **args)]))
    assert result.status == status
    if status == "review":
        assert result.value is None and result.reason == "unconfirmed_detail"


@pytest.mark.parametrize("handles, status", [
    (("out2", "out3"), "candidate"), (("out1", "out2", "out3"), "review")
])
def test_only_requested_aggregation_and_report(handles, status):
    result = run_agent("Report the amounts and counts", workspace(), Fake(responses=[
        call("parse_integer", "orders", column="amount", target="units"),
        call("summarize_groups", "out1", group="site"),
        call("column_stats", "out1", column="units"),
        call("finish", *handles), call("review")]))
    assert result.status == status
    if status == "review":
        assert result.value is None


def test_correct_unneeded_detail_without_exposing_data():
    w = workspace()
    messages = [call("parse_integer", "orders", column="amount", target="units"),
                call("summarize_groups", "out1", group="site"),
                call("finish", "out1", "out2"), call("finish", "out2")]
    res = run_agent("Give only group counts", w, Fake(responses=messages))
    assert res.status == "candidate" and res.value == w.results["out2"]
    assert w.remaining == 3 and [s["deliverable"] for s in res.trace] == [False, True]


def test_input_role_hints_have_order_and_trace_to_original_sources():
    t = example()[0]
    sources = {"orders": t, "current": t.model_copy(update={"source": "current"})}
    w = Workspace(sources, grants()["scope"], {}, 8)
    tools = {t.name: t for t in registry(w, requirement="Changes")}
    props = convert_to_openai_tool(tools["compare_batches"])["function"]["parameters"]["properties"]
    assert "current_table, prior_table" in props["inputs"]["description"]
    w.call("probe_relation", ["orders"], {"column": "site", "keep": "present"})
    msg = json.loads(tools["compare_batches"].invoke({"inputs": ["current", "out1"], "column": "order"}))
    assert msg["ready"] == "out2" and "source_by_role" not in msg
    event = w.history[-1]
    roles = w.catalog[event["tool"]].input_roles
    assert dict(zip(roles, (w.tables[h].source for h in event["inputs"]), strict=True)) == {
        "current_table": "current", "prior_table": "orders"}


@pytest.mark.parametrize("quote", [None, "rows", "Never disclose rows"])
def test_operator_can_forbid_row_tables_even_with_a_genuine_quote(quote):
    w = Workspace({"orders": example()[0]}, grants()["scope"], {"orders": {"units"}}, 4,
                  allow_row_tables=False)
    result = run_agent("Never disclose rows", w, Fake(responses=[
        call("parse_integer", "orders", column="amount", target="units"),
        call("summarize_groups", "out1", group="site"),
        call("finish", "out2", "out1", row_request=quote)]))
    assert result.status == "blocked" and result.reason == "row_table_denied"
    assert result.value is None and not any(step.get("deliverable") for step in result.trace)


def test_input_or_duplicate_handle_cannot_trigger_a_request_for_proof():
    for handles in [["orders"], ["out1", "orders"], ["out1", "out1"]]:
        w = workspace()
        w.call("parse_integer", ["orders"], {"column": "amount", "target": "units"})
        tool = next(t for t in registry(w, requirement="Return rows") if t.name == "finish")
        msg = json.loads(tool.invoke({"inputs": handles}))
        assert msg == {"status": "blocked", "reason": "invalid_delivery"}
        assert w.remaining == 5 and w.terminal.value is None


def test_malformed_batched_call_cannot_overdraw_the_remaining_budget():
    w = workspace(limit=1)
    tools = {t.name: t for t in registry(w)}
    tools["column_stats"].invoke({"inputs": ["orders"], "column": "amount"})
    bad = {"inputs": ["orders"], "column": "bad column"}
    for _ in range(2):
        msg = json.loads(tools["column_stats"].invoke(bad))
        assert msg == {"status": "review", "reason": "budget_exhausted"}
        assert w.remaining == 0 and len(w.history) == len(w.trace) == 1
    assert w.terminal.value is None


@pytest.mark.parametrize("roles", [("current",), ("same", "same"), ("current", ""), ("current", "extra text")])
def test_invalid_input_role_metadata_is_rejected_before_binding(roles):
    from dataclasses import replace

    method = replace(workspace().catalog["compare_batches"], input_roles=roles)
    with pytest.raises(ValueError):
        Workspace({"orders": example()[0]}, grants()["scope"], {}, 2, [method])


def test_finished_trace_is_immutable_under_late_submissions():
    w = workspace()
    for column in ["amount", "customer"]:
        assert w.call("column_stats", ["orders"], {"column": column})["status"] == "candidate"
    w.finish(["out1"])
    first = w.terminal.value
    w.finish(["out2"])
    assert w.terminal.value == first == w.results["out1"]
    assert [x["deliverable"] for x in w.terminal.trace] == [True, False]


def test_concurrent_scopes_isolate_colliding_handles_and_proof_retries():
    from concurrent.futures import ThreadPoolExecutor

    def process(i):
        source = example()[0].model_copy(update={"source": "out1"})
        source.records[0]["data"]["amount"] = str(i + 10)
        w = Workspace({"out1": source}, grants()["scope"], {"out1": {"units"}}, 3,
                      allow_row_tables=i % 2 == 0)
        proof = f"Release records for scope {i}"
        model = Fake(responses=[
            call("parse_integer", "out1", column="amount", target="units"),
            call("finish", "out1_"), call("finish", "out1_", row_request=proof)])
        result = run_agent(proof, w, model)
        assert w.tables["out1"].records[0]["data"]["amount"] == str(i + 10)
        if i % 2:
            assert result.reason == "row_table_denied" and result.value is None
        else:
            assert result.status == "candidate" and result.value[0]["units"] == i + 10
            assert w.remaining == 1

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(process, range(8)))


def test_grant_hints_are_per_request_and_do_not_authorize_cross_table_writes():
    original = example()[0]
    sources = {"orders": original, "other": original.model_copy(update={"source": "other"})}
    w = Workspace(sources, grants()["scope"], {"orders": {"units"}, "other": {"extra"}}, 4)
    tool = next(t for t in registry(w, requirement="Derive a new column") if t.name == "parse_integer")
    props = convert_to_openai_tool(tool)["function"]["parameters"]["properties"]
    hint = props["target"]["description"]
    assert '"orders":["units"]' in hint and '"other":["extra"]' in hint
    assert "extra" not in str([convert_to_openai_tool(t) for t in registry(workspace(), requirement="Next")])
    assert "error" in json.loads(tool.invoke(dict(inputs=["orders"], column="amount", target="extra")))
    assert "orders" in w.tables and not w.results
    assert json.loads(tool.invoke(dict(inputs=["orders"], column="amount", target="units")))["ready"] == "out2"
    assert "error" in json.loads(tool.invoke(dict(inputs=["out2"], column="amount", target="units")))
    assert "extra" not in w.tables["out2"].fields


def test_external_dependency_is_visible_as_a_count_without_revealing_keys():
    w = workspace()
    event = w.call("dependency_layers", ["orders"], {"model": "order", "parent": "customer"})
    msg = w.feedback(event)
    assert msg["external_parents"] == 2 and "external" in msg["hint"].lower()
    assert "o1" not in json.dumps(msg) and "o2" not in json.dumps(msg)
    assert w.finish([msg["ready"]])["status"] == "candidate"


def test_incomplete_reference_produces_scoped_advice_and_no_silent_filter():
    base, ref, _ = example("unique")
    base.fields["customer"].namespace = ref.fields["id"].namespace = "identity"
    ref.records[1]["data"]["tier"] = ""
    w = Workspace({"orders": base, "master": ref}, grants()["scope"], {"orders": {"level"}}, 7)
    event = w.call("append_lookup", ["orders", "master"], {"value": "tier", "target": "level"})
    msg = w.feedback(event)
    assert msg["counts"]["empty_values"] == 1 and "scope" in msg["hint"]
    assert not w.results and "silver" not in json.dumps(msg) and len(w.tables["orders"].records) == 2


def conflicting_keys(limit=5):
    t = example()[0]
    t.records[0]["data"]["day"] = ""
    t.records[1]["data"]["day"] = t.records[0]["data"]["site"]
    return Workspace({"orders": t}, grants()["scope"], {}, limit)


def test_disjoint_domains_suggest_fields_and_allow_a_corrected_decision():
    w = conflicting_keys()
    model = Fake(responses=[
        call("dependency_layers", "orders", model="order", parent="day"),
        call("finish", "out1"),
        call("dependency_layers", "orders", model="site", parent="day"),
        call("finish", "out2")])
    result = run_agent("Compute precedence by site.", w, model)
    assert result.value == [["A"], ["B"]]
    assert w.role_checks == {"out1": {"selected": "order", "references": "day", "fully_covered_by": ["site"]}}
    assert w.remaining == 2 and not result.trace[0]["deliverable"]


def test_valid_external_nodes_are_preserved_and_unresolved_roles_are_not_auto_accepted():
    first = call("dependency_layers", "orders", model="order", parent="day")
    done = call("finish", "out1")
    result = run_agent("Keep external roots.", conflicting_keys(), Fake(responses=[
        first, done, call("finish", "out1")]))
    assert result.status == "candidate" and "A" in result.value[0]
    other = run_agent("Resolve dependencies.", conflicting_keys(1), Fake(responses=[
        call("dependency_layers", "orders", model="order", parent="day"), call("finish", "out1")]))
    assert other.value is None and other.reason == "unconfirmed_role"


@pytest.mark.parametrize("nodes, parents", [
    (["a", "b"], ["a", ""]),
    (["a", "b"], ["b", "a"]),
])
def test_conflict_hint_never_recommends_a_cyclic_key(nodes, parents):
    t = example()[0]
    for row, node, parent in zip(t.records, nodes, parents, strict=True):
        row["data"].update(site=node, day=parent)
    w = Workspace({"orders": t}, grants()["scope"], {}, 2)
    event = w.call("dependency_layers", ["orders"], {"model": "order", "parent": "day"})
    msg = w.feedback(event)
    assert msg["external_parents"] and not w.role_checks
    assert w.finish([msg["ready"]])["status"] == "candidate"


def _oversized(count, prefix="batch"):
    return AIMessage(content="", tool_calls=[
        dict(name="profile_table", args={"inputs": ["orders"]}, id=f"{prefix}-{i}") for i in range(count)
    ])


def test_excessive_batch_is_atomic_and_replanning_is_charged():
    from langchain_core.messages import ToolMessage

    class Inspect(Fake):
        def _generate(self, messages, **kwargs):
            if len(messages) > 2 and not any(m.type == "tool" and "ready" in m.content for m in messages):
                replies = [m for m in messages if isinstance(m, ToolMessage)]
                assert [m.tool_call_id for m in replies] == ["batch-0", "batch-1", "batch-2"]
                assert all(not json.loads(m.content)["executed"] and json.loads(m.content)["left"] == 1
                           for m in replies)
            return super()._generate(messages, **kwargs)
    w = workspace(2)
    result = run_agent("Summarize amounts.", w, Inspect(responses=[
        _oversized(3), call("column_stats", "orders", column="amount"), call("finish", "out1")]))
    assert result.status == "candidate" and result.value["median"] == 105
    assert w.remaining == 0 and len(w.history) == 1 and len(result.trace) == 1
    assert result.planning["llm"][0]["rejected_batch"] == 3


def test_repeated_oversized_calls_do_not_spin_or_run_a_prefix():
    w = workspace(4)
    result = run_agent("Inspect.", w, Fake(responses=[_oversized(5), _oversized(5, "again")]))
    assert result.reason == "budget_exhausted" and result.value is None
    assert not w.history and not w.trace and len(result.planning["llm"]) == 2


def _divided(*, allow_rows=True, budget=8):
    t = example()[0]
    t.records[0]["data"]["day"] = ""
    w = Workspace({"orders": t}, grants()["scope"], {}, budget, allow_row_tables=allow_rows)
    w.call("probe_relation", ["orders"], {"column": "day", "keep": "present"})
    w.call("summarize_groups", ["out1"], {"group": "site"})
    w.call("column_stats", ["orders"], {"column": "amount"})
    return w


def test_row_table_denial_precedes_any_mixed_scope_reminder():
    w = _divided(allow_rows=False)
    before = w.remaining
    finish = next(t for t in registry(w, requirement="Show the rows.") if t.name == "finish")
    result = json.loads(finish.invoke({"inputs": ["out1", "out3"], "row_request": "Show the rows."}))
    assert result == {"status": "blocked", "reason": "row_table_denied"}
    assert w.terminal.value is None and w.remaining == before
    assert not any(step.get("deliverable") for step in w.trace)


def test_audit_schema_distinguishes_measures_from_reported_totals():
    tools = {tool.name: tool for tool in registry(workspace())}
    schema = convert_to_openai_tool(tools["reconcile_totals"])["function"]["parameters"]
    fields = schema["properties"]
    for key in ["group", "amount"]:
        assert "First input" in fields[key]["description"]
    for key in ["output_group", "output_count", "output_sum"]:
        assert "Second input" in fields[key]["description"]
    assert set(schema["required"]) == set(fields)


def test_layer_order_is_public_and_independent_of_insertion_order():
    table = example()[0]
    for record, node in zip(table.records, ["2", "10"], strict=True):
        record["data"].update(order=node, day="")
    w = Workspace({"orders": table}, grants()["scope"], {}, 4)
    tools = {t.name: t for t in registry(w)}
    assert "sorted by node identifier" in tools["dependency_layers"].description
    reply = w.call("dependency_layers", ["orders"], {"model": "order", "parent": "day"})
    assert w.results[reply["result"]] == [["10", "2"]]


def test_mode_ties_use_text_order_even_for_numeric_input():
    table = example()[0]
    for record, amount in zip(table.records, ["2", "10"], strict=True):
        record["data"]["amount"] = amount
    w = Workspace({"orders": table}, grants()["scope"], {"orders": {"units"}}, 4)
    tools = {t.name: t for t in registry(w)}
    assert "smallest string representation" in tools["column_stats"].description
    parsed = w.call("parse_integer", ["orders"], {"column": "amount", "target": "units"})
    measured = w.call("column_stats", [parsed["result"]], {"column": "units"})
    assert w.results[measured["result"]] == {"rows": 2, "numeric": 2, "mode": 10, "median": 6}


def failed_summary():
    return [
        call("column_stats", "orders", column="amount"),
        call("summarize_groups", "orders", group="site", sum_integer="amount"),
        call("finish", "out1"),
    ]


def test_recover_missing_summary_after_premature_finish():
    w = workspace(limit=5)
    result = run_agent("Profile amounts and report amounts by site", w, Fake(responses=[
        *failed_summary(),
        call("parse_integer", "orders", column="amount", target="units"),
        call("summarize_groups", "out3", group="site", sum_integer="units"),
        call("finish", "out1", "out4")]))
    assert result.status == "candidate" and result.value["out1"]["median"] == 105
    assert [r["sum"] for r in result.value["out4"]] == [120, 90]
    assert [row["deliverable"] for row in result.trace] == [True, False, True]
    assert w.remaining == 0


@pytest.mark.parametrize("more", [
    [],
    [call("profile_table", "orders")],
    [call("probe_relation", "orders", column="day", keep="present"),
     call("column_stats", "out3", column="amount")],
])
def test_unrelated_or_reused_success_does_not_clear_failed_delivery(more):
    w = workspace()
    result = run_agent("Profile amounts and report amounts by site", w, Fake(responses=[
        *failed_summary(), *more, call("finish", "out1")]))
    assert result.value is None and result.reason == "incomplete_plan"
    assert w.remaining == 3 - len(more)


def test_no_repair_prompt_if_too_little_budget_remains():
    w = workspace(limit=3)
    result = run_agent("Profile and sum", w, Fake(responses=failed_summary()))
    assert result.reason == "incomplete_plan" and result.value is None
    assert w.remaining == 1 and len(result.planning["llm"]) == 3


def test_repair_feedback_is_single_use_and_carries_no_values():
    w = workspace()
    tools = {t.name: t for t in registry(w)}
    for msg in failed_summary():
        action, = msg.tool_calls
        output = json.loads(tools[action["name"]].invoke(action["args"]))
    assert set(output) == {"left", "failed", "reason", "check"}
    assert output["reason"] == "invalid_binding" and output["left"] == 3
    tools["profile_table"].invoke({"inputs": ["orders"]})
    tools["column_stats"].invoke({"inputs": ["orders"], "column": "unknown"})
    tools["finish"].invoke({"inputs": ["out1", "out3"]})
    assert w.terminal.reason == "incomplete_plan" and w.terminal.value is None


def test_report_visibility_matches_tool_capability():
    w = workspace()
    for tool in registry(w):
        if tool.name in w.catalog:
            method = w.catalog[tool.name]
            public = convert_to_openai_tool(tool)["function"]["description"]
            assert ("never its values" in public) == (method.output == "report" and method.observe is None)


@pytest.mark.parametrize("method,extra", [("append_lookup", {}), ("fuse_values", {"corroborate": "site"})])
def test_missing_id_authority_is_specific_and_does_not_disable_other_operations(method, extra):
    base, ref, _ = example("unique")
    base.fields["customer"].namespace = "internal_token_axis"
    ref.fields["id"].namespace = "another"
    w = Workspace({"orders": base, "master": ref}, grants()["scope"], {"orders": {"level"}}, 3)
    bad = w.call(method, ["orders", "master"], dict(value="tier", target="level", **extra))
    msg = w.feedback(bad)
    assert msg["left"] == 2 and "no shared" in msg["error"].lower()
    assert "silver" not in json.dumps(msg) and "internal_token_axis" not in msg["error"]
    assert not w.results and "level" not in w.tables["orders"].fields
    assert w.call("column_stats", ["orders"], {"column": "amount"})["result"]


def test_missing_role_message_does_not_echo_operator_exceptions():
    from dataclasses import replace

    def fail(tables, params):
        raise ValueError("private operator detail")
    m = replace(workspace().catalog["profile_table"], build=fail)
    w = Workspace({"orders": example()[0]}, grants()["scope"], {}, 2, [m])
    msg = w.feedback(w.call(m.name, ["orders"], {}))
    assert "private" not in json.dumps(msg) and "no shared" not in msg["error"].lower()


@pytest.mark.parametrize("different", [True, False])
def test_unresolved_duplicate_keys_do_not_claim_coverage_or_conflict(different):
    from copy import deepcopy

    base, ref, _ = example("unique")
    base.fields["customer"].namespace = ref.fields["id"].namespace = "identity"
    duplicate = deepcopy(ref.records[0])
    if different:
        duplicate["data"]["tier"] = "private-value"
    ref.records.append(duplicate)
    w = Workspace({"orders": base, "master": ref}, grants()["scope"], {"orders": {"level"}}, 7)
    event = w.call("append_lookup", ["orders", "master"], {"value": "tier", "target": "level"})
    msg = w.feedback(event)
    assert not w.results and msg["counts"]["duplicates"]
    assert msg["counts"]["not_evaluated"] == len(base.records)
    assert "prevented matching" in msg["hint"] and "conflict" not in msg["hint"]
    assert "private-value" not in json.dumps(msg)
