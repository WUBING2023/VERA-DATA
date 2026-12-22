"""The host sets grants. Natural-language users do not need to name an engine or enter SQL."""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest

from nexus.__main__ import main
from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace
from nexus.harness.ordinary import _plan
from nexus.harness.rulebook import propose
from nexus.harness.workspace_cli import setup, interactive_review, rule_status, cleaned_copy


def create(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE 消费 (记录号 INTEGER PRIMARY KEY, 门店 TEXT, 类型 TEXT, 金额 TEXT, 备注 TEXT);
            INSERT INTO 消费 VALUES (9007199254740995,'W','S','USD 8.10','not granted'),
                (9007199254740997,'E','S','USD 21.00','do not export');
            CREATE TABLE 标准 (地点 TEXT,原名 TEXT,业务分类 TEXT);
            INSERT INTO 标准 VALUES ('W','S','退货'), ('E','S','收款');
        """)


def test_discover_without_column_mapping_or_namespaces(tmp_path):
    raw=tmp_path/"input.db"
    create(raw)
    cfg=tmp_path/"workspace.json"
    answers=iter(["Team","planning","input.db","2","1,2,3,4","3,4","",
                  "input.db","1","1,2,3","","","","3?1","","YES","YES"])
    logs=[]
    setup(cfg,lambda q:next(answers),logs.append)
    team=LocalWorkspace.model_validate_json(cfg.read_bytes())
    assert team.rulebook.standards[0].key is None
    outcome=propose(team,tmp_path,load_tables(team,tmp_path),[("table_1","field_3")])
    item,=outcome["rules"]
    assert item["state"]=="pending" and item["discovery"]["compatible"]==1
    assert item["rule"]["policy"]["partition"]=={"field_2":"field_1"}
    assert item["rule"]["policy"]["key"]=="field_2"
    assert item["rule"]["policy"]["value"]=="field_3"
    assert interactive_review(team,tmp_path,lambda q:"1",logs.append)["action"]=="approved"
    assert any("门店 W" in msg and "退货" in msg for msg in logs)
    assert not any("not granted" in msg for msg in logs)
    assert cleaned_copy(team,tmp_path,"table_1")["rows"][1]["field_3"]=="收款"


def test_setup_preview_approval_copy_and_revoke(tmp_path,capsys):
    raw=tmp_path/"billing.db"
    create(raw)
    before=raw.read_bytes()
    file=tmp_path/"workspace.json"
    # SQLite orders the table names in Unicode order (标准 then 消费).
    answers=iter(["Team","planning","billing.db","2","1,2,3,4","3,4","2=site",
                  "billing.db","1","1,2,3","","1=site","","3,6,7","2=5","","YES","YES"])
    result=setup(file,lambda q:next(answers),lambda v:None)
    assert result["tables"]=={"table_1":2,"table_2":2}
    cfg=LocalWorkspace.model_validate_json(file.read_bytes())
    assert set(cfg.sources["table_1"].columns)=={f"field_{i}" for i in range(1,5)}
    items=propose(cfg,tmp_path,load_tables(cfg,tmp_path),[("table_1","field_3"),("table_1","field_4")])
    assert all(x["state"]=="pending" for x in items["rules"])
    output=tmp_path/"cleaned.json"
    opts=["--config",str(file)]
    make=opts+["--clean-copy","table_1","--output",str(output)]
    assert main(make)==3 and not output.exists()
    assert interactive_review(cfg,tmp_path,lambda q:"",lambda m:None)["action"]=="no_changes"
    assert interactive_review(cfg,tmp_path,lambda q:"1,2",lambda m:None)["action"]=="approved"
    assert main(opts+["--rules"])==0 and main(make)==0
    data=json.loads(output.read_bytes())
    assert data["rows"][0]=={"field_1":"9007199254740995","field_2":"W","field_3":"退货","field_4":"8.10"}
    assert data["rows"][1]["field_3"]=="收款" and data["source_writes"]==0
    assert "not granted" not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(make)
    assert raw.read_bytes()==before
    with closing(sqlite3.connect(raw)) as db,db:
        db.execute("INSERT INTO 消费 VALUES(9007199254740999,'W','S','USD 21.54','x')")
    fresh=propose(cfg,tmp_path,load_tables(cfg,tmp_path),[("table_1","field_4")])["rules"][0]
    assert fresh["state"]=="approved" and fresh["active_id"]!=fresh["id"]
    assert main(opts+["--revoke-rules",fresh["active_id"]])==0
    assert not any(x["field"]=="field_4" and x["state"]=="active" for x in rule_status(cfg,tmp_path))
    with pytest.raises(ValueError):
        setup(file)


def test_setup_requires_explicit_local_grant(tmp_path):
    create(tmp_path/"a.db")
    answers=iter(["unit","study","a.db","1","1,2","","","","NO"])
    with pytest.raises(ValueError):
        setup(tmp_path/"workspace.json",lambda q:next(answers),lambda v:None)
    assert not (tmp_path/"workspace.json").exists()


def test_postgres_grant_before_query(tmp_path,monkeypatch):
    monkeypatch.delenv("NEXUS_PG_TEST",raising=False)
    from nexus.sources import SourceError
    base={"service":"TEST","table":"local_table","columns":{"price":None}}
    with pytest.raises(SourceError):
        load_tables(LocalWorkspace.model_validate({"sources":{"a":base}}),tmp_path)
    for extra in ({"file":"a.sqlite"},{"service":"postgres://fake:credential@localhost/x"},
                  {"labels":{"notgranted":"secret"}},{"service":"../test"}):
        with pytest.raises(ValueError):
            LocalWorkspace.model_validate({"sources":{"a":{**base,**extra}}})


def test_action_must_match_the_requested_contract():
    workspace=SimpleNamespace(max_steps=4,sources={"a":SimpleNamespace(primary=[]),"b":SimpleNamespace(primary=[])},writable={})
    data={k:SimpleNamespace(fields={}) for k in ("a","b")}
    plans=iter([{"action":"query","sources":["a","b"]},
                {"action":"query","sources":["a"]},
                {"action":"build","sources":["a"],"columns":["group","n"],"grain":["group"]}])
    ask=lambda messages:(json.dumps(next(plans)),"stop",1)
    assert _plan(workspace,data,"两张表统计",ask).action=="investigate"
    assert _plan(workspace,data,"生成月度分类结果，每类一行",ask).action=="build"


def test_wizard_rejects_connection_strings_and_partial_primary_keys(tmp_path,monkeypatch):
    from contextlib import nullcontext
    from nexus.harness import workspace_cli as ui
    for alias in ("@pg","@DB/pg_catalog","@DB/information_schema","@postgres://bad","@AH/a.b"):
        with pytest.raises(ValueError):
            ui._pg_fields(alias,lambda _:pytest.fail("invalid service"),print)
    rows=[("pay",1,"key_a","text",1,2),("pay",3,"amount","text",0,2)]
    pg=SimpleNamespace(execute=lambda *args:SimpleNamespace(fetchall=lambda:rows))
    monkeypatch.setattr(ui,"postgres_readonly",lambda alias:nullcontext(pg))
    choose=iter(["1","1,2","2","1=site"])
    source,editing=ui._table(tmp_path,"@TRADE/sales",lambda q:next(choose),lambda _:None)
    assert "file" not in source and source["service"]=="TRADE" and source["database_schema"]=="sales"
    assert not source["primary"] and editing==["amount"]
    choose=iter(["1","1,2","1",""])
    with pytest.raises(ValueError):
        ui._table(tmp_path,"@TRADE/sales",lambda q:next(choose),lambda _:None)
