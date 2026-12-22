"""An existence question counts qualifying members once, not matching events."""
import json

import duckdb
import pytest

from nexus.algorithms import analyst, relation_proof


ASK = "按经办区统计有多少笔借用，在发放后两天内出现过有效签收？"
EN = "For each zone, how many loans with at least one receipt within two days?"
CATALOG = {
    "loans":{"columns":{"branch":"VARCHAR","slip":"INTEGER","zone":"VARCHAR","started":"DATE"}},
    "scans":{"columns":{"site":"VARCHAR","ticket":"INTEGER","logged":"DATE","valid":"BOOLEAN"}},
}
LINK = (" FROM loans l JOIN scans s ON l.slip=s.ticket AND s.site=l.branch "
        "WHERE s.valid AND s.logged >= l.started AND s.logged < l.started + INTERVAL 2 DAY")
DIRECT = "SELECT l.zone, COUNT(*)" + LINK + " GROUP BY l.zone"
BAD = ("WITH inactive AS (SELECT DISTINCT site, ticket FROM scans), "
       "detail AS (SELECT l.zone AS district, l.branch, l.slip" + LINK +
       ") SELECT district, COUNT(*) AS n FROM detail GROUP BY district")
GOOD = BAD.replace("SELECT l.zone", "SELECT DISTINCT l.zone")


@pytest.fixture
def db():
    with duckdb.connect(config={"enable_external_access":False}) as con:
        con.execute("CREATE TABLE loans(branch VARCHAR, slip INT, zone VARCHAR, started DATE)")
        con.execute("CREATE TABLE scans(site VARCHAR, ticket INT, logged DATE, valid BOOLEAN)")
        con.execute("""INSERT INTO loans VALUES
                       ('U',1,'A','2023-01-01'),('V',1,'A','2023-01-01'),('U',2,'B','2023-01-02')""")
        con.execute("""INSERT INTO scans VALUES
                       ('U',1,'2023-01-01',True),('V',1,'2023-01-01',True),
                       ('U',1,'2023-01-02',True),('V',1,'2023-01-03',True),
                       ('V',1,'2023-01-02',False),('U',2,'2023-01-04',True)""")
        yield con


@pytest.mark.parametrize("question", [ASK, EN])
@pytest.mark.parametrize("sql", [DIRECT, BAD, BAD.replace("FROM detail GROUP", "FROM detail AS d GROUP")])
def test_measure_only_matching_members(db, sql, question):
    probes=[]
    def scalar(query):
        probes.append(query)
        return db.execute(query).fetchone()[0]
    assert db.execute(sql).fetchall() == [("A",3)]
    hit=relation_proof.repeated_membership(question, sql, CATALOG, scalar)
    assert hit=={"source":"loans","keys":["slip","branch"],"repeated_groups":1}
    assert len(probes)==2 and "inactive" not in probes[1]
    assert db.execute(GOOD).fetchall() == [("A",2)]
    # More than one event exists but the rest are outside the window or ineligible.
    db.execute("DELETE FROM scans WHERE site='U' AND logged='2023-01-02'")
    assert not relation_proof.repeated_membership(question, sql, CATALOG, scalar)
    assert db.execute(sql).fetchall()==[("A",2)]


@pytest.mark.parametrize(("text","sql"), [
    (ASK,GOOD), (ASK,DIRECT.replace("COUNT(*)", "COUNT(DISTINCT (l.branch,l.slip))")),
    (ASK,DIRECT.replace("COUNT(*)", "COUNT(s.logged)")),
    (ASK,DIRECT.replace("l.zone", "s.site")),
    (ASK,DIRECT.replace(" AND s.site", " OR s.site")),
    (ASK,DIRECT.replace(" JOIN ", " LEFT JOIN ")),
    (ASK,DIRECT.replace("COUNT(*)","COUNT(*) FILTER(WHERE s.valid)")),
    (ASK,BAD.replace("FROM detail GROUP", "FROM detail WHERE slip=1 GROUP")),
    (ASK,BAD.replace("SELECT l.zone", "SELECT upper(l.zone)")),
    (ASK,BAD.replace("l.slip=s.ticket", "l.slip+1=s.ticket")),
    (ASK,BAD.replace("detail AS", "detail(district,branch,slip) AS")),
    ("每个区总共有多少次有效签收？同一笔借用可以有多次签收。",DIRECT),
    (ASK+"重复签收也算。",DIRECT),
    ("Count every occurrence with at least one valid status. Include duplicates.", DIRECT),
])
def test_no_guess_for_unproven_shape(text,sql):
    def forbidden(_):
        raise AssertionError("outside the membership contract")
    assert relation_proof.repeated_membership(text,sql,CATALOG,forbidden) is None


def test_ambiguous_scope_does_not_assert_unique_identity(db):
    db.execute("INSERT INTO loans SELECT * FROM loans WHERE branch='U' AND slip=1")
    assert not relation_proof.repeated_membership(ASK, BAD, CATALOG, lambda q:db.execute(q).fetchone()[0])


def test_bounded_repair_and_no_disclosure(db):
    plans = iter((BAD,GOOD))
    requests=[]
    def ask(messages):
        requests.append(messages[-1]["content"])
        return json.dumps({"sql":next(plans)}),"stop",str(len(requests))
    def read(query):
        assert query == GOOD
        return db.execute(query).fetchall(),dict(sql=query,shape=dict(status="ok",column_count=2,rows=1))
    answer,trace=analyst.plan_and_read(ASK,CATALOG,"",read,ask,attempts=2,audit=False,
                                      count_probe=lambda q:db.execute(q).fetchone()[0])
    assert answer==[("A",2)] and len(requests)==2 and trace[-1]["selected"]
    assert trace[0]["shape"]["status"]=="repeated_membership"
    assert trace[0]["repeated_membership"]["repeated_groups"]==1
    assert "full parent identity" in requests[1] and "repeated_groups" not in requests[1]
