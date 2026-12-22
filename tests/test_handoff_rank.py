import json

import duckdb

from nexus.algorithms import analyst,observed_handoffs as flow


REQUEST=("Which worker had the fewest handoffs in the last 2 quarters, of those who handled "
         "at least one ticket? Give the worker code.\n## As of 2026-01-05")
STATEMENT="""CREATE TABLE pathway(worker_code TEXT,action_at DATE,inbound_ticket TEXT,
                               outbound_count INTEGER);
INSERT INTO pathway VALUES ('k','2025-08-25','Z',NULL), ('l','2025-08-25','X',NULL),
 ('m','2025-08-15','Y',NULL),('m','2025-08-25','T',NULL),('r','2025-12-10','X',NULL),
 ('m','2025-08-26',NULL,1),('r','2025-11-25',NULL,1),('r','2025-12-01',NULL,1),
 ('k','2025-07-04',NULL,1),('k','2026-01-05',NULL,1)"""


def test_null_flow_compared_to_measured_count_and_unique_actor():
    with duckdb.connect() as db:
        db.execute(STATEMENT)
        fields={name:kind for name,kind,*_ in db.execute("describe pathway").fetchall()}
        cat=dict(pathway=dict(description="Outbound events for each employee",columns=fields))
        p=flow.for_request(REQUEST,cat)
        assert p.received=="inbound_ticket" and p.months==6 and p.outgoing=="outbound_count"
        for different in (" Include inactive senders."," Count the recipient."," Fill in zero."):
            assert not flow.for_request(REQUEST+different,cat)
        def ask(_):
            return json.dumps(vars(p)),"stop","test"
        def read(sql):
            rows=db.execute(sql).fetchall()
            return rows,dict(rows=len(rows),sql=sql,shape=dict(status="ok" if rows else "no_rows",
                               column_count=1,rows=len(rows)))
        def run():
            return analyst.plan_and_read(REQUEST,cat,"",read,ask)
        rows,steps=run()
        assert rows==[("m",)] and steps[0]["scope_check"]["rows"]==2
        assert steps[0]["projection"]["observed_only"]
        db.execute("insert into pathway values ('l','2025-10-01',NULL,0)")
        assert run()[0] is None
        db.execute("insert into pathway values ('k','2025-10-01',NULL,0)")
        assert run()[0] is None
        db.execute("update pathway set outbound_count=1 where outbound_count=0")
        assert run()[0] is None
        db.execute("update pathway set outbound_count=0 where worker_code='m' and outbound_count=1")
        rows,steps=run()
        assert rows==[("m",)] and "scope_check" not in steps[0]


def test_volume_threshold_and_ranking_follow_the_new_question():
    with duckdb.connect() as db:
        db.execute(STATEMENT)
        fields={name:kind for name,kind,*_ in db.execute("describe pathway").fetchall()}
        cat=dict(pathway=dict(description="Outbound events for each employee",columns=fields))
        def ranked(q):
            p=flow.for_request(q,cat)
            return db.execute(p.compile(vars(p),cat)).fetchall()
        query=REQUEST.replace("fewest","most")
        assert ranked(query)==[("r",)]
        assert ranked(query.replace("at least one ticket","over 1 ticket"))==[("m",)]
        assert not flow.for_request(query.replace("last","last completed"),cat)
        assert not flow.for_request(query.replace("handoffs","incoming handoffs including zero"),cat)
        assert not flow.for_request(query.replace("handoffs","average handoffs per case"),cat)
