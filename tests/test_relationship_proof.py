import pytest

from nexus.algorithms.relation_proof import decimal_scale, probe_join
from nexus.harness.local_sql import guarded, private_session, validate_join_scope

SCOPE = {"sales":{"record_id":"record","k":"invoice","plant":"site"},
         "payments":{"doc":"invoice","org":"site","line":None}}
GOOD = "p.doc=s.k AND p.org=s.plant"


def test_grain():
    with private_session() as db:
        db.execute("CREATE TABLE sales AS SELECT * FROM (VALUES (9000001,1,2,4.55), (9000002,1,3,2.45)) AS input(record_id,k,plant,amount)")
        db.execute("CREATE TABLE payments AS SELECT * FROM (VALUES (1,2,0,185),(1,2,1,30),(1,3,0,10)) AS input(doc,org,line,cents)")
        probes=[]
        callback=lambda *args:probe_join(db,*args,probes)
        sql = "SELECT SUM(s.amount - p.cents/100.0) FROM sales s LEFT JOIN payments p ON " + GOOD
        with pytest.raises(ValueError,match="extraneous_identity"):
            validate_join_scope(sql+" AND p.line=s.record_id",SCOPE,callback)
        with pytest.raises(ValueError,match="duplicated_parent_amount"):
            validate_join_scope(sql,SCOPE,callback)
        assert probes[-1]["extra_rows"]==1
        with pytest.raises(ValueError,match="empty_identity_join"):
            validate_join_scope(sql+" AND p.line<0",SCOPE,callback)
        correct = ("WITH refunds AS (SELECT doc,org,SUM(cents) AS cents FROM payments GROUP BY doc,org) "
                   +sql.replace("payments p","refunds p"))
        new, n = decimal_scale(correct)
        assert n==1
        validate_join_scope(new,SCOPE,callback)
        assert probes[-1]["matched_rows"]==2 and probes[-1]["extra_rows"]==0
        assert str(db.execute(new).fetchone()[0])=="4.75"
        validate_join_scope("WITH x AS (SELECT doc,org,line,cents FROM payments), "
                            "q AS (SELECT doc,org,SUM(cents) AS c FROM x GROUP BY doc,org), "
                            "v AS (SELECT s.plant,p.c FROM sales s JOIN q p ON "+GOOD+") SELECT SUM(c) FROM v",
                            SCOPE,callback)
        assert probes[-1]["matched_rows"]==2


def test_summary_is_not_a_window():
    with private_session() as db:
        for query in ["SELECT k,SUM(amount) OVER () AS x FROM sales",
                      "SELECT k,(SELECT count(*) FROM sales) AS x FROM sales"]:
            with pytest.raises(ValueError,match="summary_required"):
                guarded(db,query,SCOPE,aggregate_only=True)
        guarded(db,"SELECT plant,SUM(amount) AS total FROM sales GROUP BY plant",SCOPE,aggregate_only=True)


def test_no_disguised_scope():
    with pytest.raises(ValueError,match="identity_scope"):
        validate_join_scope("SELECT s.k,(SELECT COUNT(*) FROM payments p WHERE p.doc=s.k) FROM sales s",SCOPE)
    with pytest.raises(ValueError,match="identity_scope"):
        validate_join_scope("WITH u AS (SELECT k, plant FROM sales UNION ALL SELECT line AS k, org AS plant FROM payments) "
                            "SELECT u.k FROM u JOIN payments p ON u.k=p.doc",SCOPE)


def test_bridge_cannot_silently_erase_a_local_key_component():
    scope = {**SCOPE, "plants":{"code":"site"}}
    query = ("SELECT s.k, p.doc FROM sales s JOIN plants c ON c.code=s.plant "
             "LEFT JOIN payments p ON p.org=c.code")
    # Site coverage can be perfect with exactly one *wrong* invoice per site.
    with private_session() as db:
        db.execute("CREATE TABLE sales AS SELECT 10 AS k, 3 AS plant")
        db.execute("CREATE TABLE plants AS SELECT 3 AS code")
        db.execute("CREATE TABLE payments AS SELECT 11 AS doc, 3 AS org")
        assert db.execute(query).fetchall() == [(10, 11)]
        with pytest.raises(ValueError,match="identity_scope"):
            validate_join_scope(query,scope)
        safe = query + " AND p.doc=s.k"
        validate_join_scope(safe,scope)
        assert db.execute(safe).fetchall() == [(10, None)]


def test_non_power_division_preserved():
    assert decimal_scale("SELECT amount/13 FROM sales")==("SELECT amount/13 FROM sales",0)
    assert decimal_scale("SELECT amount/0 FROM sales")[1]==0
