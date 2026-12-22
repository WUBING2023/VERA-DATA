"""Explicit replacement is a second proposal, never a new capability."""
import json

import duckdb
import pytest

from nexus.algorithms.analyst import decode, plan_and_read

BASE = """SELECT avg(m) FROM
          (SELECT station, avg(elapsed) AS m FROM readings GROUP BY station) AS s"""
POOLED = "SELECT avg(elapsed) FROM readings"
CATALOG = {"readings":{"columns":{"station":"VARCHAR", "elapsed":"DOUBLE"}}}


def run(*turns, question="What is the mean elapsed time per recorded observation?"):
    statements = []
    replies = iter(enumerate(turns))
    def ask(messages):
        i, obj = next(replies)
        return json.dumps(obj), "stop", str(i)

    with duckdb.connect(config={"enable_external_access":False}) as db:
        db.execute("""CREATE TABLE readings AS SELECT * FROM (VALUES
                     ('a',20.),('b',2.),('b',2.),('b',2.),('b',NULL)) t(station,elapsed)""")
        def read(sql):
            statements.append(sql)
            rows = db.execute(sql).fetchall()
            return rows, dict(sql=sql, shape=dict(status="ok",rows=len(rows)))
        value, history = plan_and_read(question, CATALOG, "", read, ask, attempts=len(turns))
    return value, history, statements


def test_explicit_replacement_is_measured_and_accepted():
    answer, steps, queries = run(dict(sql=BASE), dict(keep=False, sql=POOLED))
    assert queries == [BASE, POOLED]
    assert answer == [(6.5,)]
    assert steps[0]["measure_warnings"] == ["average_of_averages"]
    assert not steps[0].get("selected") and steps[1]["selected"]
    assert steps[1]["model_action"] == {"keep":False,"sql":POOLED}
    assert steps[1]["action"] == {"sql":POOLED}
    assert steps[1]["applied_repairs"] == ["explicit_review_replacement"]


def test_keep_and_plain_revisions_still_work_with_different_weighting():
    question = "Compute the unweighted mean of the station averages"
    assert run(dict(sql=BASE), dict(keep=True), question=question)[0] == [(11.0,)]
    assert run(dict(sql=POOLED), dict(sql=BASE), question=question)[0] == [(11.0,)]
    answer, steps, queries = run(dict(sql=POOLED), dict(abstain=True))
    assert answer is None and all(not step.get("selected") for step in steps)
    assert queries == [POOLED]


@pytest.mark.parametrize("statement", [
    "SELECT count(*) FROM ungranted", "SELECT * FROM read_csv('other.csv')",
    "SELECT * FROM readings; DROP TABLE readings", BASE, "DELETE FROM readings"
])
def test_failed_replacement_cannot_execute_or_resurrect_the_rejected_result(statement):
    answer, steps, queries = run(dict(sql=BASE), dict(keep=False, sql=statement))
    assert answer is None and all(not step.get("selected") for step in steps)
    assert queries == [BASE]


def test_remaining_attempts_can_recover_after_rejection():
    answer, steps, queries = run(dict(sql=BASE), dict(keep=False, sql="SELECT avg(elapsed) FROM ungranted"),
                                  dict(sql=POOLED))
    assert answer == [(6.5,)]
    assert queries == [BASE, POOLED]
    assert steps[-1]["selected"] and len(steps) == 3


@pytest.mark.parametrize("raw", [
    '{"keep":true,"sql":"select 1"}', '{"keep":false}', '{"keep":0,"sql":"select 1"}',
    '{"keep":1}', '{"abstain":1}', '{"keep":false,"sql":"select 1","abstain":false}',
    '{"keep":false,"sql":";"}', '{"sql":"select 1","sql":"select 2"}',
    '{"keep":true,"keep":false,"sql":"select 1"}', '{"keep":"false","sql":"select 1"}',
    '{"keep":false,"sql":"select 1","tool":"run"}', '{"sql":["a"]}'
])
def test_invalid_review_is_not_coerced(raw):
    with pytest.raises(ValueError, match="invalid_plan"):
        decode(raw, True)


def test_keep_requires_prior_success():
    for obj in (dict(keep=False,sql=POOLED), dict(keep=True)):
        with pytest.raises(ValueError,match="invalid_plan"):
            decode(json.dumps(obj))
