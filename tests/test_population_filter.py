"""Positive qualifier carried through binding, guarded SQL, and verification."""
import json
from types import SimpleNamespace

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.ordinary import run
from nexus.harness.population_filter import covers, locate

ASK="在冷冻货架中，按货架汇总重量，合计多少？"
BOTH=dict(action="investigate",sources=["tally","layout"])
SQL="SELECT t.shelf,sum(CAST(t.kg AS INTEGER)) FROM tally t JOIN layout l ON t.shelf=l.id WHERE l.kind='冷冻' GROUP BY t.shelf"


@pytest.fixture()
def site(tmp_path):
    (tmp_path/"placed.csv").write_text("id,kind,cost\n1,冷冻,hidden\n2,冷藏,hidden\n3,冷冻,hidden\n",encoding="utf-8")
    (tmp_path/"weighed.csv").write_text("idx,shelf,kg\n1,1,4\n2,2,10\n3,1,4\n4,3,2\n",encoding="utf-8")
    cfg=LocalWorkspace.model_validate(dict(purpose="counts",sources={
        "layout":dict(file="placed.csv",columns={"id":"shelf","kind":None},primary=["id"],
                      labels={"id":"货架号","kind":"货架类型"}),
        "tally":dict(file="weighed.csv",primary=["idx"],columns={"idx":"pkg","shelf":"shelf","kg":None},
                     labels={"idx":"序号","shelf":"货架号","kg":"重量"})}))
    return cfg,load_tables(cfg,tmp_path)


def test_not_a_value_dump(site):
    cfg,tables=site
    b=dict(source="layout",field="kind",phrase="冷冻货架",value="冷冻")
    assert locate(ASK,cfg,tables)==b
    assert locate("只统计冷冻货架的重量",cfg,tables)==b
    assert locate("在冷藏货架中，统计重量",cfg,tables)["value"]=="冷藏"
    assert not locate(ASK,cfg.model_copy(update={"allow_row_tables":False}),tables)
    for question in ("在非冷冻货架中，合计多少？","在冷冻或冷藏货架中，统计重量","看看冷冻货架",
                     "在冷冻货架中，统计各类占全量的份额","只用称量台账，在冷冻货架中，合计多少？",
                     "在保温货架中，统计重量","在冷冻货架中，统计重量。在冷藏货架中，统计数量。"):
        assert locate(question,cfg,tables) is None
    assert not locate(ASK,cfg.model_copy(update={"sources":{**cfg.sources,"backup":cfg.sources["layout"]}}),
                      {**tables,"backup":tables["layout"]})


@pytest.mark.parametrize("sql",[
    SQL,
    "select count(*) from layout where '冷冻'=kind and id=1",
    "with s as (select id from layout x where x.kind='冷冻') select count(*) from s",
    "select count(*) from layout x join tally t on t.shelf=x.id and x.kind='冷冻'",
    "select avg(n) from (select l.id,sum(kg) n from layout l join tally t on t.shelf=l.id "
    "where (l.kind='冷冻') and t.kg>0 group by l.id) a",
])
def test_qualifier_reaches_aggregate(sql,site):
    assert covers(sql,locate(ASK,*site))


@pytest.mark.parametrize("sql",[
    "select count(*) from tally",
    "select count(*) from layout l where l.kind='冷藏'",
    "select count(*) from layout where kind='冷冻' or 1=1",
    "select count(*) from layout where not (kind='冷冻')",
    "select max(kind='冷冻') from layout",
    "select count(*) from layout where id='冷冻'",
    "with s as (select id from layout where kind='冷冻') select count(*) from tally",
    "select count(*) from tally where exists (select * from layout where kind='冷冻')",
    "select count(*) from tally t left join layout l on t.shelf=l.id and l.kind='冷冻'",
    "select count(*) from layout where kind='冷冻' union all select count(*) from tally",
    "select count(*) from layout x join tally y on x.id=y.shelf where y.kind='冷冻'",
])
def test_merely_mentioning_the_value_does_not_prove_coverage(sql,site):
    assert not covers(sql,locate(ASK,*site))


class Calls:
    model=SimpleNamespace(model="script")
    def __init__(self,*steps):
        self.steps=iter(steps)
        self.receipts=[]
        self.sent=[]
    def __call__(self,messages):
        self.sent.append(json.dumps(messages,ensure_ascii=False))
        self.receipts.append({})
        return json.dumps(next(self.steps)),"stop",len(self.receipts)


def test_missing_owner_then_missing_filter_corrected_and_rechecked(site,tmp_path):
    cfg,tables=site
    ask=Calls(dict(action="query",sources=["tally"]),BOTH,
              dict(sql=SQL.replace(" WHERE l.kind='冷冻'","")),dict(sql=SQL),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),ASK,ask)
    assert result.status=="candidate",result
    assert sorted(map(tuple,result.value["rows"]))==[("1",8),("3",2)]
    assert ask.receipts[0]["binding_error"]=="population_source_missing"
    proof=result.planning["execution"]
    assert proof["measurement_conflicts"][0]["check"]=="population_scope"
    assert proof["population_filter"]==result.value["checks"]["population_filter"]
    assert all("hidden" not in msg and "冷藏" not in msg for msg in ask.sent)


def test_no_release_when_revision_drops_condition(site,tmp_path):
    cfg,tables=site
    ask=Calls(BOTH,dict(sql=SQL.replace("'冷冻'","'冷藏'")),dict(abstain=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),ASK,ask)
    assert result.value is None
    assert result.reason=="population_filter_unverified"


def test_request_cannot_shed_the_filter_by_downgrading_to_legacy(site,tmp_path):
    cfg,tables=site
    ask=Calls(dict(action="query",sources=["tally"]),dict(action="legacy",sources=[]))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),ASK,ask,allow_legacy=True)
    assert result.reason=="population_filter_unverified" and not result.value
    assert len(ask.receipts)==2
