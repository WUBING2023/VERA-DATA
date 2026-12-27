"""Independent data, names and questions. Pure mechanisms, no benchmark answers."""

from contextlib import closing
from hashlib import sha256
import sqlite3

import pytest
from nexus.algorithms.sql_grounding.committee import Candidate, QueryPortfolio


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "fabric.db"
    with closing(sqlite3.connect(path)) as c:
        c.executescript("""
            CREATE TABLE bolts(depot TEXT, rolls INTEGER, weight REAL, returned INTEGER);
            INSERT INTO bolts VALUES ('E',1,4,0),('E',3,3,0),('W',1,4,1),('W',1,7,0);
            CREATE TABLE payroll(amount INTEGER);
            INSERT INTO payroll VALUES (100);
        """)
    return {
        "path": str(path),
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "tables": {"bolts": {}},
    }


TOTAL = "SELECT SUM(rolls) FROM bolts"
NET = "SELECT SUM(rolls) FROM bolts WHERE returned=0"
OTHER = (
    "WITH b AS (SELECT rolls FROM bolts WHERE NOT returned) SELECT TOTAL(rolls) FROM b"
)
MISSING = "SELECT rolls FROM bolts WHERE rolls<0"


def slot(key, sql, owner=None, stage="direct"):
    return Candidate(key, owner or key, sql, stage)


def test_count_net_changes_when_request_excludes_returns(catalog):
    # A trusted orchestration layer supplies slots, never model-provided scores.
    with QueryPortfolio(catalog) as db:
        out = db.compare(TOTAL, [slot("a", NET), slot("b", OTHER)])
        assert out.action == "independent_agreement" and out.sql == NET
        assert out.competing_results == 1 and out.direct_votes == 2
        assert db.compare(NET, [slot("peer", TOTAL)]).sql == NET
        assert (
            db.compare(TOTAL, [slot("a", NET), slot("b", OTHER)], locked=True).sql
            == TOTAL
        )


def test_corroboration_requires_an_external_source(catalog):
    d = [slot(str(i), NET, "variants", "draft") for i in range(4)]
    db = QueryPortfolio(catalog)
    assert db.compare(TOTAL, d + [slot("same", OTHER, "variants")]).sql == TOTAL
    choice = db.compare(TOTAL, d + [slot("external", OTHER)])
    assert choice.action == "cross_view_corroboration"
    assert choice.view_votes == 4
    assert (
        db.compare(
            TOTAL,
            d + [slot("external", OTHER), slot("own", TOTAL), slot("own2", TOTAL)],
        ).sql
        == TOTAL
    )


def test_no_doubled_owner_and_no_duplicate_slot(catalog):
    db = QueryPortfolio(catalog)
    with pytest.raises(ValueError, match="counted twice"):
        db.compare(NET, [slot("a", TOTAL, "gen"), slot("b", TOTAL, "gen")])
    with pytest.raises(ValueError, match="duplicated"):
        db.compare(NET, [slot("a", TOTAL), slot("a", OTHER)])
    with pytest.raises(ValueError, match="budget"):
        db.compare(NET, [slot(str(i), TOTAL, "gen", "draft") for i in range(6)])


def test_rows_not_counts_order_nulls_or_numeric_strings(catalog):
    with QueryPortfolio(catalog) as ordered:
        assert (
            ordered.compare(
                TOTAL, [slot("x", NET), slot("y", "SELECT '5' FROM bolts LIMIT 1")]
            ).sql
            == TOTAL
        )
        assert (
            ordered.compare(
                TOTAL, [slot("x", MISSING), slot("y", "SELECT NULL FROM bolts")]
            ).sql
            == TOTAL
        )
        assert (
            ordered.compare(
                TOTAL, [slot("x", NET), slot("y", OTHER), slot("z", TOTAL)]
            ).sql
            == NET
        )
        assert (
            ordered.compare(
                TOTAL, [slot("x", NET), slot("y", NET), slot("z", MISSING)]
            ).sql
            == NET
        )
        tie = [
            slot("x", NET),
            slot("y", OTHER),
            slot("z", "SELECT COUNT(*) FROM bolts"),
            slot("w", "SELECT MAX(rolls)+1 FROM bolts"),
        ]
        assert ordered.compare(TOTAL, tie).sql == TOTAL
    modes = ("ordered", "bag", "set")

    def flips(other):
        sql = "SELECT rolls FROM bolts ORDER BY rolls"
        alts = [slot("first", sql), slot("second", other)]
        return [
            QueryPortfolio(catalog, semantics=m).compare(TOTAL, alts).sql != TOTAL
            for m in modes
        ]

    assert flips("SELECT rolls FROM bolts ORDER BY rolls DESC") == [False, True, True]
    assert flips("SELECT DISTINCT rolls FROM bolts") == [False, False, True]


@pytest.mark.parametrize(
    "bad",
    [
        "DELETE FROM bolts",
        "SELECT * FROM payroll",
        "SELECT * FROM unknown",
        "SELECT rolls FROM bolts; DROP TABLE bolts",
        "SELECT readfile(depot) FROM bolts",
        "SELECT random() FROM bolts",
        "WITH x AS (SELECT amount FROM payroll) SELECT * FROM x",
        "ATTACH DATABASE 'evil' AS another",
        "SELECT r FROM bolts",
        "WITH RECURSIVE w AS (SELECT rolls FROM bolts) SELECT * FROM w",
    ],
)
def test_untrusted_candidate_never_receives_vote(catalog, bad):
    with QueryPortfolio(catalog) as db:
        out = db.compare(TOTAL, [slot("a", bad), slot("b", bad)])
        assert out.sql == TOTAL and out.states["a"] == "invalid"
        with pytest.raises(ValueError, match="unauthorized"):
            db.compare(bad, [])


def test_cap_and_changed_files_not_used(catalog):
    db = QueryPortfolio(catalog, row_cap=2)
    sql = "SELECT rolls FROM bolts"
    assert db.compare(TOTAL, [slot("a", sql), slot("b", sql)]).states["a"] == "partial"
    assert (
        db.compare(sql, [slot("a", TOTAL), slot("b", TOTAL)]).action
        == "incomplete_incumbent"
    )
    with closing(sqlite3.connect(catalog["path"])) as c:
        c.executescript(
            "INSERT INTO bolts VALUES ('W',9,19,1); CREATE TABLE history(seq INT)"
        )
    with pytest.raises(ValueError, match="changed"):
        db.compare(TOTAL, [])
    with pytest.raises(ValueError, match="changed"):
        QueryPortfolio(catalog)


def test_agreement_alone_cannot_resolve_intent(catalog):
    # Negative control. A request for gross shipments includes returns.
    # The same majority choices are wrong for this definition. Keep it visible.
    with QueryPortfolio(catalog) as db:
        majority = db.compare(TOTAL, [slot("x", NET), slot("y", OTHER)])
        gross = db.compare(TOTAL, [slot("x", NET), slot("y", OTHER)], locked=True)
    with closing(
        sqlite3.connect("file:" + catalog["path"] + "?mode=ro", uri=True)
    ) as c:
        assert c.execute(majority.sql).fetchone()[0] == 5
        assert c.execute(gross.sql).fetchone()[0] == 6
