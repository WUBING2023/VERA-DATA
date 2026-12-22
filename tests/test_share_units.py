import json

import duckdb
import pytest
from sqlglot import parse_one

from nexus.algorithms import analyst,answer_grain,share_units


@pytest.mark.parametrize("request_text,expected",[
    ("按学校统计延期毕业的百分数。","percentage"),
    ("What percentage of the recorded deliveries had a delay?","percentage"),
    ("What fraction of buildings have lifts?","fraction"),
    ("给我占比，用零到一的小数","fraction"),
    ("只保留利用率达到 20% 的车间",None),
    ("Give the percentage point change in the group rate",None),
    ("找出增长百分比最高的那个月",None),
    ("按0到1的小数和百分数分别给出",None),
    ("Give the percentage as a fraction of one",None),
    ("不要用百分数表示",None),
    ("Compare the 90th percentile of late deliveries",None),
    ("Give the percentage, not the percentile",None)])
def test_scope_is_explicit(request_text,expected):
    assert share_units.requested(request_text)==expected


def check(sql,unit="percentage"):
    return share_units.conflict(parse_one(sql,read="duckdb"),unit)


@pytest.mark.parametrize("term",[
    "count(distinct winner)/nullif(count(distinct team),0)",
    "avg(case when accepted then 1.0 else 0 end)",
    "cast(sum(if(on_time,1,0)) as double) / count(*)",
    "count(*) filter(where status='accepted')*1.0/count(*)",
    "round(1.0*count_if(x>0)/nullif(count(*),0),4)"])
def test_detect_real_ratios_and_preserve_correct_scales(term):
    assert check("select "+term+" as pct from t")
    assert not check("select ("+term+")*100 as pct from t")
    assert not check("select "+term+" as rate from t","fraction")
    assert check("select 100.00*("+term+") as rate from t","fraction")


def test_whole_query_lineage_and_units():
    head=("with counts (n,d) as (select count(code),count(*) from t), "
          "rolled as (select n as num, d as den from counts) ")
    assert check(head+"select x.num * 1.0/nullif(x.den,0) as share from rolled x")
    assert not check(head+"select 100*x.num/nullif(x.den,0) as share from rolled x")
    assert not check(head+"select num,den from rolled order by num/den limit 1")
    assert not check("with unused as (select count(code)/count(*) as s from t) select pct from source")


@pytest.mark.parametrize("sql",[
    "select raw_pct from scores",
    "select avg(rate) from t",
    "select sum(amount)/sum(base) from t",
    "select count(*) as n from t group by k having count(a)/count(*)>0.15",
    "select 0.4 as pct from t",
    "select 100*count(k)/count(*),count(k)/count(*) from t",
    "select sum(case when returned then 30 else 0 end)/count(*) from t",
    "select count(approved)*0.5/count(*) from t"])
def test_ambiguous_inputs_and_filters_are_not_units(sql):
    assert not check(sql) and not check(sql,"fraction")


def test_small_percentages_are_not_fractions_and_no_rows_used_for_guard():
    with duckdb.connect() as db:
        db.execute("create table records as select if(i=0,1,null) as won from range(250) t(i)")
        raw="select count(won)/count(*) as pct from records"
        actual=raw.replace("count(won)","100.0*count(won)")
        assert db.execute(actual).fetchone()[0]==.4
        requests=[]
        executed=[]
        plans=iter((raw,actual))
        def ask(messages):
            requests.append(messages[-1]["content"])
            return json.dumps(dict(sql=next(plans))),"stop",str(len(requests))
        def run(sql):
            executed.append(sql)
            return db.execute(sql).fetchone()[0],dict(sql=sql,shape=dict(status="ok",rows=1,column_count=1))
        ans,trace=analyst.plan_and_read("What percentage of records have a non-null won value?",
            {"records":{"columns":{"won":"INTEGER"}}},"",run,ask,attempts=2,audit=False)
    assert ans==.4 and executed==[actual]
    assert trace[0]["shape"]["status"]=="expected_percentage"
    assert len(requests)==2 and "multiply by 100" in requests[1]
    assert "250" not in requests[1] and "0.004" not in requests[1]
