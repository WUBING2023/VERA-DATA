"""Independent, synthetic examples for the shared SQLite evidence layer."""

import sqlite3
from contextlib import closing
from hashlib import sha256

import pytest

from nexus.algorithms.sql_grounding import QueryGrounder
from nexus.algorithms.sql_grounding.plans import infer_role


def shop(tmp_path, *, unit_price=False):
    path = tmp_path / "sample.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE ledger (item_code INTEGER, qty INTEGER, cost REAL, period TEXT, category TEXT, zone TEXT);
        CREATE TABLE team (given_name TEXT, family_name TEXT, result INTEGER, registered TEXT);
        CREATE TABLE forbidden (private TEXT);
        INSERT INTO forbidden VALUES ('not_authorized');
        INSERT INTO team VALUES ('Deb','Lee',12,'2021-03-05 09:10:00.0'),
                                ('Bill','Li',15,'2020-06-02 00:00:00.0'),
                                (NULL,NULL,16,'2020-06-02 00:00:00.0'),
                                ('An','Li',1,'2020-06-02 00:00:00.0'),
                                ('Kai','Li',2,'2020-06-02 00:00:00.0');
        """)
        rows = [
            (k, i, (k + 3) * (1 if unit_price else i), f"{y}02", "Blue", "East")
            for y in [2019, 2020]
            for k in [1, 2, 3]
            for i in range(1, 21)
        ]
        db.executemany("INSERT INTO ledger VALUES (?,?,?,?,?,?)", rows)
        tables = {
            name: {
                "cols": [
                    (a[1], a[2], a[5])
                    for a in db.execute("PRAGMA table_info(" + name + ")")
                ]
            }
            for name in ("ledger", "team")
        }
        db.commit()
    return dict(
        path=str(path), sha256=sha256(path.read_bytes()).hexdigest(), tables=tables
    )


def run_sql(meta, sql):
    with closing(sqlite3.connect("file:" + meta["path"] + "?mode=ro", uri=True)) as db:
        return db.execute(sql).fetchall()


def test_amount_correction_has_a_numeric_counterfactual(tmp_path):
    m = shop(tmp_path)
    q = "What was total spending?"
    engine = QueryGrounder(m, [q])
    s = "SELECT SUM(l.qty*l.cost) FROM ledger AS l"
    alt = engine.alternatives(q, s)
    assert len(alt) == 1 and alt[0].kind == "price_grain"
    assert run_sql(m, alt[0].sql) == [(6300,)] and run_sql(m, s) != [(6300,)]
    assert not engine.alternatives(q, s, "cost is unit price")
    assert not engine.alternatives(q, s, "Revenue = qty * cost")
    assert not engine.alternatives(q, "SELECT sum(cost) FROM ledger")
    assert not engine.alternatives(
        q,
        "SELECT SUM(x.qty*y.cost) FROM ledger AS x JOIN ledger AS y ON y.item_code=x.item_code",
    )
    engine.verify()


def test_unit_price_and_inconclusive_strata_preserved(tmp_path):
    m = shop(tmp_path, unit_price=True)
    q = "Give sales per product"
    engine = QueryGrounder(m, [q])
    assert not engine.alternatives(
        q, "SELECT item_code, SUM(qty*cost) FROM ledger GROUP BY item_code"
    )
    mixed = [(a, i, i * 10 if a == 1 else 3) for a in (1, 2) for i in range(1, 65)]
    assert infer_role(mixed)["role"] == "unknown"
    assert infer_role([(1, i, i * 10) for i in range(1, 71)])["role"] == "unknown"
    assert (
        infer_role([(1, 0, 3), (2, 1, None), (1, float("nan"), 0)])["role"] == "unknown"
    )


def test_compose_storage_and_measure_without_changing_the_source(tmp_path):
    m = shop(tmp_path)
    q = "Give spending for 2019"
    engine = QueryGrounder(m, [q])
    s = "SELECT SUM(x.qty*x.cost) FROM ledger x WHERE strftime('%Y', x.period)='2019'"
    assert run_sql(m, s) == [(None,)]
    a = engine.alternatives(q, s)
    assert a[0].kind == "price_and_date"
    assert run_sql(m, a[0].sql) == [(3150,)]
    engine.verify()


def test_timestamp_preserves_precision_and_rejects_ambiguous_dates(tmp_path):
    m = shop(tmp_path)
    q = "Who registered at the specified time?"
    engine = QueryGrounder(m, [q])

    def query(value):
        return "SELECT given_name FROM team WHERE registered='" + value + "'"

    opt = engine.alternatives(q, query("2021/3/5 09:10:00.0"))
    assert opt[0].kind == "timestamp_scale"
    assert run_sql(m, opt[0].sql) == [("Deb",)]
    for v in ("03/05/2021 09:10:00", "2021/13/1 09:10:00", "2021/3/5 09:10:00.01"):
        assert not engine.alternatives(q, query(v))


def test_explicit_name_format_and_identity(tmp_path):
    m = shop(tmp_path)
    engine = QueryGrounder(m, [])
    s = "SELECT u.given_name || ' ' || u.family_name AS label FROM team u WHERE u.result=12"
    opt = engine.alternatives("Who scored twelve?", s)
    assert (opt[0].original_columns, opt[0].proposed_columns) == (1, 2)
    assert run_sql(m, opt[0].sql) == [("Deb", "Lee")]
    for q in ["Return as a single column", "Use one string", "Concatenate both names"]:
        assert not engine.alternatives(q, s)
    assert not engine.alternatives("Who?", s + " ORDER BY label")
    assert not engine.alternatives("Who?", s + " ORDER BY 1")
    assert not engine.alternatives(
        "Who?",
        s.replace("team u", "team u JOIN team v ON v.result=u.result").replace(
            "u.family_name", "v.family_name"
        ),
    )


def test_empty_join_alone_does_not_change_source(tmp_path):
    m = shop(tmp_path)
    q = "List items from Blue"
    engine = QueryGrounder(m, [q, "Which East item?"])
    s = "SELECT item_code FROM ledger WHERE zone='Blue'"
    assert run_sql(m, s) == []
    assert engine.alternatives(q, s)[0].kind == "observed_binding"
    assert not engine.alternatives("List items from zone Blue", s)
    assert not engine.alternatives(q, s, "zone refers to the zone")
    assert not engine.alternatives("Which East item?", s)
    assert not engine.alternatives(q, s + " AND qty=9999")


def test_ranked_entity_question(tmp_path):
    m = shop(tmp_path)
    engine = QueryGrounder(m, [])
    s = "SELECT given_name FROM team ORDER BY result DESC LIMIT 1"
    opt = engine.alternatives("Who has the best result?", s)
    assert opt[0].kind == "known_ranked_entity"
    assert run_sql(m, opt[0].sql) == [("Bill",)]
    assert not engine.alternatives("Which result has a missing name?", s)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM team",
        "SELECT * FROM forbidden",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM team; DELETE FROM team",
        "ATTACH 'x' AS x",
        "SELECT load_extension('x') FROM team",
    ],
)
def test_policy_and_immutability(tmp_path, sql):
    m = shop(tmp_path)
    engine = QueryGrounder(m, [])
    with pytest.raises((ValueError, sqlite3.Error)):
        engine.alternatives("show columns", sql)
    engine.verify()


def test_snapshot_drift_and_sidecars(tmp_path):
    m = shop(tmp_path)
    with pytest.raises(ValueError):
        QueryGrounder(dict(m, sha256="0" * 64), [])
    wal = tmp_path / "sample.sqlite-wal"
    wal.write_bytes(b"")
    engine = QueryGrounder(m, [])
    wal.write_bytes(b"pending changes")
    with pytest.raises(ValueError):
        engine.verify()
    with pytest.raises(ValueError):
        engine.alternatives("What is the total?", "SELECT sum(cost) FROM ledger")
    with pytest.raises(ValueError):
        QueryGrounder(m, [])


def test_snapshot_changed_after_open(tmp_path):
    m = shop(tmp_path)
    engine = QueryGrounder(m, [])
    with closing(sqlite3.connect(m["path"])) as db:
        db.execute("UPDATE ledger SET cost=999")
        db.commit()
    with pytest.raises(ValueError):
        engine.verify()


def test_cte_keeps_physical_grants(tmp_path):
    m = shop(tmp_path)
    engine = QueryGrounder(m, [])
    query = "WITH a AS (SELECT sum(qty*cost) total FROM ledger) SELECT total FROM a"
    options = engine.alternatives("What was the total spending?", query)
    assert options[0].kind == "price_grain"
    assert run_sql(m, options[0].sql) == [(6300,)]
    with pytest.raises((ValueError, sqlite3.Error)):
        engine.alternatives(
            "What is the secret?", "WITH a AS (SELECT * FROM forbidden) SELECT * FROM a"
        )
