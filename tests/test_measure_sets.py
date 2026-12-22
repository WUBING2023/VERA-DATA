import json

import duckdb

from nexus.algorithms import analyst,measure_sets,temporal_series


def test_decayed_sum_cannot_decide_peak_of_constant_stream():
    with duckdb.connect() as db:
        db.execute("create table totals(store_code text,yr integer,load bigint);"
                   "insert into totals values ('North',2020,4),('North',2021,4),('North',2022,4),"
                   "('West',2020,3),('West',2022,5)")
        temporal_series.register(db)
        request="When is the maximum exponential moving average per store? alpha=0.5"
        bad="""with horizon as (select b.store_code,b.yr,sum(power(0.5,b.yr-a.yr)*a.load) score
                from totals b join totals a on a.store_code=b.store_code and a.yr<=b.yr
                group by b.store_code,b.yr)
                select store_code,arg_max(yr,score) from horizon group by store_code order by store_code"""
        good="""select store_code,nx_ema_peak(yr,load,0.5) from totals group by store_code order by store_code"""
        assert db.execute(bad).fetchall()[0]==("North",2022)
        assert measure_sets.check(request,bad,grouped_series=True)=="unseeded_decay"
        assert not measure_sets.check(request,bad)
        assert not measure_sets.check("top store by decayed total",bad,grouped_series=True)
        assert not measure_sets.check(request,good,grouped_series=True)
        assert not measure_sets.check(request,bad.replace(") score",")/sum(power(0.5,b.yr-a.yr)) score"),
                                      grouped_series=True)
        cat={"totals":{"columns":{"store_code":"VARCHAR","yr":"INT","load":"BIGINT"}}}
        run=[]
        def read(sql):
            run.append(sql)
            return db.execute(sql).fetchall(),dict(shape=dict(status="ok",column_count=2),sql=sql)
        def ask(messages):
            if len(messages)>2:
                assert "constant series" in messages[-1]["content"]
            return json.dumps(dict(sql=bad if len(messages)==2 else good)),"stop","local"
        res,h=analyst.plan_and_read(request,cat,"",read,ask,rules=temporal_series.HELP,audit=False)
        assert res==[("North",2020),("West",2022)]
        assert len(run)==1 and [x["shape"]["status"] for x in h]==["unseeded_decay","ok"]


def test_quota_is_not_the_measurement_sample():
    request="Lowest average processing time among staff processing at least 2 tickets?\n" \
            "Both first handlers and transfers qualify."
    wrong="""WITH eligible AS (select * from routing where processing_minutes is not null
                and transfer_count=0), distinct_cases as (select actor,count(distinct ticket_key) n
                from eligible group by actor having count(distinct ticket_key)>=2)
             select actor from distinct_cases order by actor"""
    assert measure_sets.check(request,wrong)=="measured_subset_as_workload"
    assert not measure_sets.check(request.replace("2 tickets","2 closed tickets"),wrong)
    assert not measure_sets.check(request.replace("Both","Only"),wrong)
    assert not measure_sets.check(request,wrong.replace("processing_minutes is not null\n"
                                                        "                and transfer_count=0","actor is not null"))
    assert not measure_sets.check(request,wrong.replace("is not null","is null").replace("and transfer_count=0",""))
    correct="""select actor from routing group by actor having count(distinct ticket_key)>=2
               and count(processing_minutes)>0 order by avg(processing_minutes) limit 1"""
    assert not measure_sets.check(request,correct)
    with duckdb.connect() as db:
        db.execute("create table routing(actor text,ticket_key int,transfer_count int,processing_minutes float);"
                   "insert into routing values ('south',1,0,2),('south',2,1,null),('north',2,1,null),"
                   "('north',3,0,20),('north',4,0,25)")
        assert db.execute(wrong).fetchall()==[("north",)]
        assert db.execute(correct).fetchall()==[("south",)]
