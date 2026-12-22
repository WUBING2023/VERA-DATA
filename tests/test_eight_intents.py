"""Intention is a hint, never authority to read, modify or publish tables."""
import json
from pathlib import Path
import sys

import pytest
from pydantic import ValidationError

from nexus.algorithms import classify
from nexus.harness.agent import LocalPlanner, plan_request
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.methods import default_methods
from nexus.intent import Intent, resolve, uncertain
from nexus.model import ChatModel, ModelError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from research.eight_examples import EXAMPLES, prepare


@pytest.mark.parametrize("payload", [
    {"primary": "sql", "sequence": ["sql"]},
    {"primary": "clean", "sequence": ["seek"]},
    {"primary": "clean", "sequence": ["clean", "clean"]},
    {"primary": "none", "sequence": ["clean"]},
    {"primary": "seek", "sequence": ["seek"], "sql": "select * from users"},
])
def test_only_existing_capabilities_and_no_executable_fields(payload):
    with pytest.raises(ValidationError):
        Intent.model_validate(payload)


def test_existing_worked_examples_do_not_add_model_costs():
    for q, _ in EXAMPLES.values():
        assert not uncertain(q, classify(q))


def test_selector_cannot_contact_an_unregistered_remote():
    with pytest.raises(ValueError):
        resolve("?", classify("?"), ChatModel("https://example.invalid/v1", "test", "unused"))


def test_transport_failure_falls_back_without_logging_private_details(monkeypatch):
    def failed(*args, **kwargs):
        raise ModelError("local-private-value", code="model_http_error")
    monkeypatch.setattr(ChatModel, "complete", failed)
    local = ChatModel("http://127.0.0.1:1/v1", "test", "unused")
    route = resolve("?", classify("?"), local)
    assert route["selector"]["error"] == "model_http_error"
    assert route["selector"]["attempts"] == 1 and route["primary"] is None
    assert "private-value" not in json.dumps(route)


@pytest.mark.parametrize("allowlist, limit, enabled", [(False, 5, True), (False, 2, False), (True, 5, False)])
def test_selector_respects_grants_and_shares_the_same_budget(tmp_path, monkeypatch, allowlist, limit, enabled):
    q = "按整件记到新列，原始记录逐行保留。"
    assert classify(q)["primary"] is None
    folder = tmp_path / "quantities"
    _, raw = prepare("clean", folder)
    spec = LocalWorkspace.model_validate(raw)
    tables = {k: v.load(folder, k) for k, v in spec.sources.items()}
    seen = []

    def select(self, context, system, name, schema, *, max_tokens):
        assert context == {"question": q} and name == "intent" and schema is Intent
        seen.append(q)
        return Intent(primary="clean", sequence=["clean"]), dict(usage={}, returned_model="demo", elapsed_ms=1)

    def decide(self, requirement, work):
        assert work.remaining == limit - int(enabled)
        assert ("parse_quantity" in work.catalog) is enabled
        assert not work.allow_row_tables and not work.grants
        if enabled:
            # The selector may make a suitable method discoverable. It cannot create a writable target.
            result = work.call("parse_quantity", ["arrivals"], {"column": "quantity", "target": "forbidden"})
            assert not result.get("result")
        if not work.terminal:
            work.stop("review", "planner_abstained")
        return work.terminal

    monkeypatch.setattr(ChatModel, "complete", select)
    monkeypatch.setattr(LocalPlanner, "run", decide)
    model = LocalPlanner(ChatModel("http://127.0.0.1:1/v1", "test", "unused"))
    result = plan_request(q, tables, scope=_local_scope(spec), writable={}, planner=model,
                          methods=default_methods() if allowlist else None, max_steps=limit, allow_row_tables=False)
    assert len(seen) == int(enabled)
    assert result.planning["route"]["primary"] == ("clean" if enabled else None)
    assert not result.planning["contributing"] and not result.value


def test_invalid_scope_is_rejected_before_classification_call(monkeypatch):
    monkeypatch.setattr(ChatModel, "complete", lambda *a, **k: pytest.fail("Unexpected classification call"))
    model = LocalPlanner(ChatModel("http://127.0.0.1:1/v1", "test", "unused"))
    with pytest.raises(ValueError, match="scope"):
        plan_request("?", {}, scope=None, writable={}, planner=model)
