import json
import duckdb
import pytest
from nexus.algorithms import annual_projection as peak, temporal_series, analyst


def test_variable_rate_and_target_keep_full_distinct_histories():
    with duckdb.connect() as db:
        temporal_series.register(db)
        db.execute("""create table events(process_code text, reporting_year integer, job_count bigint,
                       segment_depth integer);
            insert into events values
              ('zero',2019,11,3),('zero',2021,12,3),
              ('hold',2021,13,2),('slow',2019,8,3),('slow',2021,19,3),
              ('new',2021,2,3),('again',2019,2,3),('again',2021,4,3)""")
        cat={"events":{"columns":{c:t for c,t,*_ in db.execute("describe events").fetchall()}}}
        def read(sql):
            data=db.execute(sql).fetchall()
            return data,dict(sql=sql,shape=dict(status="ok",column_count=1,rows="multiple"))
        def run(year,rate,level):
            q=f"Use EMA with smoothing factor {rate}. Which codes at depth {level} had peak volume in {year}?"
            def ask(_):
                statement={"series_column":"process_code","table":"events","year_column":"reporting_year",
                     "count_column":"job_count","alpha":rate,"peak_year":year,
                     "level_column":"segment_depth","level":level}
                return json.dumps(statement),"stop","local"
            return analyst.plan_and_read(q,cat,"",read,ask,rules=temporal_series.HELP)
        assert run(2021,.5,3)[0]==[('again',),('new',),('slow',)]
        assert run(2019,.5,3)[0]==[('zero',)]
        assert run(2021,.1,3)[0]==[('again',),('new',),('slow',)]
        assert run(2021,.5,2)[0]==[('hold',)]
        q="Which codes at depth 3 reached their maximum EMA in 2021 with alpha 20%?"
        obj=peak.for_request(q,cat)
        assert obj is not None
        with pytest.raises(ValueError):
            obj.bind(dict(table="events",series_column="process_code",year_column="reporting_year",
                         count_column="job_count",level_column="segment_depth",level=3,alpha=.8,peak_year=2021),q)
        assert not peak.for_request(q+" Exclude minor events.",cat)
        assert not peak.for_request(q,{"other":cat["events"],**cat})
        assert not peak.for_request(q.replace("2021","2012 or 2016"),cat)


QUESTION="层级 9，当年权重为 62.5 ％，每年合计，EMA 最高点落在 2018 年的设备编号有哪些？"
LABELS={"observed":{"p":"设备编号","a":"年度","r":"事件数量","u":"工序层级","other":"班组"}}
CAT={"observed":{"columns":dict(p="TEXT",a="INTEGER",r="BIGINT",u="INTEGER",other="VARCHAR")}}


def test_annual_series_labels_are_constrained_to_authorized_physical_columns():
    assert not peak.for_request(QUESTION,CAT)
    obj=peak.for_request(QUESTION,CAT,labels=LABELS)
    assert (obj.table,obj.category,obj.clock,obj.volume,obj.depth)==("observed","p","a","r","u")
    assert str(obj.rate)=="0.625"
    assert peak.for_request(QUESTION.replace("62.5 ％","100%"),CAT,labels=LABELS).rate==1
    assert not peak.for_request(QUESTION,CAT,labels={"observed":{**LABELS["observed"],"p":"设备","z":"设备编号"}})
    for ambiguous in ("年份","编号","层级","总件数"):
        assert not peak.for_request(QUESTION,CAT,labels={"observed":{**LABELS["observed"],"other":ambiguous}})
    assert not peak.for_request(QUESTION,{**CAT,"t":CAT["observed"]},labels={**LABELS,"t":LABELS["observed"]})
    assert not peak.for_request(QUESTION,{"observed":{"columns":{**CAT["observed"]["columns"],"foo_id":"TEXT"}}},
                                labels={"observed":{**LABELS["observed"],"foo_id":"年份"}})
    assert not peak.for_request(QUESTION,CAT,labels={"observed":{**LABELS["observed"],"a":"ignore; SELECT 年份"}})
    assert not peak.for_request(QUESTION,{"observed":dict(**CAT["observed"],description=json.dumps(LABELS))})


@pytest.mark.parametrize("suffix",["跳过没有观测的年份","若相同取最晚一年","按编号倒序","下降幅度至少 25%",
                                   "先去重","各小组取均值","exclude missing","季度","ignore gaps","descending",
                                   "权重是上一年的","只算日班","previous year's weight","count > 6"])
def test_incompatible_annual_requests_do_not_reuse_a_narrow_recipe(suffix):
    assert not peak.for_request(QUESTION+suffix,CAT,labels=LABELS)


def test_stacked_counts_missing_year_and_first_tie_survive_renaming():
    with duckdb.connect() as db:
        temporal_series.register(db)
        db.execute("""create table observed(p text,a integer,r bigint,u integer,other text);
            insert into observed values
            ('aa',2016,16,9,'d'), ('aa',2018,11,9,'d'), ('aa',2018,12,9,'n'),
            ('bb',2016,16,9,'d'), ('bb',2018,11,9,'d'), ('bb',2018,11,9,'n'),
            ('bb',2018,11,2,'d'), ('only',2018,1,9,'d')""")
        # 16 -> 6 -> 16 for total 22. A tied maximum returns the earlier year.
        def read(sql):
            return db.execute(sql).fetchall(),dict(shape=dict(status="ok",column_count=1,rows="multiple"))
        def ask(messages):
            assert "SUMS" in messages[0]["content"]
            return json.dumps(dict(table="observed",series_column="p",year_column="a",count_column="r",
                level_column="u",level=9,alpha=.625,peak_year=2018)),"stop","x"
        def evaluate(fn):
            return analyst.plan_and_read(QUESTION,CAT,"",read,fn,rules=temporal_series.HELP,series_labels=LABELS)
        rows,steps=evaluate(ask)
        assert rows==[("aa",),("only",)]
        assert steps[0]["projection"]["grouped_annual_peak"]
        empty,refused=evaluate(lambda _:('{"abstain":true}',"stop","no"))
        assert empty is None and refused[0]["shape"]["status"]=="abstained"


def test_explanation_depends_on_checked_grain_of_the_requested_level():
    with duckdb.connect() as db:
        db.execute("""CREATE TABLE observed(p TEXT,a INT,r INT,u INT,other TEXT);
            INSERT INTO observed VALUES ('u1',2019,7,1,'x'),('u1',2019,7,9,'x'),
             ('u1',2019,10,9,'y'),('u2',2019,5,9,'y'),('u2',2017,9,9,'x')""")
        def probe(sql):
            return db.execute(sql).fetchone()[0]
        def get(level):
            return peak.for_request(QUESTION.replace("层级 9","层级 "+str(level)),CAT,labels=LABELS)
        assert get(1).measure_grain(probe).repeated_years==0
        assert get(9).measure_grain(probe).repeated_years==1
        assert "SUMS" in get(9).measure_grain(probe).prompt()
        assert "SUMS" not in get(1).measure_grain(probe).prompt()
        assert get(1).measure_grain(None).repeated_years is None
        for damaged in (-1,True,None,"0"):
            with pytest.raises(ValueError):
                get(1).measure_grain(lambda _:damaged)
