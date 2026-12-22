import gzip
import hashlib
import json

import pytest

from research.replay_release import grade, load, outcome


def test_delivery_comparison_requires_every_requested_product():
    products = [{"rows": 3}, [{"group": "one", "sum": 14}]]
    assert outcome({"a": products[1], "b": products[0]}, products)
    assert not outcome({"a": products[0]}, products)
    assert not outcome({"a": products[0], "b": products[0]}, products)
    assert not outcome({"a": products[0], "b": products[1], "c": 5}, products)
    assert not outcome({"rows": 3, "private": 10}, products[:1])


def test_replay_requires_explicit_abstention_without_an_output():
    review = dict(status="review", reason="planner_abstained", actual=None)
    assert grade({"infeasible": True}, review, True, ())
    for fault in [dict(reason="model_unavailable"), dict(reason="budget_exhausted"),
                  dict(actual={"bad": 1}), dict(status="candidate")]:
        assert not grade({"infeasible": True}, review | fault, True, ())


def test_replay_checks_archive_before_decompression(tmp_path):
    artifact = tmp_path / "sample.json.gz"
    raw = gzip.compress(json.dumps({"a": 1}).encode())
    artifact.write_bytes(raw)
    artifact.with_suffix(".sha256").write_text(hashlib.sha256(raw).hexdigest())
    assert load(artifact) == {"a": 1}
    artifact.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="sample"):
        load(artifact)


def test_new_experiment_keeps_records_answers_and_credentials_out_of_messages(monkeypatch):
    import httpx

    from nexus.model import ChatModel
    from research.run_release import run_one

    calls = []

    def respond(self, request):
        body = json.loads(request.content)
        assert "PRIVATE_ROW" not in str(body)
        assert "secret-for-test" not in str(body)
        assert len(body["tools"]) == 21
        calls.append(request)
        name, args = ("profile_table", ["inventory"]) if len(calls) == 1 else ("finish", ["out1"])
        message = {"role": "assistant", "content": None, "reasoning_content": "private thought",
                   "tool_calls": [{"id": str(len(calls)), "type": "function", "function": {
                       "name": name, "arguments": json.dumps({"inputs": args})}}]}
        return httpx.Response(200, json={"id": "fake", "model": "test", "created": 0,
            "object": "chat.completion", "choices": [{"index": 0, "finish_reason": "tool_calls",
                                                      "message": message}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    task = {"request": "Provide a profile", "writable": {}, "tables": {"inventory": {
        "fields": {"region": {"type": "text", "namespace": None}}, "rows": [{"region": "PRIVATE_ROW"}]}}}
    run = run_one(task, ChatModel("http://localhost:8080/v1", "test", "secret-for-test"))
    assert len(calls) == 2 and run["status"] == "candidate"
    assert "secret-for-test" not in str(run) and "private thought" not in str(run)
    case = {"task": task, "expected": [run["actual"]], "probe": None, "roles": [], "infeasible": None}
    assert grade(case, run, True, ())
    case["roles"] = [{"reference": "another_source"}]
    assert not grade(case, run, True, ())


def test_separate_scorer_catches_omissions_and_extra_records(tmp_path):
    from research.replay_release import check_directory

    archive = {"cases": {"item": {"infeasible": True}}, "suites": {"blind": ["item"]}, "ignore": []}
    keys = ["item"]
    with pytest.raises(ValueError, match="Missing"):
        check_directory(archive, tmp_path, keys)
    (tmp_path / "item.json").write_text(json.dumps(dict(status="review", reason="planner_abstained", actual=None)))
    assert check_directory(archive, tmp_path, keys) == 1
    (tmp_path / "extra.json").write_text("{}")
    with pytest.raises(ValueError, match="extra"):
        check_directory(archive, tmp_path, keys)
