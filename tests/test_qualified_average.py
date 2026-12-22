import json

import duckdb
import pytest

from nexus.algorithms import qualified_average as qa,analyst


REFERENCE="One participating staff member per job. Attributable time can be NULL. All items remain."
REQUEST=("Which technician had the shortest average processing time over the last two quarters "
         "among those processing at least 2 jobs? Output an identifier.\n## As of 2026-07-01")


def assembly(db):
    db.execute("""create table repairs(technician_key text,job_number integer,received_at timestamp,
                                    processing_minutes float);
      insert into repairs values ('a',1,'2026-01-01',5),('a',1,'2026-01-01',5),('a',2,'2026-02-01',NULL),
        ('b',3,'2026-03-02',6),('b',4,'2026-03-03',6),('b',5,'2026-04-01',6),('c',6,'2026-06-30',4),
        ('c',7,'2026-07-01',3),('c',8,'2025-12-31',5),('d',10,'2026-02-01',NULL),
        ('d',11,'2026-02-01',NULL)""")
    return {"repairs":dict(description=REFERENCE,columns={
        name:kind for name,kind,*_ in db.execute("describe repairs").fetchall()})}


def test_work_volume_and_attributable_time_change_independently():
    with duckdb.connect() as db:
        catalog=assembly(db)
        def run(q):
            contract=qa.for_request(q,catalog)
            assert contract
            return db.execute(contract.compile(vars(contract),catalog)).fetchall()
        assert run(REQUEST)==[("a",)]
        assert run(REQUEST.replace("at least","more than"))==[("b",)]
        assert run(REQUEST.replace("shortest","longest"))==[("b",)]
        assert run(REQUEST.replace("two quarters","four months"))==[("b",)]
        assert run(REQUEST.replace("2026-07-01","2026-07-02"))==[("c",)]
        db.execute("update repairs set processing_minutes=6 where technician_key='a' and job_number=1")
        assert sorted(run(REQUEST))==[("a",),("b",)]
        db.execute("insert into repairs values ('b',4,'2026-03-03',44)")
        assert not run(REQUEST)


def test_no_scope_or_policy_guessing_and_model_binding_is_audited():
    with duckdb.connect() as db:
        catalog=assembly(db)
        assert not qa.for_request(REQUEST.replace("2 jobs","2 closed jobs"),catalog)
        assert not qa.for_request(REQUEST.replace("average","weighted average"),catalog)
        assert not qa.for_request(REQUEST.replace(" at least"," in the east branch with at least"),catalog)
        assert not qa.for_request(REQUEST.replace("two quarters","4 fiscal quarters"),catalog)
        assert not qa.for_request(REQUEST.replace("2026-07-01","2026-02-30"),catalog)
        assert not qa.for_request(REQUEST.replace("Output an identifier","Also include names"),catalog)
        assert not qa.for_request(REQUEST,{"repairs":dict(catalog["repairs"],description="per shift")})
        assert not qa.for_request(REQUEST,{**catalog,"service":catalog["repairs"]})
        expected=qa.for_request(REQUEST,catalog)
        assert expected.months==6 and expected.quantity==2
        with pytest.raises(ValueError,match="cohort_bindings"):
            expected.bind(dict(vars(expected),quantity=1),REQUEST)
        log=[]
        def ask(msg):
            proposal=dict(vars(expected))
            if len(msg)==2:
                proposal["comparison"]=">"
            return json.dumps(proposal),"stop","sim"
        def read(sql):
            log.append(sql)
            return db.execute(sql).fetchall(),dict(shape=dict(status="ok",column_count=1,rows="one"))
        res,steps=analyst.plan_and_read(REQUEST,catalog,"",read,ask)
        assert res==[("a",)] and len(log)==1
        assert [x["shape"]["status"] for x in steps]==["cohort_bindings","ok"]
        assert steps[-1]["projection"]["qualified_average"]


def test_chinese_and_alternate_identifier_names():
    args=qa.parse("过去3个月，经手超过4张工单的经办人中，谁的平均处理时长最短？返回工号。\n基准日2026-10-01")
    assert args==dict(as_of="2026-10-01",months=3,quantity=4,comparison=">",direction="min")
