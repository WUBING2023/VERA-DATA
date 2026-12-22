"""Ordinary, non-medical tests for subject, transaction and membership grain."""
from types import SimpleNamespace
import json

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.ordinary import run
from nexus.harness.member_counts import claim, _level


class Script:
    model=SimpleNamespace(model="fixture")
    def __init__(self,*steps):
        self.steps=iter([dict(action="query",sources=["loans"]),*steps])
        self.receipts=[]
        self.prompts=[]
    def __call__(self,messages):
        self.receipts.append({})
        self.prompts.append(str(messages))
        return json.dumps(next(self.steps),ensure_ascii=False),"stop",len(self.receipts)


def library(directory):
    (directory/"book.csv").write_text("row_no,bank,subscriber,loan,shelf\n"
        "1,A,read06,42,F\n2,A,read06,42,S\n3,A,read08,55,S\n4,B,read06,64,Q\n"
        "5,A,read06,93,S\n6,C,read06,102,F\n7,C,read21,105,Q\n8,C,read21,112,S\n"
        "9,B,read08,117,F\n",encoding="utf8")
    cfg=LocalWorkspace(max_steps=6,sources={"loans":dict(file="book.csv",primary=["row_no"],
            columns=dict(row_no="record",bank="branch",subscriber="reader",loan="loan",shelf=None),
            labels=dict(subscriber="读者全局编号",bank="分馆编号",loan="借阅单编号"))})
    return cfg,load_tables(cfg,directory)


COUNT="按分馆统计筛选后的去重读者数 readers、借阅单数 loans_n 和记录数 items。"
CROSS="跨分馆，至少出现在三家分馆，统计去重人数 readers、各分馆分别去重后的人数之和 cards，合计一行。"


@pytest.mark.parametrize("term",["COUNT(*)","COUNT(loan)","COUNT(DISTINCT loan)","COUNT(DISTINCT person)"])
def test_global_subject_recomputed_after_actual_filter_preserves_other_values(tmp_path,term):
    cfg,tables=library(tmp_path)
    query=("WITH keep_rows AS (SELECT bank,subscriber AS person,loan FROM loans WHERE shelf<>'Q') "
           f"SELECT bank,{term} AS readers,COUNT(DISTINCT loan) AS loans_n,COUNT(*) AS items "
           "FROM keep_rows GROUP BY bank ORDER BY bank")
    ask=Script(dict(sql=query),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),COUNT,ask)
    assert result.status=="candidate" and result.value["rows"]==[("A",2,3,4),("B",1,1,1),("C",2,2,2)]
    evidence=result.value["checks"]["distinct_subjects"]
    assert evidence["checked_groups"]==3 and evidence["identity"]=="subscriber"
    if term=="COUNT(DISTINCT person)":
        assert evidence["different_groups"]==0 and "after" not in evidence
    else:
        assert evidence["different_groups"]==1 and evidence["after"]==result.value["lineage"]["sql_sha256"]
    assert not any("read06" in message for message in ask.prompts)


def test_never_invent_dropped_or_null_identity(tmp_path):
    cfg,tables=library(tmp_path)
    for broken in [False,True]:
        if broken:
            tables["loans"].records[0]["data"]["subscriber"]=None
            fields="bank,subscriber,loan"
        else:
            fields="bank,loan"
        sql=(f"WITH incoming AS (SELECT {fields} FROM loans) SELECT bank,COUNT(*) AS readers,"
             "COUNT(DISTINCT loan) AS loans_n,COUNT(*) AS items FROM incoming GROUP BY bank")
        ask=Script(dict(sql=sql),dict(abstain=True))
        result=run(cfg,tmp_path,tables,_local_scope(cfg),COUNT,ask)
        assert result.reason=="measurement_conflict" and result.value is None
        assert "subject_identity" in ask.prompts[2]
        assert "read06" not in ask.prompts[2]


def test_guard_requires_declared_role_and_user_measure_not_just_generated_name(tmp_path):
    cfg,tables=library(tmp_path)
    assert claim(COUNT,cfg,tables)==("loans","subscriber","readers")
    for req in ("按分馆统计去重借阅单数 readers。","查询读者的借阅次数 readers。",
                "按分馆统计去重人数。","按分馆统计去重人数之和 readers。"):
        assert claim(req,cfg,tables) is None
    cfg.sources["loans"].labels["subscriber"]="馆内编号"
    assert claim(COUNT,cfg,tables) is None
    cfg.sources["loans"].labels["subscriber"]="借阅卡全局编号"
    assert claim(CROSS,cfg,tables) is None
    cfg.sources["loans"].labels.update(subscriber="读者全局编号",loan="员工全局编号")
    assert claim(CROSS,cfg,tables) is None
    assert _level("至少两家或更多不同分馆","分馆")==2
    assert _level("至少十家分馆","分馆")==10
    assert _level("至少5家分馆","分馆")==5
    assert _level("跨分馆，至少两家出版社","分馆") is None
    assert _level("至少3家分馆，但是不超过5家","分馆") is None


@pytest.mark.parametrize("term,limit",[("COUNT(bank)",3),("COUNT(DISTINCT bank)",2)])
def test_incidence_count_corrected_from_new_proposal_only(tmp_path,term,limit):
    cfg,tables=library(tmp_path)
    wrong=(f"WITH degrees AS (SELECT subscriber,{term} AS n FROM loans GROUP BY subscriber) "
           f"SELECT COUNT(*) AS readers, SUM(n) AS cards FROM degrees WHERE n>={limit}")
    correct=("SELECT COUNT(*) AS readers, SUM(dimension_count) AS cards "
             "FROM nx_membership_counts WHERE dimension_count>=3")
    ask=Script(dict(sql=wrong),dict(sql=correct),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),CROSS,ask)
    assert result.status=="candidate" and result.value["rows"]==[(1,3)]
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="measurement_conflict"
    proof=result.value["checks"]["distinct_memberships"]
    assert proof["threshold"]==3 and proof["fields"]==["readers","cards"]
    assert "cross_site_distinct" in ask.prompts[2]
    assert all("read06" not in m and "expected" not in m for m in ask.prompts)
