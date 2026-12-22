"""Output-key tests and negative controls for scoped parent/child inferences."""
from types import SimpleNamespace

import pytest
from nexus.harness.measure_guard import calendar_contract, number_quarters, scoped_pairs, scope_guard
from nexus.harness.local_sql import validate_join_scope, private_session, guarded


def billing():
    fields={"events":["fleet","rid"],"edits":["carrier","entry","rev"]}
    config=SimpleNamespace(sources={
        t:SimpleNamespace(primary=tuple(cols),labels=dict(zip(cols,["Team","Card","Revision"])))
        for t,cols in fields.items()})
    def make(t,rows):
        return SimpleNamespace(fields={c:SimpleNamespace(namespace=None) for c in fields[t]},
                   records=[dict(data=dict(zip(fields[t],row))) for row in rows])
    data=dict(events=make("events",[("a",1),("b",1),("b",2)]),
              edits=make("edits",[("a",1,1),("a",1,2),("b",2,1)]))
    return config,data


def test_business_labels_no_scope_laundering_in_aggregations():
    cfg,tables=billing()
    edges=scoped_pairs(cfg,tables)
    assert len(edges)==1 and edges[0]["covered_keys"]==2 and edges[0]["repeated_keys"]==1
    roles=scope_guard({"events":{},"edits":{}},edges)
    good="""WITH latest AS (SELECT carrier, entry, MAX(rev) AS latest FROM edits GROUP BY 1,2)
        SELECT e.fleet,COUNT(*) FROM events e LEFT JOIN latest l
          ON e.rid=l.entry AND e.fleet=l.carrier GROUP BY 1"""
    validate_join_scope(good,roles)
    with pytest.raises(ValueError,match="identity_scope"):
        validate_join_scope(good.replace("e.rid=l.entry AND ",""),roles)
    bad="""WITH e AS (SELECT fleet,COUNT(*) AS n FROM events WHERE rid>1 GROUP BY 1),
          l AS (SELECT carrier,SUM(rev) AS s FROM edits GROUP BY 1)
          SELECT e.fleet,e.n,l.s FROM e JOIN l ON e.fleet=l.carrier"""
    with pytest.raises(ValueError,match="identity_scope"):
        validate_join_scope(bad,roles)
    assert all(not f.namespace for table in tables.values() for f in table.fields.values())


@pytest.mark.parametrize("change",["orphan","ambiguity","explicit","unique","other_label","no_fanout"])
def test_weak_candidate_or_declared_key_not_overwritten(change):
    cfg,tables=billing()
    if change=="orphan":tables["edits"].records[0]["data"]["entry"]=9
    if change=="ambiguity":cfg.sources["edits"].labels["rev"]="Card"
    if change=="explicit":tables["events"].fields["fleet"].namespace="declared"
    if change=="unique":tables["events"].records[1]["data"]["rid"]=8
    if change=="other_label":cfg.sources["events"].labels["fleet"]="Different"
    if change=="no_fanout":tables["edits"].records.pop(0)
    assert scoped_pairs(cfg,tables)==[]


@pytest.mark.parametrize("expr",["month(happened)","floor(month(happened)/3)+1","cast(strftime(happened,'%m') AS INTEGER)"])
def test_month_and_bad_boundary_are_not_quarter(expr):
    with pytest.raises(ValueError,match="calendar_grain"):
        calendar_contract("SELECT "+expr+" AS qtr FROM x",["qtr"],[(1,),(2,),(3,)],["qtr"],{"happened"})


@pytest.mark.parametrize("expr",["quarter(happened)","extract(quarter from happened)","date_part('quarter',happened)"])
def test_calendar_boundaries_and_non_calendar_requests(expr):
    assert number_quarters("按财政年度的财季汇总",["qtr"])==[]
    assert number_quarters("按季度生成汇总表",["group","quarter_no"])==["quarter_no"]
    with private_session() as db:
        db.execute("CREATE TABLE x AS SELECT * FROM (VALUES (DATE '2025-03-31'),(DATE '2025-04-01'),"
                   "(DATE '2025-06-30'),(DATE '2025-07-01'),(DATE '2025-12-31')) AS raw(happened)")
        stmt,_=guarded(db,"SELECT "+expr+" AS qtr FROM x ORDER BY happened",{"x":{"columns":{"happened":"DATE"}}})
        rows=db.execute(stmt).fetchall()
        assert rows==[(1,),(2,),(2,),(3,),(4,)]
        calendar_contract(stmt,["qtr"],rows,["qtr"],{"happened"})
        with pytest.raises(ValueError,match="calendar_grain"):
            calendar_contract(stmt,["qtr"],[(5,)],["qtr"],{"happened"})
