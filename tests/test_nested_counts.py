"""Generic regressions for totals and whole-group exclusions across multiple child records."""
import json
from types import SimpleNamespace

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.nested_counts import single_total,reducing_total,group_evidence,whole_absence
from nexus.harness.ordinary import run


def sample(tmp_path):
    (tmp_path/"route.csv").write_text(
        "round_no,operator_id,stop_id\n101,A,a1\n101,A,a2\n102,B,b1\n103,A,c1\n103,A,c2\n104,B,d1\n",
        encoding="utf8")
    (tmp_path/"badge.csv").write_text(
        "location,swipe\na1,r1\na1,r2\nd1,r3\n",encoding="utf8")
    cfg=LocalWorkspace.model_validate(dict(max_steps=6,sources={
        "tour":dict(file="route.csv",columns={"round_no":"trip","operator_id":"person","stop_id":"stop"},
                    primary=["stop_id"],labels={"round_no":"班次编号","operator_id":"职员编号","stop_id":"停靠点编号"}),
        "logbook":dict(file="badge.csv",columns={"location":"stop","checks":None},primary=["location"],
                       event_count=dict(event_id="swipe",output="checks"),labels={"checks":"打卡记录数"})}))
    return cfg,load_tables(cfg,tmp_path)


class Ask:
    model=SimpleNamespace(model="local-test")
    def __init__(self,*steps):
        self.steps=iter(steps)
        self.receipts,self.prompts=[],[]
    def __call__(self,prompt):
        self.prompts.append(json.dumps(prompt,ensure_ascii=False))
        self.receipts.append({})
        return json.dumps(next(self.steps)),"stop",len(self.receipts)


PLAN=dict(action="build",sources=["tour","logbook"],columns=["runs","points"],grain=[],required=["runs","points"])
ALL="整个班次所有停靠点都没有任何打卡记录的班次，合计一行，统计班次数 runs、停靠点次数 points。"
WRONG=("SELECT COUNT(DISTINCT t.round_no) AS runs, COUNT(*) AS points FROM tour t "
       "LEFT JOIN logbook l ON t.stop_id=l.location WHERE l.location IS NULL")
RIGHT=("WITH g AS (SELECT t.round_no,COUNT(*) AS n FROM tour t LEFT JOIN logbook l "
       "ON t.stop_id=l.location GROUP BY t.round_no HAVING COUNT(l.location)=0) "
       "SELECT COUNT(*) AS runs,COALESCE(SUM(n),0) AS points FROM g")


@pytest.mark.parametrize("text", ["每个班次一行，统计次数","只输出一行最高的明细","top 1 row","按车队分组，仅输出一行总计",
                                  "统计每家商户的交易次数，每家只输出一行","return one row per member with totals"])
def test_no_missing_key_exception_for_grouped_or_detail_requests(text):
    assert not single_total(text)


@pytest.mark.parametrize("sql",["select * from t limit 1","select 1,count(*) from t",
    "select count(*) from t group by k","select sum(x) over () from t",
    "select sum(x) from (select x from t limit 1)","select (select count(*) from t) as n"])
def test_truncation_and_single_row_details_are_not_totals(sql):
    assert not reducing_total(sql)


def test_counterexample_prevents_partial_absence_and_keeps_no_data_local(tmp_path):
    cfg,tables=sample(tmp_path)
    proof=whole_absence(cfg,tables,ALL)
    assert proof=={"expected":{"runs":2,"points":3},"mixed":True}
    evidence=group_evidence(tables,{"tour":"tour","logbook":"logbook"},ALL)
    assert {"source":"tour","repeated":"round_no","varies_within_group":["stop_id"]} in evidence
    ask=Ask(PLAN,dict(sql=WRONG),dict(sql=RIGHT),dict(keep=True))
    answer=run(cfg,tmp_path,tables,_local_scope(cfg),ALL,ask)
    assert answer.status=="candidate" and answer.value["rows"]==[(2,3)]
    assert answer.value["checks"]["grain"]=={"groups":1,"repeated":0,"rows":1,"basis":"single_total"}
    assert answer.value["checks"]["whole_group_absence"]["mixed_membership"]
    assert answer.planning["execution"]["attempts"][0]["shape"]["status"]=="measurement_conflict"
    assert "whole_group_absence" in ask.prompts[2]
    assert all("expected" not in m and "r1" not in m and "a1" not in m for m in ask.prompts)
    assert whole_absence(cfg,tables,ALL.replace("都没有","有一次没有")) is None
    assert whole_absence(cfg,tables,ALL.replace("打卡","报销")) is None


def test_no_accepted_candidate_for_wrong_absence_or_implicit_singleton(tmp_path):
    cfg,tables=sample(tmp_path)
    bad=Ask(PLAN,dict(sql=WRONG),dict(abstain=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),ALL,bad)
    assert result.value is None and result.reason=="measurement_conflict"
    other=run(cfg,tmp_path,tables,_local_scope(cfg),"统计班次，每个班次一行",Ask(PLAN))
    assert other.value is None and other.reason=="target_contract_required"


def membership_scope(root,description="读者全局编号"):
    path=root/"library.csv"
    if not path.exists():
        path.write_text("rec,library,reader\n1,n,a\n2,n,a\n3,s,a\n4,n,b\n5,s,c\n6,w,a\n7,e,c\n",encoding="utf8")
    workspace=LocalWorkspace.model_validate(dict(max_steps=6,sources={
        "loans":dict(file=path.name,columns=dict(rec="record",library="library",reader="reader"),
                     primary=["rec"],labels=dict(reader=description,library="分馆编号"))}))
    return workspace,load_tables(workspace,root)


QUESTION="跨分馆核对至少出现在两家分馆的读者，统计去重人数和各馆分别去重人数之和，合计一行。"
QUERY=dict(action="query",sources=["loans"])


def test_global_identifier_counts_distinct_memberships_not_observations(tmp_path):
    cfg,data=membership_scope(tmp_path)
    sql=("SELECT count(*) AS individuals,sum(dimension_count) AS registrations "
         "FROM nx_membership_counts WHERE dimension_count>=2")
    ask=Ask(QUERY,dict(sql=sql),dict(keep=True))
    result=run(cfg,tmp_path,data,_local_scope(cfg),QUESTION,ask)
    assert result.status=="candidate" and result.value["rows"]==[(2,5)]
    assert result.value["lineage"]["source_tables"]==["loans"]
    proof=result.value["lineage"]["views"]["nx_membership_counts"]
    assert (proof["group_by"],proof["distinct"],proof["verified"])==("reader","library","independent_sets")
    assert result.planning["execution"]["membership_projection"]["used"] is True
    assert all("library.csv" not in msg for msg in ask.prompts)
    ask=Ask(QUERY,dict(sql="SELECT count(*) AS records FROM loans"),dict(abstain=True))
    other=run(cfg,tmp_path,data,_local_scope(cfg),QUESTION,ask)
    assert other.value is None and other.planning["execution"]["attempts"][0]["shape"]["status"]=="source_coverage"
    original=("WITH degrees AS (SELECT reader,COUNT(DISTINCT library) AS n FROM loans GROUP BY reader) "
              "SELECT COUNT(*) AS individuals,SUM(n) AS registrations FROM degrees WHERE n>=2")
    ask=Ask(QUERY,dict(sql=original),dict(keep=True))
    raw=run(cfg,tmp_path,data,_local_scope(cfg),QUESTION,ask)
    assert raw.status=="candidate" and raw.value["rows"]==[(2,5)]
    assert "nx_membership_counts" not in raw.value["lineage"]["views"]
    assert raw.planning["execution"]["membership_projection"]["used"] is False


def test_never_infer_cross_location_identity_from_coverage_or_padded_codes(tmp_path):
    from nexus.harness.local_sql import private_session
    from nexus.harness.nested_counts import prepare_memberships, membership_read
    with private_session() as db:
        for title in ["读者编号","读者非全局编号","分馆内读者编号","待核实的全局编号"]:
            cfg,data=membership_scope(tmp_path,title)
            assert prepare_memberships(db,cfg,data,QUESTION) is None
        cfg,data=membership_scope(tmp_path)
        assert prepare_memberships(db,cfg,data,QUESTION+"只看昨天的数据") is None
        data["loans"].records[0]["data"]["reader"]=" "
        assert prepare_memberships(db,cfg,data,QUESTION) is None
    with pytest.raises(ValueError,match="identity_scope"):
        membership_read("SELECT COUNT(*) FROM nx_membership_counts JOIN loans ON 1=1",["nx_membership_counts","loans"])
    with pytest.raises(ValueError,match="identity_scope"):
        membership_read("SELECT dimension_count FROM nx_membership_counts",["nx_membership_counts"])
