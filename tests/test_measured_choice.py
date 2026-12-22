import duckdb
import pytest

from nexus.algorithms import intent_index,periodic_investment as fund,rank_probe
from nexus.algorithms.analyst import plan_and_read


def test_regularity_contributions_not_total_value():
    with duckdb.connect() as db:
        db.execute('create table quotes(ticker text,day date,price double)')
        db.execute("""INSERT INTO quotes VALUES
                    ('X','2025-01-02',12),('X','2025-01-30',6),('X','2025-02-06',12),('X','2025-04-26',24),
                    ('Y','2025-01-05',3),('Y','2025-02-02',4),('Y','2025-03-03',6),('Y','2025-04-04',10)""")
        query=fund.schedule_sql("quotes","ticker","day","price")
        rows=db.execute("SELECT instrument_id,month_start,contributions,missing_months, "
                        "month_end_return,month_start_return FROM ("+query+")").fetchall()
        assert len(rows)==7
        for key,start,n,missing,end,begin in rows:
            points=db.execute("select day,price from quotes where ticker=? and day>=?",[key,start]).fetchall()
            expected=fund.contributions(points)
            assert end==pytest.approx(float(expected["total_return"]))
            assert begin==pytest.approx(float(fund.contributions(points,opening=True)["total_return"]))
            assert n==expected["months"]
            if key=="X" and start.month==1:
                assert (n,missing)==(3,1) and end==pytest.approx(4/3)
    assert fund.contributions([("2025-03-03",0)]) is None
    assert fund.contributions([("2025-03-03",3),("2025-03-03",3)]) is None


def test_rank_ambiguity_is_diagnosed_by_a_read_not_by_id():
    with duckdb.connect() as db:
        db.execute("create table activity(person_id varchar,transfer_count integer)")
        sql="select person_id from activity order by transfer_count,person_id limit 1"
        db.execute("insert into activity values ('Z',0),('a',0),('y',2),('b',4)")
        assert rank_probe.audit(db,{"activity":{}},sql)==dict(first_metric_tied=True,leading_value_is_zero=True,
                                                            unique_positive_extreme=True)
        db.execute("insert into activity values ('c',2)")
        assert not rank_probe.audit(db,{"activity":{}},sql)["unique_positive_extreme"]
        assert rank_probe.audit(db,{"sales":{}},sql) is None
        assert rank_probe.audit(db,{"activity":{}},sql.replace('1','2')) is None
        db.execute("delete from activity where person_id='a'")
        assert rank_probe.audit(db,{"activity":{}},sql) is None


def test_repeated_role_does_not_restrict_and_exclusions_are_retained():
    role=dict(columns=dict.fromkeys(["lead_id","call_id","factor","disposition"],"text"))
    req="Which factors support qualification of our leads?"
    assert intent_index.focus(req,{"raw_calls":role})["tables"]==["raw_calls"]
    assert intent_index.focus(req,{"a":role,"b":role}) is None
    assert intent_index.focus(req+" Show email and transcript.",{"a":role}) is None
    assert intent_index.focus("Join the leads to prior qualification actions.",{"a":role}) is None
