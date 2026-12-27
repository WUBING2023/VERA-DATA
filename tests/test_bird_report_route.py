"""Validate the API-shaped session on artificial supply data, without any outbound calls."""

import json
import sqlite3
from contextlib import closing

import pytest

from nexus.algorithms.sql_grounding import adaptive
from nexus.bench import bird_fresh
from nexus.bench.model import wire_hash

_REQUEST = (
    "List each department receiving shipments. Include its name, the total number "
    "of units it received and the number of inspections marked as rejected. "
    "A shipment can be inspected several times. Count units once per shipment. "
    "Include departments with no rejected inspections. List departments by name."
)
_RAW = """SELECT b.name, sum(s.units), count(i.rejected) FROM branches b
    JOIN shipments s ON s.bid=b.bid
    LEFT JOIN inspections i ON i.bid=b.bid AND i.rejected=1
    GROUP BY b.bid ORDER BY b.name"""
_OTHER = "SELECT name FROM branches"


def _document():
    return dict(
        grain="one row per department",
        fields=["department", "total received", "rejected"],
        steps=[
            dict(
                name="p1",
                key="bid",
                sql="SELECT bid, sum(units) AS total FROM shipments GROUP BY bid",
            ),
            dict(
                name="p2",
                key="bid",
                sql="SELECT bid, count(*) AS n FROM inspections WHERE rejected=1 GROUP BY bid",
            ),
        ],
        final="SELECT b.name, s.total, coalesce(i.n,0) FROM branches b JOIN p1 s ON s.bid=b.bid LEFT JOIN p2 i ON i.bid=b.bid ORDER BY b.name",
    )


@pytest.fixture()
def fixture(tmp_path):
    folder = tmp_path / "ops"
    folder.mkdir()
    db = folder / "ops.sqlite"
    with closing(sqlite3.connect(db)) as c:
        c.executescript("""
            CREATE TABLE branches(bid INT PRIMARY KEY,name TEXT);
            CREATE TABLE shipments(bid INT,units INT);
            CREATE TABLE inspections(bid INT,rejected INT);
            INSERT INTO branches VALUES (42,'avenue'), (99,'park');
            INSERT INTO shipments VALUES (42,3), (42,7), (99,11);
            INSERT INTO inspections VALUES (42,0), (42,1), (42,1);
            """)
    path = tmp_path / "questions.json"
    path.write_text(json.dumps([dict(question=_REQUEST, db_id="ops")]))
    return path, db


def test_approval_binds_the_request_ceiling_and_report_route(fixture, tmp_path):
    q, db = fixture
    plain = bird_fresh.prepare(q, tmp_path)
    plus = bird_fresh.prepare(q, tmp_path, report_plans=True)
    assert plain[0]["max_requests"] == 3 and plus[0]["max_requests"] == 4
    assert plus[0]["report_eligible"] == 1
    assert wire_hash(plus[0]) != wire_hash(plain[0])
    seen = []

    def generate(stage, body):
        seen.append(stage)
        raw = _RAW
        if stage == "schema":
            raw = _OTHER
        if stage == "report":
            assert body["max_tokens"] == 3456
            assert body["response_format"]["type"] == "json_object"
            for word in [
                "avenue",
                "private",
                "ops.sqlite",
                "SELECT b.name",
                "question_id",
            ]:
                assert word not in json.dumps(body)
            raw = json.dumps(_document())
        return raw, dict(
            finish="stop",
            model="offline-test",
            usage={"completion_tokens": 1, "prompt_tokens": 1},
        )

    result = tmp_path / "answer"
    proof = bird_fresh.run(plus, result, generate)
    assert seen == ["typed", "schema", "independent", "report"] and proof["calls"] == 4
    raw = json.loads((result / "predict.json").read_bytes())["0"]
    sql, name = raw.rsplit(bird_fresh.SEPARATOR, 1)
    assert name == "ops"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as c:
        assert c.execute(_RAW).fetchall()[0] == ("avenue", 20, 4)
        assert c.execute(sql).fetchall() == [("avenue", 10, 2), ("park", 11, 0)]
    assert json.loads((result / "trace.jsonl").read_text().splitlines()[-1])[
        "applied"
    ] == ["report_plan"]
    seen.clear()
    bird_fresh.run(plain, tmp_path / "plain", generate)
    assert seen == ["typed", "schema", "independent"]
    with pytest.raises(ValueError):
        bird_fresh.prepare(q, tmp_path, report_plans="false")


@pytest.mark.parametrize(
    "fault", ["wrong_width", "empty", "invalid", "nonexistent", "unreadable"]
)
def test_unusable_plan_preserves_the_initial_vote(fixture, fault):
    q, db = fixture
    session = adaptive.FreshSession(
        bird_fresh.table_catalog(db), {1: {"question": _REQUEST}}
    )

    def provider(stage, body):
        if stage != "report":
            return _OTHER
        proposal = _document()
        if fault == "wrong_width":
            proposal["fields"].append("not requested")
        if fault == "empty":
            proposal["final"] = proposal["final"].replace(
                "ORDER BY", "WHERE 0 ORDER BY"
            )
        if fault == "invalid":
            proposal["steps"][1]["sql"] = "DELETE FROM shipments"
        if fault == "nonexistent":
            proposal["final"] = proposal["final"].replace("b.name", "b.unavailable")
        if fault == "unreadable":
            return "{"
        return json.dumps(proposal)

    answer = session.solve(1, provider, report_plans=True)
    assert answer.sql == _OTHER and answer.primary_vote == _OTHER
    assert answer.rules == ("retained_after_report_check",)
    assert answer.paths == ("typed", "schema", "report")
    session.verify()


def test_transport_error_does_not_claim_a_successful_repair(fixture):
    q, db = fixture
    session = adaptive.FreshSession(
        bird_fresh.table_catalog(db), {1: {"question": _REQUEST}}
    )

    def provider(stage, body):
        if stage == "report":
            raise RuntimeError("offline")
        return _OTHER

    with pytest.raises(RuntimeError, match="offline"):
        session.solve(1, provider, report_plans=True)


def test_short_query_never_uses_extra_budget(fixture):
    _, db = fixture
    session = adaptive.FreshSession(
        bird_fresh.table_catalog(db), {1: {"question": "List departments."}}
    )
    answer = session.solve(1, lambda *_: _OTHER, report_plans=True)
    assert answer.sql == _OTHER and answer.paths == ("typed", "schema")
