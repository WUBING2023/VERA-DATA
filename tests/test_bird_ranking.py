"""Local protocol tests on newly created databases. No benchmark labels, calls or weights."""

from __future__ import annotations
from contextlib import closing
import hashlib
import json
import sqlite3

import pytest

from nexus.algorithms import sql_ranking as rank
from nexus.algorithms import sql_rank_features as features
from nexus.algorithms import sql_shape_signals as shapes
from nexus.bench import bird_rank as runner

A = "SELECT count(*) FROM parcels"
B = "SELECT count(DISTINCT site) FROM parcels"
C = "SELECT count(*) FROM (SELECT site FROM parcels GROUP BY site)"
QUESTION = {"question": "How many different sites sent parcels?", "evidence": ""}


@pytest.fixture
def snapshot(tmp_path):
    folder = tmp_path / "logbook"
    folder.mkdir()
    p = folder / "logbook.sqlite"
    with closing(sqlite3.connect(p)) as c:
        c.executescript("""
            CREATE TABLE parcels (site INTEGER, tag TEXT);
            INSERT INTO parcels VALUES(32,'never-display-this'), (32,'B'), (91,'C');
            CREATE TABLE restricted (detail TEXT);
            INSERT INTO restricted VALUES ('do-not-read');
        """)
    from nexus.bench.bird_fresh import table_catalog

    meta = table_catalog(p)
    del meta["tables"]["restricted"]
    return meta, p


@pytest.fixture
def demo(snapshot, tmp_path, monkeypatch):
    """A single toy tree using only support, deliberately not a real learned score."""
    import numpy as np

    m, _ = snapshot
    x = features.plan(QUESTION["question"], "", A, m)
    f = features.question(QUESTION["question"], "")
    samples = [(str(i), np.zeros(len(x)), 1, shapes.key([(i,)])) for i in (1, 2)]
    _, _, _, matrix = shapes.panels(samples, QUESTION["question"], f, "unique")
    # In the frozen schema, 'weighted' is the 13th frequency feature.
    # Require two distinct spellings even under the one-vote-per-SQL view.
    weighted = 12
    assert matrix[:, weighted].tolist() == [1, 1]
    tree = dict(
        columns=[str(i) for i in range(matrix.shape[1])],
        prior=[0.0],
        stages=[[[[weighted, 1.5, 1, 2, 0], [0, 0, 0, 0, -2], [0, 0, 0, 0, 2]]]],
    )
    tmp = tmp_path / "artificial-tree.json"
    tmp.write_text(
        json.dumps(dict(terms=sorted(x), cues=sorted(f), tree=tree)), encoding="utf8"
    )
    dg = hashlib.sha256(tmp.read_bytes()).hexdigest()
    monkeypatch.setattr(rank, "WEIGHTS_SHA256", dg)
    monkeypatch.setattr(runner, "WEIGHTS_SHA256", dg)
    return tmp


def test_no_unrecognized_weights(snapshot, tmp_path):
    p = tmp_path / "fake.json"
    p.write_bytes(b"{}")
    with pytest.raises(ValueError, match="Unrecognized"):
        rank.OutcomeReviewer(snapshot[0], p, semantics="set")


def test_selection_is_offline_only(snapshot, demo):
    m, p = snapshot
    session = rank.OutcomeReviewer(m, demo, semantics="set")
    with pytest.raises(ValueError, match="context"):
        session.review(QUESTION, A, {"a": A}, locked=False)
    slots = {"one": A, "two": B, "three": C}
    with session:
        x = session.review(QUESTION, A, slots, locked=False)
        assert x.sql in (B, C) and x.decision == "dual_margin"
        assert min(x.margins) > 0.25 and x.support == 2 and x.answers == 2
        assert (
            session.review(
                QUESTION, A, dict(reversed(list(slots.items()))), locked=False
            ).sql
            == x.sql
        )
        assert session.review(QUESTION, A, slots, locked=True).sql == A
        assert session.review(QUESTION, B, slots, locked=False).sql == B
        assert (
            session.review(QUESTION, A, {"a": A, "b": B, "copy": B}, locked=False).sql
            == A
        )
    with closing(sqlite3.connect(p)) as c:
        assert c.execute(x.sql).fetchall() == [(2,)]
        assert c.execute(A).fetchall() == [(3,)]
    assert hashlib.sha256(p.read_bytes()).hexdigest() == m["sha256"]


@pytest.mark.parametrize(
    "invalid",
    [
        "SELECT * FROM restricted",
        "SELECT count(*) FROM parcels; DROP TABLE parcels",
        "SELECT readfile(tag) FROM parcels",
        "SELECT missing_value FROM parcels",
        "SELECT tag FROM parcels WHERE site = ?",
        "SELECT LAST_INSERT_ROWID() FROM parcels",
        "PRAGMA table_info(parcels)",
        "WITH RECURSIVE x(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM x) SELECT * FROM x",
        "SELECT RANDOM() FROM parcels",
    ],
)
def test_read_guard(snapshot, demo, invalid):
    m, p = snapshot
    with rank.OutcomeReviewer(m, demo, semantics="set") as session:
        rejected = session.review(QUESTION, invalid, {}, locked=True)
        assert rejected.decision == "blocked_original" and rejected.sql == ""
        assert session.review(QUESTION, invalid, {}, locked=False) == rejected
        keep = session.review(
            QUESTION, A, {"a": A, "b": B, "c": C, "x": invalid}, locked=False
        )
        assert keep.sql == A and keep.decision == "incomplete"
    assert hashlib.sha256(p.read_bytes()).hexdigest() == m["sha256"]


def test_abort_on_bad_input(snapshot, demo):
    m, _ = snapshot
    with rank.OutcomeReviewer(m, demo, semantics="set") as r:
        with pytest.raises(ValueError):
            r.review({**QUESTION, "SQL": A}, A, {}, locked=False)
        with pytest.raises(ValueError):
            r.review(QUESTION, A, {str(i): B for i in range(25)}, locked=False)
        with pytest.raises(ValueError):
            r.review(QUESTION, A, {"a": B}, locked="false")
        missing = r.review(
            QUESTION,
            A,
            {"a": A, "b": "select tag from parcels where 0", "c": C},
            locked=False,
        )
        assert missing.decision == "incomplete" and missing.sql == A
        assert (
            r.review(QUESTION, A, {"a": B, "b": C}, locked=False).decision
            == "no_comparison"
        )
    with pytest.raises(ValueError):
        rank.OutcomeReviewer(m, demo, semantics="bag")


def test_drift_at_close(snapshot, demo):
    m, p = snapshot
    with pytest.raises(ValueError, match="Snapshot changed"):
        with rank.OutcomeReviewer(m, demo, semantics="set") as r:
            r.review(QUESTION, A, {}, locked=True)
            with closing(sqlite3.connect(p)) as db:
                db.executescript("INSERT INTO parcels VALUES(1,'test')")


def private_inputs(p, m):
    q = p / "questions.json"
    f = p / "portfolio.json"
    q.write_text(
        json.dumps([dict(**QUESTION, db_id="logbook", question_id=n) for n in (2, 10)])
    )
    group = {"a": A, "b": B, "c": C}
    rows = {
        str(n): dict(
            request=runner.bind("logbook", QUESTION, m["sha256"]),
            original=A,
            slots=group,
            locked=n == 10,
        )
        for n in (2, 10)
    }
    f.write_text(json.dumps(rows))
    return q, f, rows


def test_approved_batch_is_bound_and_raw_values_not_recorded(snapshot, demo, tmp_path):
    m, _ = snapshot
    q, p, rows = private_inputs(tmp_path, m)
    paths = (q, tmp_path, p, demo)
    manifest = runner.prepare(*paths)[0]
    digest = runner.wire_hash(manifest)
    out = tmp_path / "out"
    result = runner.run(*paths, out, digest)
    assert result["model_calls"] == 0 and result["decisions"] == {
        "dual_margin": 1,
        "protected": 1,
    }
    trace = (out / "trace.jsonl").read_text(encoding="utf8")
    assert (
        "never-display-this" not in trace
        and "do-not-read" not in trace
        and A not in trace
    )
    predictions = json.loads((out / "predict.json").read_bytes())
    assert list(predictions) == ["2", "10"]
    assert predictions["10"].startswith(A) and not predictions["2"].startswith(A)
    rows["2"]["locked"] = True
    p.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="approval"):
        runner.run(*paths, tmp_path / "blocked", digest)
    assert not (tmp_path / "blocked").exists()
    rows["2"]["gold_sql"] = A
    p.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="fields"):
        runner.prepare(*paths)
    del rows["2"]["gold_sql"]
    rows["2"]["request"] = "0" * 64
    p.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="binding"):
        runner.prepare(*paths)


def test_whole_answer_digest_not_truncated_to_preview(tmp_path, snapshot):
    m, p = snapshot
    with closing(sqlite3.connect(p)) as db:
        db.executemany(
            "INSERT INTO parcels VALUES (?,?)", [(i, "D") for i in range(27)]
        )
        db.commit()
    m["sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
    a = rank._observe("select site from parcels order by site", m, 1.0)
    b = rank._observe("select site from parcels where site<30 order by site", m, 1.0)
    assert a[1] == b[1] and a[0] != b[0]


def test_cte_count_stays_inside_allowlist(snapshot, demo):
    meta, _ = snapshot
    nested = (
        "WITH sites AS (SELECT DISTINCT site FROM parcels), "
        "seen AS (SELECT count(*) AS n FROM sites) "
        "SELECT (SELECT count(*) FROM sites) FROM seen WHERE n>0"
    )
    with rank.OutcomeReviewer(meta, demo, semantics="set") as r:
        assert r.review(QUESTION, nested, {}, locked=True).sql == nested
        assert rank._observe(nested, meta, 1.0)[0] == rank._observe(B, meta, 1.0)[0]
        for bad in (
            "WITH sites AS (SELECT * FROM restricted) SELECT count(*) FROM sites",
            "WITH restricted AS (SELECT site FROM parcels) SELECT count(*) FROM main.restricted",
            "WITH sites AS (SELECT * FROM parcels) SELECT (SELECT count(*) FROM restricted) FROM sites",
        ):
            assert (
                r.review(QUESTION, bad, {}, locked=True).decision == "blocked_original"
            )


def test_duplicate_slots_in_json_fail_closed(snapshot, demo, tmp_path):
    meta, _ = snapshot
    q, p, _ = private_inputs(tmp_path, meta)
    p.write_text(p.read_text().replace('"a": ', '"a": "SELECT 1", "a": ', 1))
    with pytest.raises(ValueError, match="Duplicate"):
        runner.prepare(q, tmp_path, p, demo)


def test_storage_guard_rejects_count_even_if_untrusted_alias_matches(snapshot):
    from nexus.algorithms.sql_grounding.observations import connection

    meta, _ = snapshot
    with closing(
        connection(meta, 1, cte_names={"restricted"}, check_cte_counts=True)
    ) as conn:
        for sql in ("SELECT count(*) FROM restricted", "SELECT * FROM restricted"):
            with pytest.raises(sqlite3.DatabaseError):
                conn.execute(sql)
        assert conn.execute("SELECT count(*) FROM parcels").fetchone() == (3,)


def test_prepare_only_no_actual_scan(snapshot, demo):
    meta, _ = snapshot
    # ABS of the smallest signed integer is a runtime error. Preparing the
    # statement is safe and must not count as validating actual answer values.
    x = "SELECT abs(-9223372036854775808) FROM parcels"
    with rank.OutcomeReviewer(meta, demo, semantics="set") as reviewer:
        assert reviewer.review(QUESTION, x, {}, locked=True).decision == "protected"
        assert (
            reviewer.review(QUESTION, A, {"a": A, "b": x}, locked=False).decision
            == "incomplete"
        )


def test_input_limits_and_invalid_owner(snapshot, demo):
    meta, _ = snapshot
    for seconds in (False, -1, 0, 10.01, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            rank.OutcomeReviewer(meta, demo, semantics="set", seconds=seconds)
    with rank.OutcomeReviewer(meta, demo, semantics="set") as review:
        for slot in ("", "long" * 21, "bad\nowner"):
            with pytest.raises(ValueError):
                review.review(QUESTION, A, {slot: A}, locked=False)
        assert (
            review.review(QUESTION, None, {}, locked=False).decision
            == "blocked_original"
        )
