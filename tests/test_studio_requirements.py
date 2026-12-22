"""The item on a neighbouring ticket is not an accessory on this ticket."""
from contextlib import closing
import json
import sqlite3

import pytest

from nexus.studio.catalog import open_local
from nexus.studio.session import Session
from nexus.studio.requirements import Checklist

REQUEST="只检查清单上有没有列出制度要求的设备附件"
PLAN=Checklist(documents="loans",lines="entries",catalogue="tools",item_name="label",
               policies="notes",clause="clause",scope="listed_items")


def source(root,clause="压缩泵必须同时包含软管和滤网。"):
    with closing(sqlite3.connect(root/"office.db")) as db,db:
        db.executescript("""
        CREATE TABLE loans(zone TEXT, slip TEXT, PRIMARY KEY(zone,slip));
        INSERT INTO loans VALUES ('一队','003'),('二队','003'),('二队','004');
        CREATE TABLE entries(seq INTEGER PRIMARY KEY,room TEXT,n TEXT,code TEXT);
        INSERT INTO entries VALUES (1,'一队','003','A'),(2,'二队','003','A'),(3,'一队','003','B'),
                                   (4,'二队','003','C'),(5,'一队','003','C'),(6,'一队','003','C');
        """)
    (root/"tools.csv").write_text("sku,label\nA,压缩泵\nB,软管\nC,滤网\n",encoding="utf8")
    (root/"notes.csv").write_text(f"key,clause\n1,{clause}\n2,压缩泵必须同时包含滤网或软管。\n",encoding="utf8")
    p=root/"workspace.json"
    s=dict(loans=dict(file="office.db",table="loans",columns=dict(zone="site",slip="ticket"),
                      primary=["zone","slip"]),
           entries=dict(file="office.db",table="entries",columns=dict(seq="line",room="site",n="ticket",code="tool"),
                        primary=["seq"]),
           tools=dict(file="tools.csv",columns=dict(sku="tool",label=None),primary=["sku"]),
           notes=dict(file="notes.csv",columns=dict(key="ref",clause=None),primary=["key"]))
    p.write_text(json.dumps(dict(organization="demo",purpose="check",sources=s)),encoding="utf8")
    return p


def test_checklist_works_with_scoped_keys_and_preview(tmp_path):
    p=source(tmp_path)
    s=Session(open_local(p,preview=1),agent=True)
    token=s.info()["snapshot"]
    result=s.ask(REQUEST,token,measurement=PLAN)
    assert result["status"]=="candidate" and result["truncated"] and result["total_rows"]==4
    assert result["rows"]==[["二队","003","1","1","A","B","缺少"]]
    assert result["checklist"]["checked_sets"]==2 and result["checklist"]["documents"]==3
    assert result["checklist"]["missing"]==1 and result["checklist"]["unresolved_clauses"]==1
    assert not result["checklist"]["automatic_approval"] and not result["published"]
    assert set(result["versions"])=={"loans","entries","tools","notes"}
    with pytest.raises(ValueError,match="invalid_sources"):
        s.ask(REQUEST,token,measurement=PLAN.model_copy(update=dict(policies="tools")))
    (tmp_path/"notes.csv").write_text("key,clause\n1,压缩泵必须同时包含软管。\n",encoding="utf8")
    with pytest.raises(ValueError,match="snapshot_changed"):
        s.ask(REQUEST,token,measurement=PLAN)


def test_checklist_unresolved_is_not_compliant(tmp_path):
    p=source(tmp_path,"压缩泵建议选配滤网。")
    s=Session(open_local(p,preview=4))
    result=s.ask(REQUEST,s.info()["snapshot"],measurement=PLAN)
    assert result["status"]=="review" and result["reason"]=="no_applicable_requirement"
    assert not result["rows"] and result["checklist"]["checked_sets"]==0
    schema=Session(open_local(p),agent=True)
    with pytest.raises(ValueError,match="row_table_denied"):
        schema.ask(REQUEST,schema.info()["snapshot"],measurement=PLAN)
