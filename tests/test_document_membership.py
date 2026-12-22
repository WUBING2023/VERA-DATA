"""Line scope and document scope are different even in one authorized source."""
from copy import deepcopy
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace,_local_scope
from nexus.harness.ordinary import run
from nexus.harness import document_membership as documents
from nexus.harness.local_sql import private_session,materialize


ASK="按分站统计，有探头的领料单，整单所有项目的合计花费是多少？"
QUERY="select branch,sum(cost) as total from picks where nx_doc_has_1=1 group by branch order by branch"


@pytest.fixture()
def site(tmp_path):
    with closing(sqlite3.connect(tmp_path/"picks.db")) as db:
        db.execute("create table detail(branch text, ref text, row_index integer, cat text, cost integer, extra text)")
        db.executemany("insert into detail values(?,?,?,?,?,?)",
                       [("a","08",1,"探头",5,"private_item"),("a","08",2,"探头",5,"private_item"),
                        ("a","08",3,"衬板",2,"private_item"),("b","08",1,"密封塞",73,"private_item"),
                        ("b","08",2,"衬板",7,"private_item"),("a","8",1,"未提及物料",83,"private_item"),
                        ("b","02",1,"探头",3,"private_item"),("b","02",2,"密封塞",5,"private_item")])
        db.commit()
    spec=LocalWorkspace.model_validate(dict(purpose="review",sources={"picks":dict(
        file="picks.db",table="detail",primary=["branch","ref","row_index"],label="领料明细",
        columns={"branch":"site","ref":"order","row_index":"line","cat":None,"cost":None},
        labels={"branch":"分站","ref":"领料单号","row_index":"明细行号","cat":"材料种类","cost":"金额"})}))
    return spec,load_tables(spec,tmp_path)


def test_document_window_keeps_repeated_amounts_and_all_key_parts(site):
    cfg,tables=site
    records=deepcopy(tables["picks"].records)
    doc=documents.bind(cfg,tables,ASK)
    assert doc.parent==("branch","ref") and doc.expected=="has"
    with private_session() as db:
        materialize(db,tables,[],cfg,document=doc)
        assert db.execute(QUERY).fetchall()==[("a",12),("b",8)]
        assert db.execute("select count(*) from picks").fetchone()[0]==8
        db.execute("update picks set nx_doc_has_1=1 where cost=73")
        with pytest.raises(ValueError,match="document_scope_mismatch"):
            doc.validate(db)
    assert tables["picks"].records==records


@pytest.mark.parametrize("replacement",[
    "cat='探头'","nx_doc_has_1=0","nx_doc_has_1=1 or 1=1",
    "nx_doc_has_1=1 and cat='探头'","nx_doc_has_1=nx_doc_has_1",
    "ref in (select ref from picks where nx_doc_has_1=1)"])
def test_no_inverted_dropped_or_partial_predicate(site,replacement):
    doc=documents.bind(*site,ASK)
    assert not doc.covers(QUERY.replace("nx_doc_has_1=1",replacement),"picks")


@pytest.mark.parametrize(("terms","clause","wrong"),[
    ("探头或衬板","nx_doc_has_1=1 or nx_doc_has_2=1","nx_doc_has_1=1 and nx_doc_has_2=1"),
    ("探头与衬板","nx_doc_has_1>0 and nx_doc_has_2=1","nx_doc_has_1=1 or nx_doc_has_2=1"),
    ("探头但没有衬板","nx_doc_has_1=1 and nx_doc_has_2=0","nx_doc_has_2=1 and nx_doc_has_1=0"),
    ("探头","1=nx_doc_has_1","nx_doc_has_1=0")])
def test_connective_by_truth_table(site,terms,clause,wrong):
    doc=documents.bind(*site,ASK.replace("探头",terms))
    assert doc.covers(QUERY.replace("nx_doc_has_1=1",clause),"picks")
    assert not doc.covers(QUERY.replace("nx_doc_has_1=1",wrong),"picks")
    assert not doc.covers(QUERY.replace("sum(cost)","sum(distinct cost)"),"picks")


def test_ordinary_line_request_or_unknown_data_gives_no_projection(site):
    cfg,tables=site
    assert not documents.bind(cfg,tables,"只统计探头那几行，求分站总额。")
    assert not documents.bind(cfg,tables,ASK.replace("探头","轴承"))
    assert not documents.bind(cfg,tables,"上个月的"+ASK)
    assert not documents.bind(cfg.model_copy(update={"allow_row_tables":False}),tables,ASK)
    cfg.sources["picks"].labels["row_index"]="另一个对象编号"
    assert not documents.bind(cfg,tables,ASK)


def test_other_lines_are_not_whole_documents(site):
    ask="买了探头的领料单，除探头以外的物料金额合计。"
    doc=documents.bind(*site,ask)
    assert doc.expected=="other"
    assert not doc.covers(QUERY,"picks")
    correct=QUERY.replace("nx_doc_has_1=1","nx_doc_has_1=1 and cat <> '探头'")
    assert doc.covers(correct,"picks")
    assert not doc.covers(correct.replace("<>","="),"picks")
    assert not doc.covers(correct.replace("and","or"),"picks")
    assert not doc.covers(correct.replace("探头","衬板"),"picks")


def test_document_named_in_owner_statement(site):
    doc=documents.bind(*site,"只要出现探头或衬板，就算这张单的所有项目。领料单号按分站编。")
    assert doc and doc.expected=="either"


def test_scope_uses_catalog_roles_rather_than_one_filename(site):
    cfg,tables=site
    cfg.sources["picks"].labels.update(row_index="Line ID",ref="Invoice number",cat="Item type")
    assert not documents.bind(cfg,tables,"Count matching invoices")
    doc=documents.bind(cfg,tables,"For invoices containing 探头, sum all lines grouped by branch")
    assert doc.parent==("branch","ref") and doc.whole
    assert not doc.covers(QUERY.replace("nx_doc_has_1=1","nx_doc_has_1=0"),"picks")


class Calls:
    model=SimpleNamespace(model="script")
    def __init__(self,*steps):
        self.steps=iter(steps)
        self.receipts=[]
        self.prompts=[]
    def __call__(self,messages):
        self.prompts.append(json.dumps(messages,ensure_ascii=False))
        self.receipts.append({})
        return json.dumps(next(self.steps)),"stop",len(self.receipts)


def test_wrong_row_scope_fails_then_recovers_without_showing_cells(site,tmp_path):
    cfg,tables=site
    request=Calls(dict(action="query",sources=["picks"]),
                  dict(sql=QUERY.replace("nx_doc_has_1=1","cat='探头'")),dict(sql=QUERY),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),ASK,request)
    assert result.status=="candidate",result.reason
    assert list(map(tuple,result.value["rows"]))==[("a",12),("b",8)]
    assert result.value["checks"]["document_membership"]["method"]=="parent_sets_and_window"
    assert result.value["lineage"]["document_membership"]["document_key"]==["branch","ref"]
    assert result.planning["execution"]["measurement_conflicts"][0]["check"]=="document_membership"
    assert all("private_item" not in p and "未提及物料" not in p and "衬板" not in p for p in request.prompts)
    assert not result.planning["source_writes"] and not result.planning["published"]
