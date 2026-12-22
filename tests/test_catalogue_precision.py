"""Independent triplets, role ambiguity, minimum disclosure and exact unit materialization."""
import json
from types import SimpleNamespace
import sqlite3
import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace,_local_scope
from nexus.harness.local_sql import _run,materialize,private_session
from nexus.harness.ordinary import run
from nexus.harness.role_evidence import catalogue_hypothesis


def read(tmp_path, *, allow=True, overlap=False):
    with sqlite3.connect(tmp_path/"books.sqlite") as conn:
        conn.executescript("""
            CREATE TABLE new(caption TEXT,catalogue TEXT,code TEXT);
            INSERT INTO new VALUES ('Styx','NW','X'),('Styx','NW','Y'),('𐀀Jet','SE','Z'),('Glow','SE','O'),
                                   ('Lamp','NW','B');
            CREATE TABLE old(ref TEXT,description TEXT,series TEXT);
            INSERT INTO old VALUES ('00001','glow','SE'),('00002','LAMP','NW'),('00003','STYX','NW');
        """)
        if overlap:
            conn.execute("UPDATE old SET ref=description")
    conn.close()
    cfg=LocalWorkspace.model_validate({"allow_row_tables":allow,"sources":{
        k:dict(file="books.sqlite",table=k,columns=dict.fromkeys(v)) for k,v in
        {"new":["caption","catalogue","code"],"old":["ref","description","series"]}.items()}})
    return cfg,load_tables(cfg,tmp_path)


PLAN={"action":"link","sources":["new","old"],
      "bindings":{"new":["code","caption","catalogue"],"old":["ref","description","series"]}}


class Script:
    model=SimpleNamespace(model="unit-test")
    def __init__(self,*values):
        self.values=iter(values)
        self.receipts=[]
        self.prompts=[]
    def __call__(self,messages):
        self.receipts.append({})
        self.prompts.append(json.dumps(messages))
        return json.dumps(next(self.values)),"stop",len(self.receipts)


def test_two_sided_permutation_including_category_needs_new_evidence(tmp_path):
    cfg,tables=read(tmp_path)
    bad={**PLAN,"bindings":{"new":["caption","catalogue","code"],"old":["ref","series","description"]}}
    ask=Script(bad,PLAN)
    value=run(cfg,tmp_path,tables,_local_scope(cfg),"按名称和类别对照这两个清单，给出对应的编号",ask)
    assert value.status=="candidate" and value.value==[{"left":"B","right":"00002"},{"left":"O","right":"00001"}]
    assert value.planning["empty_link_check"]["accepted"]
    assert value.planning["catalogue_hypothesis"]["shared_typed_names"]==3
    assert "role_hypothesis" in ask.prompts[0]
    assert all(k not in str(ask.prompts) for k in ["00001","00003","Glow","Styx","LAMP"])
    for revision in [{"action":"review","sources":[]},bad]:
        stopped=run(cfg,tmp_path,tables,_local_scope(cfg),"匹配两个目录",Script(bad,revision))
        assert stopped.status=="review" and stopped.value is None


def test_multiple_choices_do_not_produce_a_preferred_assignment(tmp_path):
    cfg,tables=read(tmp_path,overlap=True)
    assert not catalogue_hypothesis(tables,PLAN["bindings"],PLAN["sources"],cfg)


@pytest.mark.parametrize("allow,question",[(False,"匹配两份目录"),(True,"匹配目录，只要汇总")])
def test_aggregate_grant_projects_no_link_evidence(tmp_path,allow,question):
    cfg,tables=read(tmp_path,allow=allow)
    ask=Script(PLAN)
    result=run(cfg,tmp_path,tables,_local_scope(cfg),question,ask)
    assert result.status=="blocked"
    assert "role_hypothesis" not in str(ask.prompts) and "catalogue_hypothesis" not in result.planning


@pytest.mark.parametrize("unit,value,datatype,total",[
    ("kg","120","HUGEINT",127),("hr","-2","HUGEINT",5),
    ("min","120","HUGEINT",127),("minute","0","HUGEINT",7),
    ("kg","7.0","DECIMAL(38,8)","14.00000000"),
    ("kg","2.803","DECIMAL(38,8)","9.80300000"),
    ("CNY","1500","DECIMAL(38,8)","1507.00000000"),
    ("","500","DECIMAL(38,8)","507.00000000"),
    ("kg","9999999999999999","DECIMAL(38,8)","10000000000000006.00000000")
])
def test_typed_physical_reading_does_not_promise_future_precision(tmp_path,unit,value,datatype,total):
    with sqlite3.connect(tmp_path/"c.db") as conn:
        conn.execute("CREATE TABLE empty_box(obs TEXT)")
        conn.executemany("INSERT INTO empty_box VALUES(?)",[(value,),("7",),(None,)])
    conn.close()
    cfg=LocalWorkspace.model_validate({"sources":{"src":dict(file="c.db",table="empty_box",columns={"obs":None})}})
    tables=load_tables(cfg,tmp_path)
    with private_session() as db:
        schema=materialize(db,tables,[dict(source="src",field="obs",kind="decimal",unit=unit)],cfg)
        assert schema["src"]["columns"]["obs"]==datatype
        assert _run(db,"SELECT SUM(obs) AS total FROM src")[1][0][0]==total


def test_explicit_usability_respects_full_evidence_and_real_tradeoffs():
    from nexus.harness.role_evidence import order_by_availability
    def row(name,common,multiple):
        return dict(source=name,column="ref",common=common,multiple=multiple,keys=10)
    early=row("a",4,2)
    tradeoff=row("b",10,3)
    better=row("c",7,1)
    result=dict(candidates=[early,tradeoff,better],automatic_join=False)
    order_by_availability(result,"按语义推荐")
    assert result["candidates"]==[early,tradeoff,better] and "availability_order" not in result
    order_by_availability(result,"请将候选表按可用性排序")
    assert result["candidates"]==[tradeoff,better,early]
    assert result["availability_order"]["initial"][0]==["a","ref"]
    assert result["availability_order"]["reordered"] and not result["automatic_join"]
    order_by_availability(result,"rank by joinability")
    assert not result["availability_order"]["reordered"]
