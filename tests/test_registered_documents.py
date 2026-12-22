"""An approved document number plus its allocator can prove the requested grain."""
from contextlib import closing
from types import SimpleNamespace
import json
import sqlite3
import pytest
from nexus.harness.local import LocalWorkspace,_local_scope
from nexus.harness.databases import load_tables
from nexus.harness.scoped_groups import local_numbers,inspect_groups
from nexus.harness.local_sql import private_session,materialize,guarded,_run
from nexus.harness.ordinary import run


def sample(folder):
    with closing(sqlite3.connect(folder/"journal.db")) as sqlite:
        sqlite.executescript("""
          CREATE TABLE documents(origin TEXT,id TEXT,region TEXT,d TEXT,PRIMARY KEY(origin,id));
          INSERT INTO documents VALUES ('Y','007','N','2024-11-01'), ('X','007','N','2024-11-13'),
          ('Z','007','N','2024-11-22'), ('X','001','N','2024-11-22'), ('W','007','N','2024-12-01'),
          ('Z','001','S','2024-11-29'), ('V','007','S','2024-11-01');
        """)
    ws=LocalWorkspace.model_validate(dict(sources={
        "docs":dict(file="journal.db",table="documents",columns=dict.fromkeys(["origin","id","region","d"]),
            primary=["origin","id"],label="采购单",
            labels={"origin":"营业部","id":"采购单编号","region":"大区","d":"归档日"})},max_steps=6))
    return ws,load_tables(ws,folder)


TEXT="按归档月份和大区汇总采购单数。月份按年和月返回，按月份和大区排序。"
BAD=("WITH x AS (SELECT origin AS loc,id AS num,region,d FROM docs) "
     "SELECT STRFTIME(CAST(d AS DATE),'%Y-%m') AS mon,region,COUNT(DISTINCT num) AS n "
     "FROM x GROUP BY 1,2 ORDER BY 1,2")
GOOD=BAD.replace("DISTINCT num","DISTINCT (loc,num)")


@pytest.mark.parametrize("emitted,code,count",[
  ("采购单","采购单编号","把采购单数量分月列出"),
  ("发票","发票号","社区共开了多少张发票"),
  ("工单","工单号","工单数按天汇总"),
  ("Invoice","Invoice number","Count invoices by town.")])
def test_issuer_is_not_required_in_the_user_question(tmp_path,emitted,code,count):
    ws,t=sample(tmp_path)
    ws.sources["docs"].label=emitted
    ws.sources["docs"].labels["id"]=code
    assert local_numbers(ws,t,{"docs":"dbview"},count)==[dict(table="dbview",scope="origin",number="id")]


@pytest.mark.parametrize("label,serial,owner,text",[
    ("采购单","采购单编号","营业部","统计不同采购单编号的数量，包括本月采购单数"),
    ("采购单","采购单编号","营业部","按原始编号合并同号采购单数，不区分营业部"),
    ("采购单","采购单编号","营业部","按日统计结算单数量"),
    ("采购单","供应商编号","营业部",TEXT),
    ("采购单","采购单编号","业务日期",TEXT),
    ("采购单","采购单编号","",TEXT),
    ("采购","采购编号","营业部","采购数"),
    ("","采购单编号","营业部",TEXT),
    ("采购单","采购单编号","营业部","登记用户数、金额和税率"),
])
def test_do_not_treat_every_repeated_token_as_a_document(tmp_path,label,serial,owner,text):
    cfg,t=sample(tmp_path)
    cfg.sources["docs"].label=label or None
    cfg.sources["docs"].labels={"origin":owner,"id":serial}
    assert local_numbers(cfg,t,{"docs":"docs"},text)==[]


@pytest.mark.parametrize("sql,expected",[(BAD,1),(GOOD,None),
    (BAD.replace("FROM x GROUP","FROM x WHERE loc='X' GROUP"),0),
    (BAD.replace("DISTINCT num)","DISTINCT num) FILTER(WHERE loc='X')"),0),
    (BAD.replace("DISTINCT num)","DISTINCT CASE WHEN loc='Z' THEN num END)"),0),
    (BAD.replace("DISTINCT num)","DISTINCT CASE WHEN loc!='Y' THEN num ELSE NULL END)"),1),
    (BAD.replace("DISTINCT num)","DISTINCT CASE WHEN loc!='Y' THEN num END) FILTER(WHERE loc!='Z')"),0),
    (BAD.replace("1,2 ORDER","STRFTIME(CAST(d AS DATE),'%Y-%m'),region ORDER"),1),
    (BAD.replace("1,2 ORDER","mon,region ORDER"),1)])
def test_measured_collisions_use_the_requested_calendar_group_and_where(tmp_path,sql,expected):
    ws,t=sample(tmp_path)
    with private_session() as db:
        catalog=materialize(db,t,[],ws)
        def probe(q):
            return _run(db,guarded(db,q,catalog,aggregate_only=True)[0])[1][0][0]
        result=inspect_groups(sql,local_numbers(ws,t,{"docs":"docs"},TEXT),probe,request=TEXT)
        if expected is None:assert result==[]
        else:assert result[-1]["conflicts"]==expected


def test_counterexample_reaches_the_ordinary_reader_with_no_raw_ids(tmp_path):
    ws,t=sample(tmp_path)
    proposals=iter([dict(action="query",sources=["docs"]),dict(sql=BAD),dict(sql=GOOD),dict(keep=True)])

    class Model:
        model=SimpleNamespace(model="test")
        receipts=[]
        prompts=[]

        def __call__(self,messages):
            self.prompts.append(json.dumps(messages,ensure_ascii=False))
            self.receipts.append({})
            return json.dumps(next(proposals)),"stop",len(self.receipts)
    client=Model()
    outcome=run(ws,tmp_path,t,_local_scope(ws),TEXT,client)
    assert outcome.value["rows"]==[("2024-11","N",4),("2024-11","S",2),("2024-12","N",1)]
    assert outcome.planning["execution"]["scope_failures"][0]["conflicts"]==1
    assert "local_number_aggregation" in client.prompts[2]
    assert "007" not in str(client.prompts) and outcome.planning["published"] is False
