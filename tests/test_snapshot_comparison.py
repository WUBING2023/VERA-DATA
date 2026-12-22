"""Compare authorized versions without treating one source as two independent witnesses."""
from copy import deepcopy

import pytest

from nexus.harness.__main__ import example, grants
from nexus.harness.tables import TableTask, run_table
from nexus.harness.workspace import Workspace


def versions():
    before = example()[0]
    after = before.model_copy(deep=True)
    after.records[0]["data"]["amount"] = "233"
    after.records[1]["data"]["order"] = "o3"
    return before, after


def test_snapshot_roles_are_positional_with_one_source():
    before, after = versions()
    original = deepcopy([before, after])
    for a, b, added, removed in [(before, after, "o3", "o2"), (after, before, "o2", "o3")]:
        result = run_table(TableTask(compare_by="order"), b, a, **grants())
        assert result.status == "candidate"
        assert result.value == {"inserted": [added], "removed": [removed], "updated": ["o1"]}
        assert len(result.trace) == 1 and result.trace[0]["usable"]
    assert [before, after] == original


def test_equal_versions_are_comparable_but_one_object_cannot_supply_both_roles():
    before, _ = versions()
    task = TableTask(compare_by="order")
    with pytest.raises(ValueError, match="distinct"):
        run_table(task, before, before, **grants())
    assert run_table(task, before, before.model_copy(deep=True), **grants()).value == {
        "inserted": [], "removed": [], "updated": []}


def test_other_reference_methods_and_read_grants_remain_restricted():
    before, after = versions()
    for task in [TableTask(discover=True), TableTask(lookup=example()[2])]:
        with pytest.raises(ValueError, match="distinct"):
            run_table(task, before, after, **grants())
    with pytest.raises(ValueError, match="permission"):
        run_table(TableTask(compare_by="order"), before, after, **{**grants(), "allowed": frozenset()})


def test_comparison_validates_inputs_and_rejects_duplicate_ids():
    before, after = versions()
    task = TableTask(compare_by="order")
    with pytest.raises(ValueError, match="distinct"):
        run_table(task, before, **grants())
    after.records.append(deepcopy(after.records[0]))
    result = run_table(task, before, after, **grants())
    assert result.value is None and result.status != "candidate"
    after.fields["amount"] = after.fields["amount"].model_copy(update={"namespace": "different"})
    with pytest.raises(ValueError, match="comparable"):
        run_table(task, before, after, **grants())


def test_derived_summaries_compare_under_original_read_scope():
    source = example()[0]
    source.records[1]["data"]["day"] = ""
    w = Workspace({source.source: source}, grants()["scope"], {}, 5, allow_row_tables=False)
    def use(name, inputs, **kwargs):
        return w.call(name, inputs, kwargs)["result"]

    full = use("summarize_groups", [source.source], group="site")
    subset = use("probe_relation", [source.source], column="day", keep="present")
    part = use("summarize_groups", [subset], group="site")
    assert w.call("compare_batches", [part, part], {"column": "group"})["reason"] == "invalid_binding"
    delta = use("compare_batches", [part, full], column="group")
    assert w.remaining == 0
    assert w.tables[part].source == w.tables[full].source == source.source
    assert w.trace[-1]["handles"] == [part, full]
    w.finish([delta])
    assert w.terminal.value == {"inserted": [], "removed": ["B"], "updated": []}
