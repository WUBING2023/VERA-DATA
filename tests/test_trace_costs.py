import json

import pytest

from research.trace_costs import analyze, summarize


def submitted():
    actions = [
        dict(tool="derive", inputs=["source"], result="a"),
        dict(tool="check", inputs=["source"], result="b"),
        dict(tool="inspect", reason="invalid_binding"),
        dict(tool="count", inputs=["a"], result="c"),
        dict(tool="count", inputs=["a"], result="c", reused=True),
    ]
    finish = dict(name="finish", arguments=json.dumps(dict(inputs=["c", "a"])))
    return dict(id="task", status="candidate", history=actions,
                calls=[dict(http=200, usage={"total_tokens": 20}, decision=[finish])])


def test_shared_predecessor_and_reused_handles_count_once():
    result = analyze(submitted())
    assert result["submitted_path"] == {"derive": 1, "count": 1}
    assert result["rejected"] == {"inspect": 1}
    assert result["outside"] == {"check": 1}
    assert result["counts"]["tokens"] == 20


def test_no_implied_savings_or_cost_estimates_after_no_response():
    trace = dict(submitted(), status="review", calls=[{}])
    result = analyze(trace)
    assert not result["outside"] and not result["submitted_path"]
    assert result["counts"]["http_failures"] == result["counts"]["missing_usage"] == 1
    assert not result["counts"]["tokens"]


def test_ambiguous_or_incomplete_provenance_is_rejected():
    with pytest.raises(ValueError):
        summarize([submitted(), submitted()])
    for mutation in [dict(result="a"), dict(result="d"), dict(inputs=["c"])]:
        trace = submitted()
        trace["history"][0 if "inputs" in mutation else 3].update(mutation)
        with pytest.raises(ValueError):
            analyze(trace)
