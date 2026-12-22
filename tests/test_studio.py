"""Browser/API parity, permission boundaries, data changes and counterexamples."""
import csv
from decimal import Decimal
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from nexus.harness.local_sql import private_session, materialize
from nexus.studio.catalog import open_local, route, Link, _identity
from nexus.studio.cohorts import Cohort
from nexus.studio.example import create
from nexus.studio.files import project, Upload
from nexus.studio.metrics import Measure
from nexus.studio.server import Local, app_for
from nexus.studio.session import Session


def test_first_run(tmp_path):
    path=create(tmp_path/"offline")
    work=Session(open_local(path,preview=7),sample_rows=3)
    shape=work.info()
    assert shape["example"] and len(shape["tables"])==5 and len(shape["relations"])==4
    assert "门诊业务.sqlite" not in str(shape) and "placement" not in str(shape)
    assert all(k["state"]=="verified" and k["cardinality"]=="1:N" for k in shape["relations"])
    results=[work.ask(q,shape["snapshot"]) for q in shape["questions"]]
    assert len(results)==6 and all(item["status"]=="candidate" and not item["model_calls"] for item in results)
    assert not any(item["published"] or item["source_writes"] for item in results)
    counts=results[0]
    assert counts["verification"]["cells"]==12 and sum(int(row[1]) for row in counts["rows"])==720
    assert counts["methods"]==["plan_and_read"]
    cohort=results[1]
    assert cohort["rows"]==[["720","266","676"]] and cohort["verification"]["includes_zeros"]
    assert len(work.sample("visits",shape["snapshot"])["rows"])==3
    with pytest.raises(ValueError,match="agent_needed"):
        work.ask("按科室统计门诊登记条数，但排除周一",shape["snapshot"])
    with pytest.raises(FileExistsError):
        create(path.parent)


def test_schema_only_and_version(tmp_path):
    path=create(tmp_path/"schema")
    shape=Session(open_local(path),agent=True)
    info=shape.info()
    assert not info["questions"] and all("rows" not in t and "version" not in t for t in info["tables"])
    assert all(set(r)=={"child","parent","state","left","right"} and r["state"]=="declared" for r in info["relations"])
    with pytest.raises(ValueError,match="row_table_denied"):
        shape.ask("按科室统计门诊登记条数",info["snapshot"])
    with pytest.raises(ValueError,match="row_table_denied"):
        Session(open_local(path,preview=2),sample_rows=2,agent=True)
    reader=Session(open_local(path,preview=2),agent=True)
    baseline=reader.info()
    result=reader.ask("按科室统计门诊登记条数",baseline["snapshot"])
    assert result["truncated"] and len(result["rows"])==2 and result["verification"]["groups"]==6
    with pytest.raises(ValueError,match="row_table_denied"):
        reader.sample("visits",baseline["snapshot"])
    source=path.parent/"院区目录.csv"
    body=source.read_text("utf8").replace("东院区","一院区")
    source.write_text(body,encoding="utf8")
    assert reader.info()["snapshot"]!=baseline["snapshot"]
    with pytest.raises(ValueError,match="snapshot_changed"):
        reader.ask("按院区统计门诊登记条数",baseline["snapshot"])
    path.write_text(path.read_text("utf8")+"\n",encoding="utf8")
    with pytest.raises(ValueError,match="registration_changed"):
        reader.info()


def test_composite_and_time_constraints(tmp_path):
    from research.clinic_hours import prepare
    inputs=tmp_path/"hours"
    prepare(inputs,29)
    work=Session(open_local(inputs/"source.json",preview=4),agent=True)
    meta=work.info()
    assert "labresultoffset" not in str(meta)
    plan=Cohort(parent="visits",detail="tests")
    rows=[]
    for duration in [6,24]:
        result=work.ask(f"每次转入监护单元后首 {duration} 小时，全部机构汇总成一行，依次列出停留次数、没有检验条目的停留次数、检验条目总数。",
                        meta["snapshot"],measurement=plan)
        assert result["status"]=="candidate" and result["event_window"]["stop_minute"]==duration*60
        rows.append(list(map(int,result["rows"][0])))
    assert rows[0][0]==rows[1][0] and rows[0][1]>=rows[1][1] and rows[0][2]<rows[1][2]
    for wording in ["转入监护单元后首48小时","入院后首24小时","转入监护单元后首24小时及6小时"]:
        with pytest.raises(ValueError,match="event_window_"):
            work.ask(wording,meta["snapshot"],measurement=plan)
    with pytest.raises(ValueError,match="projected_events"):
        work.ask("检验总数",meta["snapshot"],measurement=Measure(base="tests"))


def test_agent_validates_grain_and_output(tmp_path):
    from research.studio_fieldtest import build,QUESTIONS
    from research.studio_oracle import expected
    path=build(tmp_path/"network",2546)
    gold,shape=expected(path)
    assert shape["partial_key_collisions"]>0 and shape["by_seq_matches"]>shape["by_complete_key_matches"]
    api=Session(open_local(path,preview=10),agent=True)
    info=api.info()
    def ask(idx,**plan):
        return api.ask(QUESTIONS[idx],info["snapshot"],measurement=Measure(**plan))
    result=ask(0,base="tickets",by=["team.section","district.label"])
    assert result["display_columns"]==["运行片区名称","记录数"]
    assert result["adjustments"][0]["before"]==["team.section","district.label"]
    assert {x:int(y) for x,y in result["rows"]}==dict(gold[0])
    totals=ask(1,base="dispatch",field="dispatch.actual",function="sum",
               by=["team.section"],filters=[dict(field="dispatch.decision",op="eq",value="已复核")])
    assert {x:Decimal(y) for x,y in totals["rows"]}==dict(gold[1])
    assert totals["verification"]["paths"][0]["alternatives"]==2
    assert "tickets" not in totals["inputs"]
    pop=api.ask(QUESTIONS[2],info["snapshot"],measurement=Cohort(parent="tickets",detail="dispatch"))
    assert list(map(int,pop["rows"][0]))==list(gold[2][0])
    with pytest.raises(ValueError,match="unverified_dimension"):
        ask(0,base="tickets",by=["tickets.billed"])
    d=path.parent/"片区.csv"
    src=list(csv.reader(d.read_text("utf8").splitlines()))
    src[2][1]=src[1][1]
    with d.open("w",encoding="utf8",newline="") as fp:csv.writer(fp).writerows(src)
    info=api.info()
    with pytest.raises(ValueError,match="display_collision"):
        ask(0,base="tickets",by=["team.section","district.label"])


def test_equal_coverage_is_not_equal_identity():
    def edge(a,b,l,r):
        return Link(a,b,tuple(l),tuple(r),10,10,True,True)
    first=edge("item","order",["factory","no"],["site","serial"])
    parent=edge("order","region",["site"],["ident"])
    distinct=edge("item","region",["bill"],["ident"])
    same=edge("item","region",["factory"],["ident"])
    with pytest.raises(ValueError,match="ambiguous_path"):
        route([first,parent,distinct],"item",["region"])
    assert route([first,parent,same],"item",["region"])==[same]
    assert _identity("item",[first,parent])!=_identity("item",[distinct])
    lookup=edge("order","region",["employer"],["ident"])
    with pytest.raises(ValueError,match="ambiguous_path"):
        route([first,lookup,same],"item",["region"])
    with pytest.raises(ValueError,match="relationship_incomplete"):
        route([Link("a","b",("i",),("id",),9,10,True,True)],"a",["b"])


def test_population_not_detail_events(tmp_path):
    from research.studio_transfer import build,QUESTIONS
    from research.studio_transfer_check import reference,matches
    from nexus.studio.population import align
    from nexus.studio.catalog import read_snapshot
    from nexus.studio.metrics import Filter
    cfg=build(tmp_path/"schedule",670949)
    gold,diagnostics=reference(cfg.parent)
    assert diagnostics["using_slot_only"]>diagnostics["using_complete_key"]
    slot=open_local(cfg,preview=10)
    host=Session(slot,agent=True)
    info=host.info()
    plan=Measure(base="receipts",by=["point.name","schedule.daypart"])
    reply=host.ask(QUESTIONS[5],info["snapshot"],measurement=plan)
    assert matches(6,reply,gold[5])
    assert reply["adjustments"][-1]["operation"]=="align_named_population"
    assert reply["verification"]["filter_fields"]==["booking.status"]
    assert "receipts" not in reply["inputs"]
    first=Session(slot).ask("按时段类型、接诊中心名称统计已到的预约次数",info["snapshot"])
    assert {(b,a,int(n)) for a,b,n in first["rows"]}==set(gold[5])
    tables,_,_=read_snapshot(slot)
    def decide(text,proposal):
        return align(slot.workspace,tables,text,proposal)
    with pytest.raises(ValueError,match="measurement_conflict"):
        decide(QUESTIONS[5],Measure(base="booking",by=plan.by,filters=[Filter(field="booking.status",op="eq",value="取消")]))
    with pytest.raises(ValueError,match="measurement_conflict"):
        decide(QUESTIONS[5],Measure(base="booking"))
    for spec in ["排除已到的预约次数","已到或取消的预约数","未知状态的预约数"]:
        with pytest.raises(ValueError,match="ambiguous_population"):
            decide(spec,plan)
    with pytest.raises(ValueError,match="event_window_not_registered"):
        decide("已到的预约总数，按月份展示，仅限上一季度",plan)
    meta=slot.workspace.model_copy(deep=True)
    # A second industry uses the same distinct grain pattern with a new label.
    meta.sources["booking"].label="出库台账"
    meta.sources["booking"].labels["status"]="审核阶段"
    meta.sources["schedule"].labels["daypart"]="发运班次"
    for r in tables["booking"].records:
        r["data"]["status"]="待打包" if r["data"]["status"]=="未到" else "出库完毕"
    out,fixes=align(meta,tables,"请按发运班次统计待打包的出库次数",Measure(base="receipts",by=["schedule.daypart"]))
    assert out.base=="booking" and out.filters[0].value=="待打包" and fixes
    meta.sources["booking"].columns["origin"]=None
    meta.sources["booking"].labels["origin"]="第二审核结果"
    tables["booking"].records[0]["data"]["origin"]="待打包"
    with pytest.raises(ValueError,match="ambiguous_population"):
        align(meta,tables,"待打包的出库次数",plan)


def test_no_silent_cell_coercion():
    vals=[
        ("0003\u0000名字\n'\"\\",9223372036854775807,True,12.5,"9007199254740993.00000003"),
        ("", -9223372036854775808,False,0.015625,"-1.12345678"),
        (None,None,None,None,None),
    ]
    fields=["label","key","ok","frac","amount"]
    data=SimpleNamespace(fields={c:SimpleNamespace(type=t,namespace=None) for c,t in
                         zip(fields,["text","integer","boolean","number","text"],strict=True)},
                         records=[{"data":dict(zip(fields,row))} for row in vals])
    workspace=SimpleNamespace(sources={"rows":SimpleNamespace(primary=["key"])})
    with private_session() as db:
        materialize(db,{"rows":data},[dict(kind="decimal",source="rows",field="amount")],workspace)
        got=db.execute('select * from "rows"').fetchall()
        assert got==[(*r[:4],Decimal(r[-1]) if r[-1] else None) for r in vals]
        with pytest.raises(Exception):
            db.execute("SELECT * FROM read_csv_auto('outside.csv')")


def test_sum_labels_subcent_precision_and_ps_config():
    from nexus.studio.session import _exact_sum_cells
    from nexus.studio.connection import settings
    values=[["007.000","9007199254740993.00000003"],["0120","70.00000000"],
            ["1000",None],["1","-0.10000000"]]
    assert _exact_sum_cells(values)==[values[0],["0120","70"],["1000",None],["1","-0.1"]]
    assert values[1][1]=="70.00000000"
    cmd={"command":"C:\\本机 · 用例\\python.exe","args":["-m","nexus.studio","X '$()"]}
    assert settings(cmd,"powershell").endswith("'X ''$()'")
    with pytest.raises(ValueError,match="invalid_workspace"):
        settings(dict(cmd,args=["X\u2019 $()"]),"powershell")


def test_suggest_only_compares_granted_columns(tmp_path):
    slot=open_local(create(tmp_path/"test"),preview=10)
    local=Local(Session(slot),can_import=True,synthetic=True)
    token="k"*42
    client=TestClient(app_for(local,token,18772),base_url="http://127.0.0.1:18772")
    payload=dict(files=[
        dict(name="属性.csv",text="代号,名称\n001,东\n002,西\n003,南\n",
             columns=[{"index":0},{"index":1}]),
        dict(name="提单.csv",text="个人,经办地,收货地,原属\n001,002,001,003\n001,002,001,002\n002,001,002,009\n",
             columns=[{"index":1},{"index":2},{"index":3}])])
    url="/v1/files/suggest"
    assert client.post(url,json=payload).status_code==401
    client.headers.update({"Authorization":"Bearer "+token})
    receipt=local.active.info()["snapshot"]
    reply=client.post(url,json=payload)
    assert reply.status_code==200 and "个人" not in reply.text and "001" not in reply.text
    record=reply.json()
    hits={tuple(i["detail"]):i for i in record["candidates"] if i["directory"]==[0,0]}
    assert not record["automatic_join"] and len(hits)==3
    assert [hits[1,n]["complete"] for n in (1,2,3)]==[True,True,False]
    assert hits[1,3]["matched"]==2 and hits[1,3]["total"]==3
    assert local.active.info()["snapshot"]==receipt and local.temp is None
    for col in payload["files"][0]["columns"]:
        col["unique"]=True
    latter=client.post(url,json=payload).json()
    assert not any(i["directory"][0]==0 for i in latter["candidates"])
    payload["files"][0]["columns"]=[]
    assert client.post(url,json=payload).status_code==422
    client.close()


def test_upload_grant_and_reusable_registration(tmp_path):
    payload=dict(files=[
        dict(name="交易.csv",text="\ufeff店铺编号,备注,笔数\r\n002,不应选取,2\r\n001,第二行,8\r\n",
             columns=[{"index":0,"role":"门店"},{"index":2}]),
        dict(name="门店.tsv",text="店号\t名称\n001\t一号店\n002\t二号店\n",
             columns=[{"index":0,"role":"门店","unique":True},{"index":1}])])
    body=Upload.model_validate(payload)
    assert "不应选取" not in str(project(body))
    dest=tmp_path/"temp"
    dest.mkdir()
    slot,external=project(body,dest)
    assert all("备注" not in f.read_text("utf8") and "不应选取" not in f.read_text("utf8")
               for f in dest.iterdir())
    assert "备注" not in str(external) and "不应选取" not in str(external)
    for f in body.files:
        (tmp_path/f.name).write_bytes(f.text.encode("utf8"))
    path=tmp_path/"workspace.json"
    path.write_text(json.dumps(external),encoding="utf8")
    plan=Measure(base="table1",by=["table2.field2"],field="table1.field3",function="sum")
    for location in [slot,open_local(path,preview=3)]:
        service=Session(location)
        info=service.info()
        assert "备注" not in str(info) and len(info["relations"])==1
        assert info["relations"][0]["matched"]==2
        result=service.ask("按名称汇总交易笔数",info["snapshot"],measurement=plan)
        assert {k:int(Decimal(v)) for k,v in result["rows"]}=={"一号店":8,"二号店":2}
    with pytest.raises(ValidationError):
        Measure.model_validate(dict(base="table1",sql="select 1"))


@pytest.mark.parametrize("filename,text",[
    ("../a.csv","ok\nhi"),(r"C:\t.csv","ok\nhi"),("aux.csv","ok\nhi"),("file.csv","code,Code\nx,y"),
    ("中文名.xlsx","id\n00003"),("单.csv","id,ok\n001\n"),("单.csv","id\nx\0y")])
def test_invalid_uploads(filename,text):
    with pytest.raises(ValueError):
        project(Upload.model_validate(dict(files=[dict(name=filename,text=text)])))


def test_loopback_boundary_and_scopes(tmp_path):
    slot=open_local(create(tmp_path/"local"),preview=4)
    events=[]
    local=Local(Session(slot,log=events.append))
    token="d"*45
    client=TestClient(app_for(local,token,18765),base_url="http://127.0.0.1:18765")
    key="/v1/local-workspaces/local"
    assert client.get(key+"/map").status_code==401
    entry=client.get("/workspace")
    assert entry.status_code==200 and "frame-ancestors 'none'" in entry.headers["content-security-policy"]
    assert token not in entry.text
    client.headers.update({"Authorization":"Bearer "+token})
    for name,value in [("Origin","https://untrusted.example"),("Host","otherhost")]:
        assert client.get(key+"/map",headers={name:value}).status_code==403
    assert client.post("/v1/files/open",json={}).status_code==404
    assert client.post("/v1/files/suggest",json={}).status_code==404
    info=client.get(key+"/map").json()
    assert not info["sample_rows"] and info["max_rows"]==4
    q=dict(snapshot=info["snapshot"],revision=info["revision"],requirement=info["questions"][0])
    for changes in [{"sql":"private_marker"},{"measurement":{"base":"visits","execute":"private_marker"}},
                    {"path":"private_marker"},{"snapshot":None}]:
        resp=client.post(key+"/question",json={**q,**changes})
        assert resp.status_code==422 and "private_marker" not in resp.text
    assert client.post(key+"/sample",json=dict(table="visits",snapshot=q["snapshot"])).status_code==409
    assert client.post(key+"/question",json={**q,"revision":"c"*64}).json()["reason"]=="registration_changed"
    assert client.post(key+"/question",json={**q,"snapshot":"c"*64}).json()["reason"]=="snapshot_changed"
    result=client.post(key+"/question",json=q).json()
    assert result["status"]=="candidate" and result["truncated"] and len(result["rows"])==4
    assert len(events)==1 and events[0]["receipt"]==result["message_id"] and q["requirement"] not in str(events)
    conn=dict(revision=info["revision"],preview=3,kind="codex",share_schema=True)
    for changes in [{"preview":5},{"revision":"a"*64},{"file":"override"},{"share_schema":False}]:
        assert client.post("/v1/agent-config",json={**conn,**changes}).status_code in {403,422}
    import tomllib
    text=client.post("/v1/agent-config",json=conn).json()["text"]
    stdio=tomllib.loads(text)["mcp_servers"]["nexus"]
    assert token not in text and "--grant" in stdio["args"] and "--preview" in stdio["args"]
    assert stdio["args"][stdio["args"].index("--preview")+1]=="3"
    directory=client.post("/v1/agent-config",json=dict(conn,kind="json",preview=0)).json()
    assert json.loads(directory["text"])["mcpServers"]["nexus"]["command"]==stdio["command"]
    assert client.post(key+"/question",content=b"x"*51000,headers={"Content-Type":"application/json"}).status_code==413
    with local.access():
        assert client.get(key+"/map").status_code==409
    client.close()
