"""Unseen synthetic data. No BIRD names, prior candidates or scores are needed."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3

import pytest

from nexus.algorithms.sql_grounding.committee import (
    Candidate,
    GenerationViews,
    QueryPortfolio,
)
from nexus.bench.bird_portfolio import binding, family_proposals


@pytest.fixture
def fares(tmp_path):
    p = tmp_path / "fares.sqlite"
    with closing(sqlite3.connect(p)) as db:
        db.executescript("""
        CREATE TABLE taps(stop TEXT,seconds INTEGER);
        INSERT INTO taps VALUES ('east',2), ('east',3), ('west',5);
        """)
    return dict(
        path=str(p),
        sha256=sha256(p.read_bytes()).hexdigest(),
        tables={
            "taps": {"cols": [["stop", "TEXT", 0], ["seconds", "INTEGER", 0]], "fk": []}
        },
    )


ROW = "SELECT COUNT(*) FROM taps"
PERSON = "SELECT COUNT(DISTINCT stop) FROM taps"
TOTAL = "SELECT SUM(seconds) FROM taps"


def common():
    return [Candidate("first", "alpha", ROW), Candidate("second", "beta", ROW)]


def test_family_that_is_repeated_does_not_defeat_two_independent_votes(fares):
    with QueryPortfolio(fares, semantics="set") as portable:
        for x in [PERSON, "", "SELECT 1 FROM other_table"]:
            v = GenerationViews("gamma", PERSON, PERSON, x)
            z = portable.compare(ROW, common(), variants=v)
            assert z.sql == ROW
        assert z.states["generation.resolver"] == "invalid"


def test_independent_strict_majority_can_correct_a_count_but_not_a_lock(fares):
    alt = "SELECT count(*) FROM (SELECT DISTINCT stop FROM taps)"
    variants = GenerationViews("gamma", PERSON, alt, "")
    candidates = common() + [
        Candidate("c", "delta", PERSON),
        Candidate("d", "epsilon", alt),
    ]
    with QueryPortfolio(fares, semantics="set") as db:
        assert db.compare(ROW, candidates).sql == ROW
        outcome = db.compare(ROW, candidates, variants=variants)
        assert outcome.sql == PERSON and outcome.action == "family_corroboration"
        assert outcome.states["generation.resolver"] == "absent"
        assert db.compare(ROW, candidates, variants=variants, locked=True).sql == ROW
    with closing(sqlite3.connect(f"file:{fares['path']}?mode=ro", uri=True)) as read:
        assert read.execute(outcome.sql).fetchall() == [(2,)]
        assert read.execute(ROW).fetchall() == [(3,)]


def test_family_cannot_override_a_verified_answer_or_create_a_source(fares):
    v = GenerationViews("gamma", PERSON, PERSON, "")
    with QueryPortfolio(fares) as db:
        with pytest.raises(ValueError, match="sibling producer"):
            db.compare(
                ROW, common(), variants=GenerationViews("beta", TOTAL, TOTAL, TOTAL)
            )
        with pytest.raises(ValueError, match="sibling query"):
            db.compare(
                ROW, common(), variants=GenerationViews("gamma", "q" * 24001, "", "")
            )
        with pytest.raises(ValueError, match="sibling producer"):
            db.compare(ROW, [Candidate("generation.typed", "other", TOTAL)], variants=v)
        # Both alternatives have 3 independent producers. Keep the supported incumbent.
        tied = common() + [
            Candidate(str(i), str(i), q)
            for i, q in enumerate([PERSON, PERSON, TOTAL, TOTAL, TOTAL])
        ]
        assert db.compare(ROW, tied, variants=v).sql == ROW
        a = db.compare(
            ROW,
            common(),
            variants=GenerationViews(
                "gamma", "DELETE FROM taps", "SELECT random()", TOTAL
            ),
        )
        assert (
            a.sql == ROW
            and a.states["generation.typed"]
            == a.states["generation.schema"]
            == "invalid"
        )
        assert a.states["generation.resolver"] == "ok"
    assert sha256(Path(fares["path"]).read_bytes()).hexdigest() == fares["sha256"]


def test_family_bundle_rejects_duplicates_or_verdicts():
    t = dict(db="fares", question="How many stops?", evidence="")
    r = dict(
        db=t["db"], request=binding(t), slots={"ask": ROW}, variants=[ROW, PERSON, ""]
    )
    _, siblings = family_proposals(r, t)
    assert siblings.owner == "c" and siblings.resolver == ""
    for edit in [
        {"votes": 9},
        {"variants": [ROW, PERSON]},
        {"variants": [ROW, PERSON, {}]},
        {"slots": {"c": TOTAL}},
        {"request": "elsewhere"},
    ]:
        with pytest.raises(ValueError):
            family_proposals(r | edit, t)
