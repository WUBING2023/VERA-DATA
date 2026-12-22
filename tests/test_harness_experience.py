"""An invocation has no persistent experience or shared table handles."""
from nexus.harness.__main__ import example, grants
from nexus.harness.workspace import Workspace


def test_fresh_session_has_no_handles_history_or_shared_grants(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = example()[0]
    first = Workspace({"orders": base}, grants()["scope"], {"orders": {"value"}}, 4)
    first.call("parse_integer", ["orders"], {"column": "amount", "target": "value"})
    assert first.tables["out1"].fields["value"].type == "integer"
    second = Workspace({"orders": base}, grants()["scope"], {}, 4)
    assert not second.history and not second.results and not second.trace
    assert not second.schema("orders")["writable"] and "value" not in second.tables["orders"].fields
    assert "out1" not in second.tables and not list(tmp_path.iterdir())
    assert second.finish(["out1"])["status"] == "blocked"
