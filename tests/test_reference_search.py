"""No business outcome is encoded by the article-only projection."""
import json
import duckdb
import pytest

from nexus.algorithms import reference_search as refs
from nexus.algorithms.analyst import plan_and_read
from nexus.algorithms.sql_checks import checked_select

def role(db,table):
    return {table:dict(columns={c:t for c,t,*_ in db.execute("describe "+table).fetchall()})}


def execute(db,table,request,key,subject):
    def planner(msgs):
        plan=dict(table=table,subject_column=key,subject_value=subject,reference_column="article_id")
        return json.dumps(plan),"stop","synthetic"
    def reader(sql):
        checked_select(sql,"duckdb",[table])
        result=db.execute(sql).fetchall()
        return result,dict(sql=sql,shape=dict(status="ok" if result else "no_rows",
                                               column_count=1,rows="one" if len(result)==1 else "other"))
    return plan_and_read(request,role(db,table),"",reader,planner)


def test_target_scope_wins_over_line_frequency_and_document_number():
    with duckdb.connect() as db:
        db.execute("""create table concerns(quote_id text,article_id text,aspect text,scope_level text);
            insert into concerns values ('k90','z','cost','checkout'),('k90','a','quantity','configuration'),
            ('k90','a','quantity','configuration'),('k91','b','quantity','configuration')""")
        q="Review quote k90 for {} under our policies. Return only the reference of the applicable document."
        for order,item in [("setup and cost","a"),("total and configuration","z"),("quantity","a")]:
            output,record=execute(db,"concerns",q.format(order),"quote_id","k90")
            assert output==[(item,)] and len(record)==1
            assert record[0]['action']['sql'] and record[0]['projection']['verdict'] is False
            assert record[0]['selected']
        db.execute("insert into concerns values ('k90','y','cost','checkout')")
        assert execute(db,"concerns",q.format("cost"),"quote_id","k90")[0] is None
        for s in ("k91","k90' or 1=1 --","90"):
            assert execute(db,"concerns",q.format("quantity"),"quote_id",s)[0] is None


def test_unresolved_does_not_become_a_finding_when_asking_for_verified_only():
    with duckdb.connect() as db:
        db.execute("""create table screening(case_id text,message_id text,article_id text,review_priority int,
                         verified_exception bool,unresolved bool);
            insert into screening values ('f77','s','v',1,false,true),('f77','t','v',1,false,true),
                                         ('f88','p','a',1,true,false)""")
        text="查工单 f77 的违规条款，只返回制度编号"
        value,steps=execute(db,"screening",text,"case_id","f77")
        assert value==[("v",)] and steps[0]["projection"]["scope"]=="include_conditional"
        assert not steps[0]["projection"]["automatic_approval"]
        for phrase in (text+"，要已证实的",text+"，以及原因",text+"。另查 f88"):
            assert refs.for_request(phrase,role(db,"screening")) is None or (
                refs.for_request(phrase,role(db,"screening")).verified_only)
        strict=refs.for_request("For ticket f77, show only the ID of the verified policy article.",role(db,"screening"))
        assert strict is None or strict.verified_only
