import json
import duckdb
import pytest

from nexus.algorithms import attribution, bound_repair as fix, rank_probe
from nexus.algorithms.analyst import plan_and_read


def schema(db,table):
    return {table:{"columns":{name:t for name,t,*_ in db.execute(f'describe {table}').fetchall()}}}


def run(db,table,request,sql):
    catalog=schema(db,table)
    def ask(msg):
        return json.dumps({"sql":sql} if len(msg)==2 else {"keep":True}),"stop",str(len(msg))
    def read(statement):
        result=db.execute(statement).fetchall()
        status="ok" if result else "no_rows"
        return result,dict(sql=statement,shape=dict(rows=len(result),status=status))
    return plan_and_read(request,catalog,"",read,ask,audit_rank=lambda s:rank_probe.audit(db,catalog,s),
                         term_inventory=attribution.purchase_terms(db,catalog,request))


def test_only_resolve_unique_physical_namespace():
    sql="with q as (select nx_note.msg from nx_note) select msg from q where msg='nx_note'"
    bound=fix.bind_prefix(sql,{"note":{}})
    assert "'nx_note'" in bound
    with duckdb.connect() as db:
        db.execute("create table note as select 'nx_note' as msg")
        assert db.execute(bound).fetchone()==("nx_note",)
    assert not fix.bind_prefix(sql,{"notes":{}})
    assert not fix.bind_prefix(sql,{"note":{},"nx_note":{}})
    assert not fix.bind_prefix("select a from schema.nx_note",{"note":{}})
    assert not fix.bind_prefix("with note as (select 42) select * from nx_note",{"note":{}})


def test_unique_described_item_keeps_actor_and_period_and_all_supported_words():
    query="Which NFC recording device I purchased in March?"
    sql="""with p as (select 'sea' buyer_id,date '2025-03-01' lo,date '2025-04-01' hi),
      choices as (select distinct e.item_id,e.label from orders e cross join p
        where trim(e.buyer_id)=p.buyer_id and e.ordered_at>=p.lo and e.ordered_at<p.hi
        and list_contains(e.item_terms,'nfc') and list_contains(e.item_terms,'recording')
        and list_contains(e.item_terms,'device'))
      select item_id as code from choices where (select count(*) from choices)=1"""
    with duckdb.connect() as db:
        db.execute("""create table orders(buyer_id text,ordered_at date,item_id text,label text,item_terms varchar[]);
          insert into orders values ('sea','2025-03-10','b','NFC cam',['nfc','cam']),
          ('river','2025-03-10','a','NFC pad',['nfc','pad']),
          ('sea','2025-04-01','a','NFC pad',['nfc','pad']),
          ('sea','2025-03-10','c','cam',['cam'])""")
        answer,hist=run(db,"orders",query,sql)
        assert answer==[("b",)]
        assert hist[0]["model_action"]["sql"]==sql and hist[0]["prior_check"]["status"]=="no_rows"
        assert db.execute(hist[0]["action"]["sql"]).fetchall()==answer
        for q in [query.replace("recording","red"),query.replace("NFC","nfc"),
                  query+" Must match the title exactly.",query+' Exclude model "X".']:
            assert run(db,"orders",q,sql)[0] is None
        alternate=sql.replace("and list_contains(e.item_terms,'device')","or list_contains(e.item_terms,'device')")
        assert run(db,"orders",query,alternate)[0] is None
        db.execute("insert into orders values ('sea','2025-03-17','z','NFC hub',['nfc','hub'])")
        assert run(db,"orders",query,sql)[0] is None


def test_sparse_ranking_and_explicit_zeros():
    q="Identify the agent with fewest transfers among those who handled more than 0 cases last quarter."
    sql="""with activity as (select agent_id, count(distinct received_case) as workload,
       coalesce(sum(outgoing),0) transfer_count from nx_logs where assigned_at >= '2026-01-01'
       group by agent_id having count(distinct received_case)>0)
       select agent_id from activity order by transfer_count,agent_id limit 1"""
    with duckdb.connect() as db:
        db.execute("""create table logs(agent_id text,received_case text,sent_case text,outgoing int,assigned_at date);
         insert into logs values ('z','3',null,null,'2026-02-01'),('a','1',null,null,'2026-02-01'),
         ('b','2',null,null,'2026-02-02'),('z',null,'3',1,'2026-02-03'),('a',null,'1',1,'2025-12-28')""")
        value,steps=run(db,"logs",q,sql)
        assert value==[("z",)] and steps[0]["applied_repairs"]==["catalog_prefix","observed_activity_only"]
        assert steps[0]["rank_probe"]["first_metric_tied"]
        explicit,h=run(db,"logs",q+" Include zero transfers, break ties by lowest ID.",sql)
        assert explicit==[("a",)] and h[0]["applied_repairs"]==["catalog_prefix"]
        db.execute("insert into logs values ('c','4',null,null,'2026-02-05'),('c',null,'4',1,'2026-02-08')")
        assert run(db,"logs",q,sql)[0] is None
