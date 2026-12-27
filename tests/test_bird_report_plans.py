"""Counterexamples on a fictional, renamed data model. No external calls or Dev fixtures."""

import json
import sqlite3
from contextlib import closing

import pytest
from nexus.algorithms.sql_grounding import reports
from nexus.algorithms.sql_grounding.observations import connection, verify_snapshot
from nexus.bench.bird_fresh import table_catalog


@pytest.fixture()
def sample(tmp_path):
    p = tmp_path / "accounts.sqlite"
    with closing(sqlite3.connect(p)) as db:
        db.executescript("""
          CREATE TABLE sites(site PRIMARY KEY, label TEXT);
          CREATE TABLE receipts(sid REFERENCES sites(site), units INTEGER);
          CREATE TABLE inspections(sid REFERENCES sites(site), status TEXT);
          INSERT INTO sites VALUES(1,'blue'),(2,'red');
          INSERT INTO receipts VALUES(1,3),(1,7),(2,4);
          INSERT INTO inspections VALUES(1,'good'),(1,'bad'),(1,'bad');
        """)
    catalog = table_catalog(p)
    yield catalog
    verify_snapshot(catalog)


def query():
    return dict(
        grain="site",
        fields=["site", "received", "rejected"],
        steps=[
            dict(
                name="p1",
                key="intake",
                sql="SELECT sid, sum(units) AS total FROM receipts GROUP BY sid",
            ),
            dict(
                name="p2",
                key="issues",
                sql="SELECT sid, count(*) AS n FROM inspections WHERE status='bad' GROUP BY sid",
            ),
        ],
        final="SELECT s.label, a.total, coalesce(b.n,0) FROM sites s JOIN p1 a ON s.site=a.sid LEFT JOIN p2 b ON s.site=b.sid ORDER BY s.site",
    )


def compile_query(value, sample):
    return reports.assemble(json.dumps(value), sample["tables"])


def result(sample, plan):
    stmt, profile = compile_query(plan, sample)
    names = [s["name"] for s in plan["steps"]] + [s["key"] for s in plan["steps"]]
    with closing(connection(sample, 1, cte_names=set(names))) as db:
        return db.execute(stmt).fetchall(), profile


def test_population_grain_matters(sample):
    expected = [("blue", 10, 2), ("red", 4, 0)]
    with closing(connection(sample, 1)) as db:
        naive = db.execute(
            "SELECT s.label, SUM(r.units), COUNT(i.status) FROM sites s JOIN receipts r ON r.sid=s.site LEFT JOIN inspections i ON i.sid=s.site AND i.status='bad' GROUP BY s.site ORDER BY s.site"
        ).fetchall()
    assert naive == [("blue", 20, 4), ("red", 4, 0)]
    checked, profile = result(sample, query())
    assert checked == expected and profile["steps"] == 2 and profile["width"] == 3
    changed = query()
    changed["final"] = changed["final"].replace("p1", "intake").replace("p2", "issues")
    fixed, profile = result(sample, changed)
    assert fixed == expected and profile["semantic_aliases"] == 2


def test_union_preserves_duplicates(sample):
    q = dict(
        grain="receipt",
        fields=["units"],
        steps=[
            dict(
                name="p1",
                key="combined",
                sql="SELECT units FROM receipts UNION ALL SELECT units FROM receipts",
            )
        ],
        final="SELECT units FROM combined ORDER BY units",
    )
    assert result(sample, q)[0] == [(3,), (3,), (4,), (4,), (7,), (7,)]
    q["steps"][0]["sql"] += " , sid"
    with pytest.raises(ValueError):
        compile_query(q, sample)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM receipts",
        "SELECT units FROM receipts; DROP TABLE sites",
        "SELECT title FROM unlisted",
        "SELECT readfile('/dev/null') FROM receipts",
        "SELECT WRITEFILE('no', 'no') FROM receipts",
        'SELECT "readfile"(label) FROM sites',
        "SELECT last_insert_rowid() FROM sites",
        "SELECT changes() FROM sites",
        "SELECT load_extension('no') FROM sites",
        "SELECT random() FROM receipts",
        "SELECT units FROM tmp.receipts",
        "SELECT ? FROM receipts",
        "SELECT units FROM receipts WHERE sid=:arg",
        "SELECT 2",
        "SELECT sid FROM p1",
        "SELECT * FROM pragma_database_list",
        "SELECT sid FROM receipts -- accepted",
        "SELECT units FROM receipts; SELECT 1",
        "ATTACH DATABASE 'x' AS test",
        "DELETE FROM receipts",
    ],
)
def test_fragment_is_not_a_program(sample, statement):
    with pytest.raises(ValueError):
        compile_query(
            dict(grain="site", fields=["test"], steps=[], final=statement), sample
        )


@pytest.mark.parametrize(
    "condition",
    [
        "collision",
        "future",
        "duplicate",
        "cycle",
        "unused",
        "alias",
        "width",
        "only_some",
        "table",
        "conflict",
    ],
)
def test_graph_rejected(sample, condition):
    q = query()
    a, b = q["steps"]
    if condition == "collision":
        a["key"] = "sites"
        q["final"] = q["final"].replace("p1", "sites")
    if condition == "future":
        a["sql"] = "SELECT sid, n FROM p2"
    if condition == "duplicate":
        b["name"] = "p1"
    if condition == "cycle":
        b["sql"] = "SELECT sid,1 FROM p2"
    if condition == "unused":
        q["final"] = q["final"].replace("p1", "receipts")
    if condition == "alias":
        b["key"] = a["key"]
        q["final"] = q["final"].replace("p1", "intake")
    if condition == "width":
        q["fields"].append("other")
    if condition == "only_some":
        q["steps"][1]["sql"] = "SELECT * FROM receipts"
    if condition == "table":
        q["final"] = q["final"].replace("sites", "unused")
    if condition == "conflict":
        q["final"] = q["final"].replace(
            "ORDER BY", "JOIN intake t ON t.sid=s.site ORDER BY"
        )
    with pytest.raises(ValueError):
        compile_query(q, sample)


def test_duplicated_json_key_and_untrusted_field(sample):
    with pytest.raises(ValueError):
        reports.assemble('{"grain":1,"grain":2}', sample["tables"])
    with pytest.raises(ValueError):
        compile_query(dict(query(), answer="hidden"), sample)


def test_thresholds_and_prompt(sample):
    assert not reports.is_report("?" * 199, None)
    assert reports.is_report("?" * 200, "")
    assert reports.is_report("short", "t" * 300)
    request = reports.request(
        dict(question="How many per site?", evidence="id is the site"),
        sample["tables"],
        (),
    )
    assert [m["role"] for m in request] == ["system", "user"]
    assert not any("blue" in m["content"] for m in request)
    assert set(json.loads(request[-1]["content"])) == {
        "question",
        "definition",
        "schema",
        "dictionary",
    }
