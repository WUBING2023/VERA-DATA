"""Behavioral tests for a single, optional, constrained diagnostic. Synthetic only."""

from contextlib import closing
import json
import sqlite3

import pytest

from nexus.algorithms.sql_grounding import adaptive, nohit
from nexus.algorithms.sql_grounding.committee import Observation
from nexus.bench import bird_fresh
from nexus.bench.model import wire_hash

_PRIOR = "SELECT COUNT(*) FROM readings WHERE level='warning'"
_ALT = "SELECT COUNT(*) FROM readings WHERE level='W'"
_DATE = "SELECT site FROM readings WHERE ts='2024-06-01'"
_DAY = "SELECT site FROM readings WHERE date(ts)='2024-06-01'"


@pytest.fixture()
def source(tmp_path):
    folder = tmp_path / "network"
    folder.mkdir()
    db = folder / "network.sqlite"
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("""
            CREATE TABLE readings(site text, ts text, level text, value real);
            INSERT INTO readings VALUES
              ('never_emit_asset_1', '2024-06-01 08:10:00', 'W', 7.5),
              ('never_emit_asset_2', '2024-07-02 09:10:00', 'N', 9.5);
            """)
    task = dict(
        question="How many readings had a warning?",
        evidence="W is warning and N is normal.",
    )
    path = tmp_path / "questions.json"
    path.write_text(json.dumps([dict(**task, db_id="network")]), encoding="utf-8")
    return path, db, task


def test_interrupted_evidence_never_triggers_a_call(source, monkeypatch):
    _, db, task = source
    session = adaptive.FreshSession(bird_fresh.table_catalog(db), {7: task})

    def interrupt(*_):
        raise sqlite3.OperationalError("interrupted")

    monkeypatch.setattr(nohit, "_context", interrupt)
    choice = session.review_generated(
        7, _PRIOR, lambda *_: pytest.fail("incomplete evidence")
    )
    assert choice.sql == _PRIOR
    assert "retained_on_review_block" in choice.rules
    session.verify()


def run(source, first, later, *, review=True, tag="code"):
    _, db, task = source
    m = bird_fresh.table_catalog(db)
    s = adaptive.FreshSession(m, {7: task})
    calls = []

    def driver(stage, body):
        calls.append(stage)
        if stage != "empty_review":
            return first
        assert body["max_tokens"] == 1024
        assert body["response_format"] == {"type": "json_object"}
        assert "never_emit" not in json.dumps(body)
        card = json.loads(body["messages"][1]["content"])
        assert card["attempt"] == first
        if first == _PRIOR:
            assert card["observation"] == "zero"
            assert (
                "initial uppercase"
                in card["checked_individual_predicates"][0][
                    "attested_forms_of_predicate"
                ]
            )
        if first == _DATE:
            assert card["observation"] == "empty"
            assert card["checked_individual_predicates"][0]["same_calendar_day"] is True
        return json.dumps(dict(reason="diagnosis", change=tag, sql=later))

    chosen = s.solve(7, driver, review_empty=review, ground=False, match_labels=False)
    s.verify()
    return chosen, calls


def test_binds_budget_and_endpoint(source):
    path, _, _ = source
    plain = bird_fresh.prepare(path, path.parent)[0]
    reviewed = bird_fresh.prepare(path, path.parent, review_empty=True)[0]
    assert wire_hash(plain) != wire_hash(reviewed)
    assert plain["max_requests"] == 3
    assert reviewed["max_requests"] == 4
    assert "nohit.py" in reviewed["code"]
    assert reviewed["endpoint"] == plain["endpoint"] == bird_fresh.ENDPOINT


def test_correct_code_in_new_schema(source):
    original, old = run(source, _PRIOR, _ALT, review=False)
    new, steps = run(source, _PRIOR, _ALT)
    assert old == ["typed", "schema"]
    assert steps == old + ["empty_review"]
    assert original.sql == new.primary_vote == _PRIOR
    assert new.sql == _ALT
    assert new.rules == ("reviewed_zero",)
    with closing(sqlite3.connect(source[1])) as conn:
        assert conn.execute(original.sql).fetchone() == (0,)
        assert conn.execute(new.sql).fetchone() == (1,)


def test_sparse_day_and_missing_result(source):
    path, db, _ = source
    task = dict(question="Give the sites with readings on 2024-06-01.")
    result, steps = run((path, db, task), _DATE, _DAY, tag="time")
    assert steps == ["typed", "schema", "independent", "empty_review"]
    assert result.rules == ("reviewed_empty",) and result.sql == _DAY
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(result.sql).fetchall() == [("never_emit_asset_1",)]
    empty = "SELECT AVG(value) FROM readings WHERE level='warning'"
    fixed = "SELECT AVG(value) FROM readings WHERE level='W'"
    result, steps = run(
        (
            path,
            db,
            dict(question="Average value during warnings?", evidence="warning=W"),
        ),
        empty,
        fixed,
    )
    assert result.rules == ("reviewed_all_null",)
    assert result.sql == fixed


@pytest.mark.parametrize(
    "later",
    [
        "DROP TABLE readings",
        "SELECT COUNT(*) FROM readings",
        "SELECT COUNT(*) FROM readings WHERE 1=1",
        "SELECT COUNT(*) FROM readings WHERE level LIKE '%'",
        "SELECT COUNT(*) FROM readings WHERE level='warning' OR 1=1",
        "SELECT 1",
        "SELECT COUNT(*) FROM readings WHERE level='absent'",
        "SELECT COUNT(*),MAX(value) FROM readings WHERE level='W'",
        "SELECT MAX(value) FROM readings WHERE level='W'",
        "SELECT COUNT(*) FROM readings WHERE level='W'; DELETE FROM readings",
        "SELECT COUNT(*) FROM other_users WHERE level='W'",
        "SELECT COUNT(*) FROM readings WHERE missing='W'",
    ],
)
def test_filters_are_not_removed_just_to_return_rows(source, later):
    result, stages = run(source, _PRIOR, later)
    assert result.sql == _PRIOR
    assert stages.count("empty_review") == 1
    assert "retained_on_zero" in result.rules


def test_genuine_zero_and_explicit_keep(source):
    path, db, _ = source
    task = dict(
        question="How many warnings were measured in July?", evidence="warning=W"
    )
    genuine = "SELECT COUNT(*) FROM readings WHERE level='W' AND ts LIKE '2024-07-%'"
    for change in ("keep", "logic"):
        proposal, stages = run((path, db, task), genuine, _ALT, tag=change)
        assert proposal.sql == genuine and stages.count("empty_review") == 1
    nonempty, stages = run(source, _ALT, "SELECT 1")
    assert nonempty.sql == _ALT and stages == ["typed", "schema"]
    for state in ("timeout", "invalid", "partial", "absent", "blocked"):
        assert not nohit.concern(Observation(state))


def test_malformed_and_untrusted_review(source):
    _, db, t = source
    s = adaptive.FreshSession(bird_fresh.table_catalog(db), {0: t})
    for invalid in (
        "{",
        "[]",
        '{"sql":"SELECT 1","change":"keep","change":"binding"}',
        "SELECT 1",
    ):

        def call(stage, body):
            return invalid if stage == "empty_review" else _PRIOR

        assert s.solve(0, call, review_empty=True).sql == _PRIOR

    def fail(stage, body):
        if stage == "empty_review":
            raise RuntimeError("budget")
        return _PRIOR

    with pytest.raises(RuntimeError, match="budget"):
        s.solve(0, fail, review_empty=True)
    with pytest.raises(ValueError):
        s.solve(0, fail, review_empty="true")


def test_version_change_during_review(source):
    _, db, t = source
    s = adaptive.FreshSession(bird_fresh.table_catalog(db), {0: t})

    def generate(stage, body):
        if stage == "empty_review":
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("INSERT INTO readings VALUES ('new','2024-01-01','W',0)")
                conn.commit()
            return json.dumps(dict(sql=_ALT, change="code"))
        return _PRIOR

    with pytest.raises(ValueError, match="snapshot"):
        s.solve(0, generate, review_empty=True)


def test_upstream_not_allowed_to_supply_measurements(source):
    _, db, task = source
    session = adaptive.FreshSession(bird_fresh.table_catalog(db), {0: task})
    seen = []

    def call(stage, body):
        seen.append(stage)
        return json.dumps(dict(change="code", sql=_ALT))

    for invalid in (
        "DROP TABLE readings",
        json.dumps(dict(sql=_ALT)),
        "SELECT * FROM missing",
    ):
        with pytest.raises(ValueError):
            session.review_generated(0, invalid, call)
    assert not seen
    assert session.review_generated(0, _ALT, call).sql == _ALT
    assert not seen
    result = session.review_generated(0, _PRIOR, call)
    assert result.sql == _ALT and result.primary_vote == _PRIOR
    assert seen == ["empty_review"]
    session.verify()
