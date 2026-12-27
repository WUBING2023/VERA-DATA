"""A resumable BIRD generation run never reuses a response for a different task.
Only local synthetic SQLite files and httpx fixtures. No credential or paid inference.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

import httpx
import pytest

from nexus.bench import bird_fresh as app
from nexus.bench.bird_journal import Journal

VALUE = "SELECT COUNT(*) FROM trays"
TOKEN = "fictitious-local-placeholder"
STAGE = "schema"
REQUEST = dict(model=app.MODEL, stream=False, messages=[], max_tokens=128)


@pytest.fixture()
def data(tmp_path):
    d = tmp_path / "lab"
    d.mkdir()
    with closing(sqlite3.connect(d / "lab.sqlite")) as db:
        db.executescript("""
        CREATE TABLE trays(code INTEGER PRIMARY KEY, shelf TEXT);
        INSERT INTO trays VALUES (1,'never-in-prompt'),(2,'kept-here');
        """)
    q = tmp_path / "q.json"
    q.write_text(json.dumps([
        dict(question_id=k, db_id="lab", question=f"How many trays in run X{k}?")
        for k in (3, 15)
    ]))
    return app.prepare(q, tmp_path)


class Network:
    def __init__(self, fail=0):
        self.requests = []
        self.fail = fail

    def __call__(self, request):
        self.requests.append(hashlib.sha256(request.content).hexdigest())
        assert "never-in-prompt" not in request.content.decode()
        if len(self.requests) == self.fail:
            raise httpx.ReadError("simulated interruption")
        return httpx.Response(200, json={
            "model": app.MODEL,
            "choices": [{"finish_reason": "stop", "message": {
                "content": VALUE,
                "reasoning_content": "should-never-be-stored",
            }}],
            "usage": dict(prompt_tokens=30, completion_tokens=4),
        })


@pytest.fixture()
def shop():
    clients = []

    def create(network, *, calls=20, tokens=500000, key=TOKEN):
        client = httpx.Client(transport=httpx.MockTransport(network))
        clients.append(client)
        return app.OfficialFlash(client, token=key, calls=calls, token_limit=tokens)

    yield create
    for obj in clients:
        obj.close()


def test_stopped_request_is_reserved_and_never_reissued(tmp_path, data, shop):
    first = tmp_path / "first"
    log = tmp_path / "trial.bin"
    n = Network(fail=3)
    source = shop(n)
    with pytest.raises(RuntimeError):
        with Journal(log, data[0], source) as journal:
            app.run(data, first, source, journal=journal)
    assert len(n.requests) == 3
    assert not (first / "predict.json").exists()
    raw = log.read_bytes()
    for s in (TOKEN, "should-never-be-stored", "never-in-prompt", "How many trays"):
        assert s.encode() not in raw
    for opts, expected in [
        ({"resume": True}, "Unsettled"),
        ({"resume": True, "accept_missing": True}, "allowance"),
    ]:
        with pytest.raises(ValueError, match=expected):
            with Journal(log, data[0], shop(n, calls=2), **opts):
                pytest.fail("Unsettled usage must be accounted first")
        assert log.read_bytes() == raw and len(n.requests) == 3
    limit = json.loads(raw.splitlines()[-1])[1]["maximum"]
    api = shop(n, calls=5)
    with Journal(log, data[0], api, resume=True, accept_missing=True) as journal:
        assert api.tokens == limit + 68
        result = app.run(data, tmp_path / "resume", api, journal=journal)
    assert result["journal"]["missing_receipts"] == 1
    assert result["journal"]["reused"] == 3
    assert result["journal"]["started_now"] == 2
    assert result["journal"]["cumulative_calls"] == 5
    assert result["journal"]["cumulative_tokens_with_reserves"] == limit + 34 * 4
    assert len(n.requests) == 5 and n.requests.count(n.requests[2]) == 1
    assert result["unanswered"] == 0 and result["questions"] == 2
    assert json.loads((tmp_path / "resume/predict.json").read_bytes()) == {
        str(k): VALUE + app.SEPARATOR + "lab" for k in (3, 15)
    }
    with pytest.raises(ValueError, match="finalized"):
        with Journal(log, data[0], shop(n), resume=True):
            pytest.fail("Cannot rejoin a completed trial")


def test_restart_after_receipt_has_exact_same_requests_and_answers(tmp_path, data, shop):
    log = tmp_path / "receipts"
    n = Network()
    api = shop(n, calls=2)
    with pytest.raises(ValueError, match="allowance"):
        with Journal(log, data[0], api) as j:
            app.run(data, tmp_path / "first", api, journal=j)
    assert len(n.requests) == 2
    assert json.loads(log.read_bytes().splitlines()[-1])[1]["kind"] == "reply"
    api = shop(n, calls=4)
    with Journal(log, data[0], api, resume=True) as j:
        a = app.run(data, tmp_path / "second", api, journal=j)
    whole = Network()
    b = app.run(data, tmp_path / "plain", shop(whole, calls=4))
    assert n.requests == whole.requests and len(n.requests) == 4
    assert a["journal"]["reused"] == a["journal"]["started_now"] == 2
    assert a["predictions"] == b["predictions"] and a["calls"] == b["calls"]
    assert api.tokens == 136


@pytest.mark.parametrize("case", ["credential", "manifest", "truncate", "mutate", "reorder"])
def test_foreign_or_damaged_journal_fails_closed(case, tmp_path, data, shop):
    path = tmp_path / "progress"
    n = Network()
    with Journal(path, data[0], shop(n)) as j:
        j.call(10, STAGE, REQUEST)
    content = path.read_bytes()
    if case == "truncate":
        path.write_bytes(content[:-2])
    if case == "mutate":
        path.write_bytes(content.replace(b"COUNT", b"ERROR"))
    if case == "reorder":
        rows = content.splitlines(keepends=True)
        path.write_bytes(rows[0] + rows[2] + rows[1])
    key = TOKEN if case != "credential" else "different"
    manifest = data[0] if case != "manifest" else dict(data[0], count=7)
    before = path.read_bytes()
    with pytest.raises(ValueError):
        with Journal(path, manifest, shop(n, key=key), resume=True, accept_missing=True):
            pytest.fail("Spliced journal")
    assert path.read_bytes() == before and len(n.requests) == 1


def test_resume_binds_client_credential_body_id_and_stage(tmp_path, data, shop):
    p = tmp_path / "private"
    n = Network()
    with Journal(p, data[0], shop(n)) as j:
        j.call(3, STAGE, REQUEST)
        with pytest.raises(ValueError, match="Repeated question stage"):
            j.call(3, STAGE, REQUEST)
        with pytest.raises(OSError):
            with Journal(p, data[0], shop(n), resume=True):
                pytest.fail("Second process")
        with pytest.raises(ValueError, match="not authorized"):
            app.run(data, tmp_path / "x", shop(n), journal=j)
        assert not (tmp_path / "x").exists()
    with pytest.raises(FileExistsError):
        with Journal(p, data[0], shop(n)):
            pytest.fail()
    with Journal(p, data[0], shop(n), resume=True) as j:
        with pytest.raises(ValueError, match="differs"):
            j.call(3, STAGE, dict(REQUEST, max_tokens=129))
        assert len(n.requests) == 1
    with Journal(p, data[0], shop(n), resume=True) as j:
        assert j.call(4, STAGE, REQUEST)[2] is False
        assert j.call(3, "typed", REQUEST)[2] is False
        assert j.call(3, STAGE, REQUEST)[2] is True
        assert len(n.requests) == 3
    with pytest.raises(ValueError, match="not open"):
        j.call(6, "typed", REQUEST)


def test_budget_rejection_does_not_create_unknown_charge(tmp_path, data, shop):
    p = tmp_path / "progress"
    n = Network()
    with Journal(p, data[0], shop(n, tokens=1)) as j:
        with pytest.raises(ValueError, match="allowance"):
            j.call(1, STAGE, REQUEST)
    assert len(p.read_bytes().splitlines()) == 1
    assert not n.requests
    with Journal(p, data[0], shop(n), resume=True) as j:
        assert j.stats()["missing_receipts"] == 0
        assert j.call(1, STAGE, REQUEST)[0] == VALUE


def test_invalid_options_dont_touch_files(tmp_path, data, shop):
    p = tmp_path / "progress"
    with pytest.raises(ValueError):
        with Journal(p, data[0], shop(Network()), accept_missing=True):
            pytest.fail()
    assert not p.exists()
    with pytest.raises(ValueError):
        with Journal(p, data[0], shop(Network()), resume=True):
            pytest.fail()
    assert not p.exists()
