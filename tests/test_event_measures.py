"""The same questions and safeguards apply outside medical research."""
import json
from types import SimpleNamespace

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.event_measures import prepare
from nexus.harness.event_windows import select
from nexus.harness.local import LocalWorkspace,_local_scope
from nexus.harness.ordinary import run
from nexus.harness.workspace_web import _safe_result


Q="每次发货后首 2 小时。全部网点汇总为一行，依次列出物流扫描条目总数、运单数、没有物流扫描条目的运单数。"


def make(tmp_path,more="",grant="shipment"):
    (tmp_path/"scans.csv").write_text("id,ref,t\nA,01,0\nB,01,3\nC,03,40\nD,03,120\nE,02,220\n"+more,encoding="utf8")
    (tmp_path/"ship.csv").write_text("id\n01\n02\n03\n04\n",encoding="utf8")
    return LocalWorkspace(sources={
        "ship":dict(file="ship.csv",primary=["id"],columns={"id":"shipment"},labels={"id":"运单编号"}),
        "scans":dict(file="scans.csv",primary=["ref"],columns={"ref":grant,"hits":None},labels={"hits":"物流扫描条目数"},
                     event_count=dict(event_id="id",output="hits",clock=dict(anchor="发货",offset_minutes="t",allowed_minutes=[120])))
    },max_steps=4)


def case(tmp_path,text=Q,**args):
    cfg=make(tmp_path,**args)
    ws,tables,proof=select(cfg,load_tables(cfg,tmp_path),text)
    return prepare(ws,tables,text,proof)


def test_count_roles_come_from_request_and_verified_catalogue(tmp_path):
    spec=case(tmp_path)
    assert spec.totals==(3,4,2) and spec.roles==("events","parents","parents_without_events")
    assert spec.matches([[3,4,2]],["a","b","c"],["scans","ship"])
    assert spec.matches([("3.0",4,2)],["a","b","c"],["ship","scans"])
    assert not spec.matches([(3,4,2)],["a","b","c"],["scans"])
    assert not spec.matches([(3,4,2),(3,4,2)],["a","b","c"],["ship","scans"])
    for row in [(4,3,2),(3,4),("NaN",4,2),(3,4,None),(4,4,2),(3,4,1),(True,4,2)]:
        assert not spec.matches([row],["a","b","c"],["ship","scans"])
    two=case(tmp_path,Q.replace("运单数、没有物流扫描条目的运单数","运单数"))
    assert two.totals==(3,4)


@pytest.mark.parametrize("other",[
    Q.replace("运单数、","客户数、"),Q.replace("运单数、","不同运单数、"),
    Q.replace("汇总为一行","每站一行"),Q.replace("运单数、","物流扫描条目总数、"),
    Q.replace("运单数、","运单数 orders、"),Q.replace("没有物流扫描条目的运单数","缺少签名的运单数"),
    "只统计状态已完成的运单。"+Q,
    Q.replace("全部网点","中心站"),
])
def test_no_headings_guessed_for_other_questions(tmp_path,other):
    assert case(tmp_path,other) is None


def test_missing_parent_and_unrelated_namespaces(tmp_path):
    assert case(tmp_path,grant="other") is None
    with pytest.raises(ValueError,match="event_window_parent_conflict"):
        case(tmp_path,more="F,06,4\n")


class Proposal:
    model=SimpleNamespace(model="local")
    def __init__(self):
        self.receipts=[]
        self.seen=[]
    def __call__(self,messages):
        self.seen.append(str(messages))
        self.receipts.append({})
        n=len(self.receipts)
        head="SELECT COALESCE(SUM(s.hits),0) AS actual_hits, COUNT(*) AS total_jobs, COUNT(*) FILTER(WHERE s.ref IS NULL) AS missing_jobs "
        sql=head+"FROM ship j LEFT JOIN scans s ON j.id=s.ref"
        replies=[dict(action="investigate",sources=["ship","scans"]),
                 dict(sql=sql.replace("SUM(s.hits)","COUNT(s.hits)")),dict(sql=sql),dict(keep=True)]
        return json.dumps(replies[n-1]),"stop",n


def test_bounded_retry_with_no_local_totals_in_feedback_and_localized_display(tmp_path):
    cfg=make(tmp_path)
    ask=Proposal()
    res=run(cfg,tmp_path,load_tables(cfg,tmp_path),_local_scope(cfg),Q,ask)
    assert res.status=="candidate" and res.value["rows"]==[(3,4,2)]
    assert "measurement_conflict" in ask.seen[2] and "ordered_counts_from_snapshots" not in ask.seen[2]
    assert res.value["lineage"]["event_measures"]==res.planning["event_measures"]
    assert res.value["checks"]["event_measures"]["roles"]==["events","parents","parents_without_events"]
    preview=lambda n:_safe_result(SimpleNamespace(spec=SimpleNamespace(preview_rows=n)),res,"test")
    assert preview(1)["display_columns"]==["物流扫描条目总数","运单数","没有物流扫描条目的运单数"]
    assert preview(1)["columns"]==["actual_hits","total_jobs","missing_jobs"]
    assert "display_columns" not in preview(0) and not preview(0)["columns"] and not preview(0)["rows"]


SUMMARY=("WITH matches AS (SELECT t.id, b.ref AS matched, b.hits AS v "
         "FROM ship t LEFT JOIN scans b ON b.ref=t.id), "
         "sums AS (SELECT COUNT(*) AS parents, COALESCE(SUM(v),0) AS n, "
         "COUNT(*) FILTER (WHERE matched IS NULL) AS absent FROM matches) "
         "SELECT z.n AS scanned, z.parents AS jobs, z.absent AS pending FROM sums z")


class Projected:
    model=SimpleNamespace(model="local")
    def __init__(self,sql):
        self.sql=sql
        self.receipts=[]
    def __call__(self,messages):
        n=len(self.receipts)
        self.receipts.append({})
        response=({"action":"investigate","sources":["ship","scans"]} if n==0 else
                  {"sql":self.sql} if n==1 else {"keep":True})
        return json.dumps(response),"stop",n+1


def test_direct_projection_proves_scalar_lineage_and_rechecks_original_counts(tmp_path):
    cfg=make(tmp_path)
    tables=load_tables(cfg,tmp_path)
    r=run(cfg,tmp_path,tables,_local_scope(cfg),Q,Projected(SUMMARY))
    assert r.status=="candidate" and r.value["rows"]==[(3,4,2)]
    assert r.value["checks"]["projected_event_total"]["basis"]=="direct_columns_of_single_aggregate"
    assert r.value["checks"]["event_measures"]["roles"]==["events","parents","parents_without_events"]
    assert set(r.value["sources"])=={"ship","scans"}
    # There is no exception to the ordinary contract without the source-side proof.
    less_specific=Q.split("，依次")[0]+"，只显示三个总数。"
    r=run(cfg,tmp_path,tables,_local_scope(cfg),less_specific,Projected(SUMMARY))
    assert r.status=="review" and not r.value


@pytest.mark.parametrize("old,new",[
    ("z.n AS scanned","3 AS scanned"),("z.n AS scanned","z.n+0 AS scanned"),
    ("z.parents AS jobs","z.absent AS jobs"),("SUM(v)","COUNT(v)"),("SUM(v)","SUM(DISTINCT v)"),
    ("b.hits AS v","b.hits+0 AS v"),("b.hits AS v","b.ref AS v"),
    ("b.ref AS matched","t.id AS matched"),("matched IS NULL","matched IS NOT NULL"),
    ("COUNT(*) AS parents","COUNT(*) OVER () AS parents"),
    ("COUNT(*) AS parents","COUNT(*)+0 AS parents"),
    ("FROM matches)","FROM matches GROUP BY id)"),("FROM matches)","FROM matches LIMIT 1)"),
    ("FROM matches)","FROM matches HAVING COUNT(*)>0)"),("sums z","sums z WHERE z.n>=0"),
    ("sums z","sums z LIMIT 1"),("sums z","sums z(parents,n,absent)"),
    ("LEFT JOIN","INNER JOIN"),("sums z","sums z CROSS JOIN matches"),
])
def test_one_row_alone_and_equal_values_do_not_prove_direct_projection(tmp_path,old,new):
    cfg=make(tmp_path)
    ws,data,window=select(cfg,load_tables(cfg,tmp_path),Q)
    proof=prepare(ws,data,Q,window)
    assert old in SUMMARY and proof.projected_total(SUMMARY,ws)
    assert not proof.projected_total(SUMMARY.replace(old,new),ws)


@pytest.mark.parametrize("join",["CROSS JOIN scans b", "LEFT JOIN scans b ON 1=1",
                                  "LEFT JOIN scans b ON b.ref=t.id OR b.ref IS NULL"])
def test_projected_scalar_proof_never_waives_the_join_guard(tmp_path,join):
    cfg=make(tmp_path)
    altered=SUMMARY.replace("LEFT JOIN scans b ON b.ref=t.id",join)
    result=run(cfg,tmp_path,load_tables(cfg,tmp_path),_local_scope(cfg),Q,Projected(altered))
    assert result.status=="review" and not result.value
    assert result.planning["execution"]["scope_failures"]
