import pytest

from research.paired_harness import compare


def record(key, success=True, status="candidate"):
    return {"id": key, "passed": success, "status": status, "tokens": 10}


def test_paired_scores_keep_non_delivery_and_reorder_by_identity():
    reference = [record(str(i), False, "review") for i in range(6)]
    candidate = [record(str(i)) for i in reversed(range(6))]
    result = compare(reference, candidate)
    assert result["gains"] == list("012345")
    assert result["exact_p"] == 0.03125
    assert result["control"]["undelivered"] == result["gains"]
    assert result["candidate"]["wrong"] == []
    assert compare(reference, reference)["exact_p"] == 1


def test_failure_and_abstention_have_different_guardrails():
    result = compare([record("A", False)], [record("A", False, "blocked")])
    assert result["control"]["wrong"] == ["A"]
    assert result["candidate"]["undelivered"] == ["A"]
    assert result["delta_pp"] == 0


@pytest.mark.parametrize("run", [[], [record("A"), record("A")], [record("B")], [record("A", True, "review")]])
def test_incomplete_or_inconsistent_pairs_are_not_scored(run):
    with pytest.raises(ValueError):
        compare([record("A")], run)


def test_refusal_needs_a_separate_manifest_and_an_explicit_decision():
    answer = record("x", status="review") | {"reason": "planner_abstained"}
    failure = record("x", False, "review") | {"reason": "budget_exhausted"}
    comparison = compare([failure], [answer], expected_refusals={"x"})
    assert comparison["gains"] == ["x"]
    assert comparison["control"]["missed_refusals"] == ["x"]
    assert comparison["candidate"]["correct_refusals"] == ["x"]
    assert comparison["candidate"]["undelivered"] == []
    for invalid in (record("x"), failure | {"passed": True}, record("x", status="blocked")):
        with pytest.raises(ValueError):
            compare([answer], [invalid], expected_refusals={"x"})
    with pytest.raises(ValueError):
        compare([answer], [answer])
    with pytest.raises(ValueError):
        compare([answer], [answer], expected_refusals={"x", "y"})


def test_delivery_on_an_infeasible_task_is_counted_as_wrong():
    outputs = [record("x", False), record("y")]
    stats = compare(outputs, outputs, expected_refusals={"x"})["candidate"]
    assert stats["wrong"] == stats["missed_refusals"] == ["x"]
    assert stats["passed"] == 1
