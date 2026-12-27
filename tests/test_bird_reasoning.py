"""Counterexamples for the independent schema reasoning branch. Synthetic, no API or benchmark."""
from contextlib import closing
import json
import sqlite3

import pytest

from nexus.algorithms.sql_grounding import adaptive, schema_solo
from nexus.algorithms.sql_grounding.generation import safe_public
from nexus.bench import bird_fresh


@pytest.fixture()
def store(tmp_path):
    home = tmp_path / "plant"
    home.mkdir()
    with closing(sqlite3.connect(home / "plant.sqlite")) as db:
        db.executescript("""
            CREATE TABLE parts(id INTEGER PRIMARY KEY, label TEXT);
            CREATE TABLE scans(at_job INT, part INTEGER REFERENCES parts(id), score INT);
            INSERT INTO parts VALUES(3, 'not-to-be-sent'),(6, 'Z');
            INSERT INTO scans VALUES(1,3,8),(2,3,7),(3,6,3);
        """)
    q = tmp_path / "questions.json"
    q.write_text(json.dumps([dict(
        db_id="plant", question="How many components were scanned?",
        evidence="Count parts just once.",
    )]), encoding="utf-8")
    return q, tmp_path


A = "SELECT count(*) FROM scans"
B = "SELECT count(DISTINCT part) FROM scans"
C = "SELECT sum(score) FROM scans"
D = "SELECT count(*) FROM parts WHERE id IN (SELECT part FROM scans)"


def generate(store, attempts, **options):
    q, root = store
    args = bird_fresh.prepare(q, root, **options)
    issued = []

    def choose(stage, body):
        issued.append((stage, body))
        return attempts[len(issued)-1], dict(model="local", finish="stop", usage={})

    target = root / "out"
    proof = bird_fresh.run(args, target, choose)
    trace = [json.loads(line) for line in (target / "trace.jsonl").read_bytes().splitlines()]
    out = json.loads((target / "predict.json").read_text())["0"].split(bird_fresh.SEPARATOR)[0]
    assert proof["calls"] == len(issued)
    return out, issued, trace[-1], args[0]


def test_one_vote_global_budget_and_no_candidate_or_raw_samples(store):
    q, root = store
    before = bird_fresh.prepare(q, root)[0]
    out, issued, trace, plan = generate(store, [A,B,C,D], resolve_splits=True)
    assert plan["max_requests"] == before["max_requests"] + 1
    assert bird_fresh.wire_hash(plan) != bird_fresh.wire_hash(before)
    assert [s for s, _ in issued] == ["typed","schema","independent","schema_reason"]
    raw = json.dumps(issued[-1][1])
    assert "FK0.0" in raw and "Count parts just once" in raw and "plant" in raw
    assert all(x not in raw for x in (A,B,C,D,"not-to-be-sent", "question_id", "plant.sqlite"))
    assert issued[-1][1]["thinking"]["type"] == "enabled"
    assert out == B and trace["applied"] == ["reasoning_supported_alternative"]


@pytest.mark.parametrize("attempt, picked, label", [
    ("SELECT 1 FROM scans WHERE 0", A, "retained_after_reasoning"),
    ("SELECT NULL FROM parts", A, "retained_after_reasoning"),
    ("DROP TABLE parts", A, "retained_after_reasoning"),
    ("SELECT random()", A, "retained_after_reasoning"),
    ("SELECT max(score) FROM scans", "SELECT max(score) FROM scans", "reasoning_new_result"),
    (A, A, "retained_after_reasoning"),
])
def test_non_answers_do_not_override_a_complete_result(store, attempt, picked, label):
    out, reqs, trace, _ = generate(store, [A,B,C,attempt], resolve_splits=True)
    assert len(reqs) == 4 and out == picked and trace["applied"] == [label]


@pytest.mark.parametrize("enabled,drafts,expected", [
    (False,[A,B,C], A),
    (True,[B,D],B),
    (True,[A,B,D],B),
    (True,["", "", ""],""),
])
def test_panel_never_referees_complete_majorities_or_absence(store, enabled, drafts, expected):
    out, reqs, trace, _ = generate(store, drafts, resolve_splits=enabled)
    assert out == expected and not any(stage == "schema_reason" for stage,_ in reqs)


def test_unapproved_alias_and_oversize_schema_fail_before_network(store):
    q, root = store
    inputs = bird_fresh.prepare(q, root)
    m = inputs[2]["plant"][0]
    tasks = inputs[1]["plant"]
    sess = adaptive.FreshSession(m, tasks, semantics="set")
    call = iter([A,B,C])
    picked = sess.solve(0, lambda *_: next(call), split_database="../wrong/original")
    assert picked.sql == A and picked.paths[-1] == "schema_reason_blocked"
    with pytest.raises(ValueError):
        schema_solo.checked_body(
            "plant", tasks[0], {"t":{"cols":[("q"*20000,"",1)]}}, safe_public
        )
    with pytest.raises(ValueError):
        schema_solo.checked_body(
            "plant", {"question":"hidden@example.org"}, m["tables"], safe_public
        )


def test_approval_rejects_unbounded_trigger_and_fake_transport(store):
    with pytest.raises(ValueError):
        bird_fresh.prepare(*store, resolve_splits="no")
    client = bird_fresh.OfficialFlash(None, token="test", calls=10, token_limit=100000)
    base = dict(model=bird_fresh.MODEL, stream=False)
    for size in (False,0,-9,100000):
        with pytest.raises(ValueError):
            client.preflight(dict(base, max_tokens=size))
    assert client.calls == 0 and client.tokens == 0
