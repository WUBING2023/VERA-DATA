"""Probe repetition at the declared aggregate grain before expanding a join."""
import duckdb
import pytest

from nexus.algorithms.relation_proof import repeated_filter


@pytest.fixture
def ledger():
    with duckdb.connect(config={"enable_external_access": False}) as db:
        db.execute("CREATE TABLE charges(site VARCHAR, slip INTEGER, team VARCHAR, fee INTEGER)")
        db.execute("INSERT INTO charges VALUES ('A',1,'K',6),('A',1,'F',9),('B',1,'K',8),"
                   "('A',NULL,'K',4),('A',NULL,'K',6)")
        yield db


def query(reverse, group="c.team_label", measure="SUM(d.fee)", distinct=""):
    sides = ("chosen c", "charges d")
    left, right = reversed(sides) if reverse else sides
    return f"""WITH chosen AS (
        SELECT {distinct} site, slip AS ticket, team AS team_label FROM charges WHERE fee>0
    ), sums AS (
        SELECT {group} AS owner, {measure} AS total FROM {left} INNER JOIN {right}
        ON d.site=c.site AND c.ticket=d.slip GROUP BY {group} ORDER BY {group}
    ) SELECT * FROM sums ORDER BY owner"""


def probe(db, sql):
    def scalar(stmt):
        assert " JOIN " not in stmt.upper()  # no quadratic product in the probe
        return db.execute(stmt).fetchone()[0]
    return repeated_filter(sql, {"charges": {}}, scalar)


@pytest.mark.parametrize("reverse", (True, False))
@pytest.mark.parametrize("fn", ("SUM", "AVG"))
def test_only_multiplication_in_same_bucket_counts(ledger, reverse, fn):
    sql = query(reverse, measure=f"{fn}(d.fee)")
    # Distinct groups for one key, separate namespaces and NULL join keys
    # must all survive. Only the second identical key AND team is a witness.
    assert probe(ledger, sql) is None
    ledger.execute("INSERT INTO charges VALUES ('A',1,'F',9)")
    assert probe(ledger, sql) == dict(source="charges", filtered_keys=["site", "ticket"],
                                     repeated_groups=1, within_group=["team_label"])
    assert probe(ledger, sql.replace("GROUP BY c.team_label", "GROUP BY 1")) is not None
    assert probe(ledger, query(reverse, distinct="DISTINCT")) is None
    assert probe(ledger, query(reverse, group="d.team"))["repeated_groups"] == 1
    if fn == "SUM":
        assert ledger.execute(sql).fetchall() == [("F", 48), ("K", 32)]
        assert ledger.execute(query(reverse, distinct="DISTINCT")).fetchall() == [("F", 24), ("K", 32)]


@pytest.mark.parametrize("reverse", (True, False))
def test_explicit_pairs_and_other_operations_remain_available(ledger, reverse):
    ledger.execute("INSERT INTO charges VALUES ('A',1,'F',9)")
    for measure in ("COUNT(*)", "SUM(c.ticket*d.fee)", "SUM(d.fee)+MAX(c.ticket)"):
        sql = query(reverse, measure=measure)
        assert ledger.execute(sql).fetchall()
        assert probe(ledger, sql) is None
    assert probe(ledger, query(reverse).replace("team AS", "lower(team) AS")) is None
    assert probe(ledger, query(reverse).replace("INNER JOIN", "LEFT JOIN")) is None
