"""Independent, artificial counterexamples. No network, benchmark files or real identities."""

import json
import sqlite3
from contextlib import closing

import httpx
import pytest

from nexus.bench import bird_fresh as app
from nexus.algorithms.sql_grounding import adaptive
from nexus.algorithms.sql_grounding.label_binding import literal_case
from nexus.algorithms.sql_grounding.generation import compact_request
from nexus.bench.model import wire_hash


@pytest.fixture()
def authorized(tmp_path):
    home = tmp_path / "clinic"
    home.mkdir()
    f = home / "clinic.sqlite"
    with closing(sqlite3.connect(f)) as db:
        db.executescript("""
        CREATE TABLE recipient(keyid INTEGER PRIMARY KEY, ward TEXT, code TEXT, remark TEXT);
        CREATE TABLE appointment(id INTEGER PRIMARY KEY, patient INTEGER REFERENCES recipient(keyid), fee REAL);
        INSERT INTO recipient VALUES (1,'North East','BLUE','private-unused-row'),
           (2,'North East','PINK','excluded'),(3,'South','RED','excluded'),(4,'SOUTH','BLACK',NULL);
        INSERT INTO appointment VALUES (10,1,2),(11,1,3),(12,2,5);
        """)
    raw = [
        dict(
            question_id=2,
            db_id="clinic",
            question="How many distinct recipients had appointments in North East?",
            evidence="Count once per individual.",
        ),
        dict(
            question_id=10,
            db_id="clinic",
            question="List the wards for people with at least one appointment.",
        ),
    ]
    q = tmp_path / "request.json"
    q.write_text(json.dumps(raw), encoding="utf-8")
    return f, q, app.table_catalog(f)


A = "SELECT COUNT(*) FROM appointment"
B = "SELECT COUNT(DISTINCT patient) FROM appointment"
C = "SELECT COUNT(*) FROM recipient WHERE keyid IN (SELECT patient FROM appointment)"


def ask(session, answers):
    queue = iter(answers)
    observed = []

    def respond(stage, request):
        observed.append((stage, json.dumps(request)))
        return next(queue)

    choice = session.solve(2, respond)
    return choice, observed


def make_session(auth):
    _, p, meta = auth
    t = app.prepare(p, p.parent)[1]["clinic"]
    return adaptive.FreshSession(meta, t, semantics="set")


def test_count_right_unit(authorized):
    session = make_session(authorized)
    result, messages = ask(session, [A, B, json.dumps({"sql": C})])
    assert result.decision == "corroborated_schema" and result.sql == B
    assert len(messages) == 3
    assert not any(
        A in x or B in x or "private-unused-row" in x or "question_id" in x
        for _, x in messages
    )
    assert all("clinic.sqlite" not in q for _, q in messages)
    assert "patient" in messages[2][1]
    session.verify()


def test_early_exit_ignores_projection_alias(authorized):
    result, obs = ask(make_session(authorized), [B, C])
    assert result.sql == B and result.decision == "consensus" and len(obs) == 2
    assert result.observations[-1] == "skipped"


def test_agreement_requires_actual_rows(authorized):
    empty = "SELECT id FROM appointment WHERE fee < 0"
    result, obs = ask(make_session(authorized), [empty, empty, B])
    assert len(obs) == 3 and result.sql == B and result.decision == "resolver_only"


def test_three_different_returns_preserve_uncertainty(authorized):
    result, _ = ask(
        make_session(authorized), [A, B, "SELECT SUM(fee) FROM appointment"]
    )
    assert result.decision == "unresolved_prefer_typed" and result.sql == A


def test_invalid_and_multi_statement_are_not_sent_to_sqlite(authorized):
    meta = authorized[2]
    result, _ = ask(
        make_session(authorized),
        [
            "SELECT * FROM recipient; DROP TABLE recipient",
            "PRAGMA table_list",
            "SELECT * FROM sqlite_master",
        ],
    )
    assert result.sql == "" and result.decision == "no_query"
    assert app.sha(authorized[0]) == meta["sha256"]


def test_data_change_stops_calls(authorized):
    session = make_session(authorized)
    with closing(sqlite3.connect(authorized[0])) as con:
        con.execute("INSERT INTO appointment VALUES(99,1,0)")
        con.commit()
    with pytest.raises(ValueError):
        ask(session, [A, B, C])


def test_literals_are_case_repaired_only_on_single_declared_variant(authorized):
    _, _, meta = authorized
    s = "SELECT COUNT(*) FROM recipient WHERE ward = 'North east'"
    v = literal_case(s, "How many in North East?", "", meta)
    assert v and v.sql == s + " COLLATE NOCASE"
    with closing(sqlite3.connect(authorized[0])) as db:
        assert db.execute(s).fetchone() == (0,)
        assert db.execute(v.sql).fetchone() == (2,)
    assert not literal_case(s, "What is the fee?", "", meta)
    assert not literal_case(s, "Exact North East, case-sensitive", "", meta)
    assert not literal_case(
        s.replace("North east", "North East"), "North East", "", meta
    )
    assert not literal_case(s.replace("North east", "south"), "south", "", meta)
    assert not literal_case(s.replace("North east", "West"), "West", "", meta)
    assert not literal_case(
        s.replace("ward", "code").replace("North east", "blue"), "blue", "", meta
    )
    assert not literal_case(
        s.replace("WHERE", "WHERE NOT (") + ")", "North East", "", meta
    )
    assert not literal_case(s + " OR code = 'PINK'", "North East", "", meta)


def test_metadata_attack_stops_before_model(authorized):
    _, file, _ = authorized
    inp = json.loads(file.read_bytes())
    for k, v in [
        ("SQL", B),
        ("correct", True),
        ("ground_truth", B),
        ("db_id", "../clinic"),
        ("question", "Test synthetic.xx@example.org"),
    ]:
        file.write_text(json.dumps([{**inp[0], k: v}]), "utf-8")
        with pytest.raises(ValueError):
            app.prepare(file, file.parent)


def test_ledger_binding_and_no_overwrites(authorized, tmp_path):
    _, file, _ = authorized
    inputs = app.prepare(file, file.parent)
    output = tmp_path / "result"
    calls = []

    def operator(stage, payload):
        calls.append(payload["max_tokens"])
        return B, dict(
            finish="stop",
            model="synthetic",
            usage={"prompt_tokens": 20, "completion_tokens": 12},
        )

    summary = app.run(inputs, output, operator)
    assert summary["questions"] == 2 and summary["calls"] == 4
    assert list(json.loads((output / "predict.json").read_bytes())) == ["2", "10"]
    assert summary["manifest"] == wire_hash(inputs[0])
    assert summary["submitted"] is False and len(calls) == 4
    assert "private-unused-row" not in (output / "trace.jsonl").read_text()
    with pytest.raises(FileExistsError):
        app.run(inputs, output, operator)
    assert len(calls) == 4


def test_official_route_only(authorized):
    body = adaptive.payload(
        "schema", compact_request("Count appointments.", "", authorized[2]["tables"])
    )
    request_urls = []

    def handle(request):
        request_urls.append(str(request.url))
        assert request.headers.get("authorization") == "Bearer artificial-token"
        return httpx.Response(
            200,
            json={
                "model": "deepseek-flash",
                "choices": [{"message": {"content": B}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 20},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        route = app.OfficialFlash(
            client, token="artificial-token", calls=1, token_limit=30000
        )
        text, fee = route("schema", body)
        assert (
            text == B
            and route.tokens == 140
            and "artificial-token" not in json.dumps(fee)
        )
        with pytest.raises(ValueError):
            route("schema", body)
        blocked = app.OfficialFlash(
            client, token="artificial-token", calls=1, token_limit=30
        )
        with pytest.raises(ValueError):
            blocked("schema", body)
    assert request_urls == ["https://api.deepseek.com/chat/completions"]


def test_redirect_refused(authorized):
    body = adaptive.payload(
        "schema", compact_request("Count appointments.", "", authorized[2]["tables"])
    )
    urls = []

    def handle(request):
        urls.append(str(request.url))
        return httpx.Response(
            302, headers={"location": "https://not-a-provider.invalid/"}
        )

    with httpx.Client(
        transport=httpx.MockTransport(handle), follow_redirects=True
    ) as http:
        with pytest.raises(RuntimeError):
            app.OfficialFlash(http, token="fake", calls=1, token_limit=40000)(
                "schema", body
            )
    assert urls == [app.ENDPOINT]
