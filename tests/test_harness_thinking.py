"""Exercise the full LangChain tool loop against a synthetic Chat Completions endpoint."""
import json
from dataclasses import asdict

import httpx
import pytest

from nexus.harness.__main__ import example, grants
from nexus.harness.agent import LocalPlanner
from nexus.harness.workspace import Workspace
from nexus.model import ChatModel


@pytest.mark.parametrize("thinking,effort", [(True, None), (True, "max"), (False, None)])
def test_tool_protocol_is_request_local(monkeypatch, thinking, effort):
    requests = []

    def respond(request):
        assert str(request.url) == "http://localhost:8080/v1/chat/completions"
        payload = json.loads(request.content)
        requests.append(payload)
        index = (len(requests) - 1) % 3
        conversation = (len(requests) - 1) // 3
        previous = [m for m in payload["messages"] if m["role"] == "assistant"]
        assert len(previous) == index and len(payload["tools"]) == 21
        if thinking:
            assert payload["thinking"] == {"type": "enabled"}
            assert payload["reasoning_effort"] == (effort or "high")
            assert [m["reasoning_content"] for m in previous] == [
                f"mock-only-{conversation}-{i}" for i in range(index)]
        else:
            assert "thinking" not in payload and "reasoning_effort" not in payload
            assert all("reasoning_content" not in m for m in previous)
        tool, args = [
            ("parse_integer", {"inputs": ["orders"], "column": "amount", "target": "units"}),
            ("column_stats", {"inputs": ["out1"], "column": "units"}),
            ("finish", {"inputs": ["out2"]}),
        ][index]
        message = {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"call_{index}", "type": "function",
             "function": {"name": tool, "arguments": json.dumps(args)}}]}
        if thinking:
            message["reasoning_content"] = f"mock-only-{conversation}-{index}"
        return httpx.Response(200, json={"id": "test", "model": "local", "created": 0,
            "object": "chat.completion", "choices": [
                {"index": 0, "message": message, "finish_reason": "tool_calls"}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, request: respond(request))
    monkeypatch.setenv("NEXUS_HARNESS_DEEPSEEK_THINKING", "1" if thinking else "0")
    planner = LocalPlanner(ChatModel("http://localhost:8080/v1", "local", "unused", reasoning_effort=effort))
    for _ in range(2):
        w = Workspace({"orders": example()[0]}, grants()["scope"], {"orders": {"units"}}, 2)
        result = planner.run("Median of integer amounts", w)
        assert result.status == "candidate" and result.value["median"] == 105
        assert "mock-only-" not in repr((asdict(result), w.history))
    assert len(requests) == 6


def test_thinking_does_not_enable_remote_production():
    with pytest.raises(ValueError):
        LocalPlanner(ChatModel("https://example.invalid/v1", "local", "unused"), deepseek_thinking=True)


@pytest.mark.parametrize("thinking", [False, True])
@pytest.mark.parametrize("setting,seconds", [(None, 70.0), ("240", 240.0), ("1.5", 1.5)])
def test_transport_timeout_stops_without_retry(monkeypatch, thinking, setting, seconds):
    observed = []

    def stall(self, request):
        observed.append(request.extensions["timeout"])
        raise httpx.ReadTimeout("synthetic stall", request=request)

    if setting is None:
        monkeypatch.delenv("NEXUS_HARNESS_MODEL_TIMEOUT_SECONDS", raising=False)
    else:
        monkeypatch.setenv("NEXUS_HARNESS_MODEL_TIMEOUT_SECONDS", setting)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", stall)
    planner = LocalPlanner(ChatModel("http://localhost:8080/v1", "local", "unused"),
                           deepseek_thinking=thinking)
    w = Workspace({"orders": example()[0]}, grants()["scope"], {}, 2)
    result = planner.run("Check amounts", w)
    assert observed == [httpx.Timeout(seconds).as_dict()]
    assert (result.status, result.reason, result.value) == ("review", "model_unavailable", None)
    assert not w.history


@pytest.mark.parametrize("value", ["", "-1", "0", "NaN", "inf", "1e999", "none"])
def test_invalid_model_timeout(monkeypatch, value):
    monkeypatch.setenv("NEXUS_HARNESS_MODEL_TIMEOUT_SECONDS", value)
    with pytest.raises(ValueError, match="NEXUS_HARNESS_MODEL_TIMEOUT_SECONDS"):
        LocalPlanner(ChatModel("http://localhost:8080/v1", "local", "unused"))
