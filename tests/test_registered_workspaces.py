"""No live endpoints. Test the dedicated local grant and absence of release side effects."""
import json
import sqlite3
from contextlib import closing
from dataclasses import replace

from fastapi.testclient import TestClient
import pytest

from nexus.api import create_app, Actor
from nexus.harness import ordinary
from nexus.harness.databases import principal
from nexus.harness.workspace_web import Registration, mount
from nexus.server import read_settings
from nexus.store import Store


def setup_registry(tmp_path,monkeypatch,preview_rows=0,peer=False):
    for k,v in [("NX_OWNER","owner"),("NX_ELSE","other"),("NX_REVIEWER","reviewer"),
                ("NEXUS_MODEL_BASE_URL","http://127.0.0.1:1/v1"),("NEXUS_MODEL","fixture"),
                ("NEXUS_MODEL_API_KEY","unit-test")]:
        monkeypatch.setenv(k,v)
    with closing(sqlite3.connect(tmp_path/"events.sqlite")) as db,db:
        db.executescript("""CREATE TABLE sales(dept TEXT, amount TEXT, secret TEXT);
          INSERT INTO sales VALUES ('D','人民币 1,234.10 元','DO NOT EXPOSE'),('E','CNY 15.40','x');""")
    cfg=dict(organization="org",purpose="audit",sources={"orders":{
        "file":"events.sqlite","table":"sales","columns":{"dept":None,"amount":None}}},
        writable={"orders":["amount"]},rulebook={"file":"rules.db","reviewers":[principal()]})
    entry=dict(id="billing",config="account.json",owner="a",organization="org",title="本月收款",
               purpose="audit",preview_rows=preview_rows)
    if peer:
        cfg["rulebook"]["reviewers"].append("web:c")
        entry.update(rule_reviewer="c",review_examples=2)
    (tmp_path/"account.json").write_text(json.dumps(cfg),encoding="utf8")
    actors={name:dict(name=login,role=role,purposes=["audit"]) for name,login,role in
            [("NX_OWNER","a","requester"),("NX_ELSE","b","requester"),("NX_REVIEWER","c","reviewer")]}
    app_cfg=tmp_path/"registry.json"
    app_cfg.write_text(json.dumps(dict(actors=actors,default_purpose="audit",local_workspaces=[entry])),encoding="utf8")
    return read_settings(app_cfg,tmp_path/"state.db")


def auth(token="owner"):
    return {"Authorization":"Bearer "+token}


@pytest.mark.parametrize("preview",[0,5])
def test_category_choice_is_a_scoped_question_not_a_publication(tmp_path,monkeypatch,preview):
    setup_registry(tmp_path,monkeypatch,preview_rows=preview)
    path=tmp_path/"account.json"
    cfg=json.loads(path.read_bytes())
    entry=cfg["sources"]["orders"]
    entry["columns"]["catalogue"]=None
    entry.update(label="挂号记录",labels={"dept":"服务类别显示名称","catalogue":"服务类别登记编码"})
    path.write_text(json.dumps(cfg,ensure_ascii=False),encoding="utf8")
    with closing(sqlite3.connect(tmp_path/"events.sqlite")) as con,con:
        con.executescript("""ALTER TABLE sales ADD COLUMN catalogue TEXT;
        UPDATE sales SET catalogue=CASE dept WHEN 'D' THEN '001' ELSE '002' END, dept='普通';""")
    settings=read_settings(tmp_path/"registry.json",tmp_path/"state.db")
    first=dict(action="query",sources=["orders"])
    by_name={"sql":"SELECT dept AS k, COUNT(*) AS n FROM orders GROUP BY dept"}
    by_code={"sql":"SELECT catalogue AS k, COUNT(*) AS n FROM orders GROUP BY catalogue ORDER BY 1"}
    scripted(monkeypatch,iter([first,by_name,first,by_name,by_code,{"keep":True},
                               first,by_name,{"keep":True},first,first]))
    with TestClient(create_app(settings)) as client:
        entry,=client.get("/v1/session",headers=auth()).json()["local_workspaces"]
        req=dict(requirement="按服务类别统计挂号次数。",revision=entry["revision"])
        pending=client.post(URL,headers=auth(),json=req)
        assert pending.json()["reason"]=="category_definition_needed",pending.text
        ask=pending.json()["clarification"]
        assert ask["options"]==["code","display"] and "001" not in ask["context"]
        assert "examples" not in ask
        assert "按名称会合并同名记录" in ask["context"]
        assert ("2 组" in ask["impact"])==bool(preview)
        assert not pending.json()["rows"] and "DO NOT EXPOSE" not in pending.text
        reply=dict(req,grouping=dict(representation="code",revision=ask["revision"]))
        assert client.post(URL,headers=auth("other"),json=reply).status_code==404
        result=client.post(URL,headers=auth(),json=reply).json()
        assert result["status"]=="candidate" and not result["published"] and not result["source_writes"]
        assert result["rows"]==([["001","1"],["002","1"]] if preview else [])
        assert result["grouping"]["verified"]==["code"]
        audit,=Store(settings.state).audits("workspace-"+result["message_id"])
        assert audit["grouping_revision"]==ask["revision"] and audit["grouping"]==result["grouping"]
        display=dict(req,grouping=dict(representation="display",revision=ask["revision"]))
        merged=client.post(URL,headers=auth(),json=display).json()
        assert merged["rows"]==([["普通","2"]] if preview else [])
        assert merged["grouping"]["verified"]==["display"]
        invalid=dict(req,grouping=dict(representation="secret",revision=ask["revision"]))
        assert client.post(URL,headers=auth(),json=invalid).status_code==422
        different=dict(reply,requirement="按服务类别统计挂号次数，仅限上午。")
        assert client.post(URL,headers=auth(),json=different).json()["reason"]=="category_context_changed"
        with closing(sqlite3.connect(tmp_path/"events.sqlite")) as con,con:
            con.execute("UPDATE sales SET catalogue='003' WHERE catalogue='001'")
        assert client.post(URL,headers=auth(),json=reply).json()["reason"]=="category_context_changed"


def scripted(monkeypatch,steps):
    def respond(self,messages):
        assert "DO NOT EXPOSE" not in str(messages) and "events.sqlite" not in str(messages)
        self.receipts.append({})
        return json.dumps(next(steps)),"stop",len(self.receipts)
    monkeypatch.setattr(ordinary.Transport,"__call__",respond)


URL="/v1/local-workspaces/billing/question"


@pytest.mark.parametrize("limit",[0,1])
def test_intake_registered_policy_only(tmp_path,monkeypatch,limit):
    from nexus.harness.rulebook import review
    from nexus.harness.workspace_cli import rule_status
    cfg=setup_registry(tmp_path,monkeypatch,limit)
    target=cfg.local_workspaces[0]
    scripted(monkeypatch,iter([dict(action="clean",sources=["orders"],bindings={"orders":["amount"]}),
        dict(action="query",sources=["orders"]),
        {"sql":"SELECT dept,SUM(amount) AS value FROM orders GROUP BY dept ORDER BY dept"},{"keep":True}]))
    with TestClient(create_app(cfg)) as client:
        session=client.get("/v1/session",headers=auth())
        entry,=session.json()["local_workspaces"]
        assert entry["max_rows"]==limit and "events.sqlite" not in session.text
        req=dict(requirement="按部门汇总收款",revision=entry["revision"])
        assert client.post(URL,json=req).status_code==401
        for token in ["other","reviewer"]:
            assert "local_workspaces" not in client.get("/v1/session",headers=auth(token)).json()
            assert client.post(URL,headers=auth(token),json=req).status_code==404
        assert client.post(URL,headers=auth(),json=dict(req,path="X")).status_code==422
        assert client.post(URL,headers=auth(),json=dict(req,approve=True)).status_code==422
        assert client.post(URL,headers=auth(),json=dict(req,revision="b"*64)).status_code==409
        preview=client.post(URL,headers=auth(),json=dict(req,requirement="分析清洗规则"))
        assert "1234" not in str(preview.json()["rows"]) and "CNY" in preview.text
        item,=rule_status(target.workspace,tmp_path)
        assert item["state"]=="pending"
        review(target.workspace,tmp_path,[item["id"]])
        answer=client.post(URL,headers=auth(),json=req)
        result=answer.json()
        assert result["rules"][0]["changed"]==2 and result["published"] is False
        assert result["rows"]==([["D","1234.10000000"]] if limit else [])
        assert all(s not in answer.text for s in ("SELECT ","DO NOT EXPOSE","events.sqlite","reviewers"))
        assert answer.headers["Cache-Control"]=="no-store"
        state=Store(cfg.state)
        assert state.recent(None)==[]
        audit,=state.audits("workspace-"+result["message_id"])
        assert audit["actor"]=="a" and audit["calls"]==3 and "1234.10" not in str(audit)
        (tmp_path/"account.json").write_text("{}",encoding="utf8")
        assert client.post(URL,headers=auth(),json=req).status_code==409


def test_date_answer_is_bound_to_visible_snapshot_and_question(tmp_path,monkeypatch):
    setup_registry(tmp_path,monkeypatch,1)
    cfg_file=tmp_path/"account.json"
    cfg=json.loads(cfg_file.read_bytes())
    cfg["sources"]["orders"]["columns"].update(col9=None,t20=None)
    cfg_file.write_text(json.dumps(cfg),encoding="utf8")
    with closing(sqlite3.connect(tmp_path/"events.sqlite")) as db,db:
        db.executescript("""ALTER TABLE sales ADD COLUMN col9 TEXT;
            ALTER TABLE sales ADD COLUMN t20 TEXT;
            UPDATE sales SET col9='2027-05-31',t20='2027-06-10' WHERE dept='D';
            UPDATE sales SET col9='2027-06-01',t20='2027-06-11' WHERE dept='E';""")
    settings=read_settings(tmp_path/"registry.json",tmp_path/"state.db")
    first=dict(action="query",sources=["orders"])
    valid="SELECT COUNT(*) AS n FROM orders WHERE t20 >= '2027-06-01' AND t20 < '2027-07-01'"
    scripted(monkeypatch,iter([first, first,{"sql":valid},{"keep":True}, first, first, first]))
    with TestClient(create_app(settings)) as client:
        entry,=client.get("/v1/session",headers=auth()).json()["local_workspaces"]
        req=dict(requirement="按签收日计算2027年6月的总笔数。",revision=entry["revision"])
        hold=client.post(URL,headers=auth(),json=req)
        assert hold.json()["reason"]=="calendar_definition_needed"
        q=hold.json()["clarification"]
        assert q["options"]==["col9","t20"] and "2027-06-10" not in hold.text
        assert "examples" not in q
        assert "events.sqlite" not in hold.text and "DO NOT EXPOSE" not in hold.text
        reply=dict(req,calendar=dict(field="t20",revision=q["revision"]))
        assert client.post(URL,headers=auth("other"),json=reply).status_code==404
        ok=client.post(URL,headers=auth(),json=reply).json()
        assert ok["rows"]==[["2"]] and ok["published"] is False and not ok["source_writes"]
        assert ok["calendar"]["basis"]=="this_request" and ok["calendar"]["field"]=="t20"
        audit,=Store(settings.state).audits("workspace-"+ok["message_id"])
        assert audit["clarification"]==q["revision"] and audit["calendar"]==ok["calendar"]
        wrong=dict(req,calendar=dict(field="secret",revision=q["revision"]))
        assert client.post(URL,headers=auth(),json=wrong).json()["reason"]=="calendar_context_changed"
        modified=dict(reply,requirement="按签收日计算2027年5月的总笔数。")
        assert client.post(URL,headers=auth(),json=modified).json()["reason"]=="calendar_context_changed"
        with closing(sqlite3.connect(tmp_path/"events.sqlite")) as db,db:
            db.execute("UPDATE sales SET t20='2027-06-15' WHERE dept='D'")
        stale=client.post(URL,headers=auth(),json=reply).json()
        assert stale["reason"]=="calendar_context_changed" and not stale["rows"]


@pytest.mark.parametrize("limit,fields",[(0,["dept","amount"]),(1,["dept","secret"]),(2,["dept","dept"])])
def test_decision_samples_need_a_separate_explicit_column_grant(tmp_path,monkeypatch,limit,fields):
    setup_registry(tmp_path,monkeypatch,limit)
    path=tmp_path/"registry.json"
    data=json.loads(path.read_bytes())
    data["local_workspaces"][0]["clarification_fields"]={"orders":fields}
    path.write_text(json.dumps(data),encoding="utf8")
    with pytest.raises(ValueError):
        read_settings(path,tmp_path/"state.db")


def test_only_relevant_snapshot_pairs_and_no_examples_in_prompts_or_audit(tmp_path,monkeypatch):
    setup_registry(tmp_path,monkeypatch,3)
    cfg_file=tmp_path/"account.json"
    cfg=json.loads(cfg_file.read_bytes())
    spec=cfg["sources"]["orders"]
    spec["columns"].update(col9=None,t20=None,catalogue=None)
    spec.update(labels={"catalogue":"服务类别登记编码","dept":"服务类别显示名称"})
    cfg_file.write_text(json.dumps(cfg),encoding="utf8")
    with closing(sqlite3.connect(tmp_path/"events.sqlite")) as db,db:
        db.executescript("""ALTER TABLE sales ADD COLUMN col9 TEXT;
           ALTER TABLE sales ADD COLUMN t20 TEXT;
           ALTER TABLE sales ADD COLUMN catalogue TEXT;
           UPDATE sales SET col9='2027-05-31',t20='2027-06-10',catalogue='X1001' WHERE dept='D';
           UPDATE sales SET col9='2027-06-01',t20='2027-06-11',catalogue='X1002' WHERE dept='E';
           UPDATE sales SET dept='周转中心';""")
    path=tmp_path/"registry.json"
    cfg=json.loads(path.read_bytes())
    cfg["local_workspaces"][0]["clarification_fields"]={"orders":["dept","catalogue","col9","t20"]}
    path.write_text(json.dumps(cfg),encoding="utf8")
    settings=read_settings(path,tmp_path/"state.db")
    plan=dict(action="query",sources=["orders"])
    statement={"sql":"SELECT dept,COUNT(*) AS n FROM orders GROUP BY dept"}
    sequence=iter([plan,plan,plan,statement,plan])
    forbidden=["X1001","X1002","周转中心","2027-06-10","2027-06-11","DO NOT EXPOSE","1,234.10"]
    def respond(self,messages):
        assert not any(text in str(messages) for text in forbidden)
        self.receipts.append({})
        return json.dumps(next(sequence)),"stop",len(self.receipts)
    monkeypatch.setattr(ordinary.Transport,"__call__",respond)
    with TestClient(create_app(settings)) as client:
        entry,=client.get("/v1/session",headers=auth()).json()["local_workspaces"]
        question=dict(requirement="按签收日计算2027年6月的总笔数。",revision=entry["revision"])
        assert client.post(URL,headers=auth("other"),json=question).status_code==404
        assert client.post(URL,headers=auth(),json=dict(question,clarification_fields=["amount"])).status_code==422
        first=client.post(URL,headers=auth(),json=question).json()
        detail=first["clarification"]["examples"]
        assert detail["rows"]==[["2027-05-31","2027-06-10"]] and not first["rows"]
        assert detail["columns"]==["col9","t20"] and detail["kind"]=="authorized_snapshot"
        summary=client.post(URL,headers=auth(),json=dict(question,requirement=question["requirement"]+"不要明细。")).json()
        assert "examples" not in summary["clarification"]
        by_group=client.post(URL,headers=auth(),json=dict(question,requirement="按服务类别统计笔数。")).json()
        sample=by_group["clarification"]["examples"]
        assert sorted(sample["rows"])==[["X1001","周转中心"],["X1002","周转中心"]]
        assert sample["snapshot"]==detail["snapshot"] and sample["scope"]=="before_request_filters"
        assert "X1001" not in str(first) and "2027-06-10" not in str(by_group)
        for reply in (first,by_group):
            audit,=Store(settings.state).audits("workspace-"+reply["message_id"])
            assert not any(item in str(audit) for item in forbidden)
            assert audit["clarification_samples"]["snapshot"]==audit["snapshots"]["orders"]
            assert not reply["published"] and not reply["source_writes"]
            assert "DO NOT EXPOSE" not in str(reply) and "1,234.10" not in str(reply)
        with closing(sqlite3.connect(tmp_path/"events.sqlite")) as db,db:
            db.execute("UPDATE sales SET t20='2027-06-14' WHERE catalogue='X1001'")
        old=dict(question,calendar=dict(field="t20",revision=first["clarification"]["revision"]))
        stale=client.post(URL,headers=auth(),json=old).json()
        assert stale["reason"]=="calendar_context_changed" and "clarification" not in stale


def test_mount_rejects_cross_org_or_implicit_grants(tmp_path,monkeypatch):
    settings=setup_registry(tmp_path,monkeypatch)
    spec=settings.local_workspaces[0].spec
    for update in (dict(purpose="sales"),dict(organization="another"),dict(config="../outside.json")):
        with pytest.raises((ValueError,OSError)):
            mount(tmp_path,Registration.model_validate({**spec.model_dump(),**update}))
    for user in [Actor("a","requester",("other",)),Actor("a","approver",("audit",))]:
        with pytest.raises(ValueError):
            create_app(replace(settings,actors={"owner":user}))


def test_peer_requires_two_grants(tmp_path,monkeypatch):
    cfg=setup_registry(tmp_path,monkeypatch)
    spec=cfg.local_workspaces[0].spec
    for update in [dict(review_examples=1),dict(rule_reviewer="c"),dict(rule_reviewer="a")]:
        with pytest.raises(ValueError):
            mount(tmp_path,Registration.model_validate({**spec.model_dump(),**update}))


def test_web_review_of_specific_revision(tmp_path,monkeypatch):
    cfg=setup_registry(tmp_path,monkeypatch,peer=True)
    target=cfg.local_workspaces[0]
    revision=target.revision
    endpoint=URL.rsplit("/",1)[0]+"/rules"
    read=endpoint+"?revision="+revision
    proposal=dict(action="clean",sources=["orders"],bindings={"orders":["amount"]})
    scripted(monkeypatch,iter([proposal,proposal]))
    with TestClient(create_app(cfg)) as client:
        check=auth("reviewer")
        spec,=client.get("/v1/session",headers=check).json()["rule_workspaces"]
        assert spec["revision"]==revision and "rule_workspaces" not in client.get("/v1/session",headers=auth()).json()
        ask=dict(revision=revision,requirement="核对收款金额")
        assert client.post(URL,headers=check,json=ask).status_code==404
        assert client.post(URL,headers=auth(),json=ask).status_code==200
        result=client.get(read,headers=check)
        assert result.headers["Cache-Control"]=="no-store" and "DO NOT EXPOSE" not in result.text
        first,=result.json()["items"]
        assert first["state"]=="pending" and len(first["examples"])==2
        decision=dict(revision=revision,decision="approve",proposals=[first["id"]])
        for actor in ["other","owner"]:
            assert client.get(read,headers=auth(actor)).status_code==404
            assert client.post(endpoint,headers=auth(actor),json=decision).status_code==404
        assert client.post(endpoint,headers=check,json=dict(decision,query="SELECT 1")).status_code==422
        assert client.post(endpoint,headers=check,json=dict(decision,revision="4"*64)).status_code==409
        with closing(sqlite3.connect(tmp_path/"events.sqlite")) as db,db:
            db.execute("INSERT INTO sales VALUES ('F','CNY 10.02','test')")
        assert client.post(endpoint,headers=check,json=decision).status_code==409
        assert client.post(URL,headers=auth(),json=ask).status_code==200
        current,=client.get(read,headers=check).json()["items"]
        assert current["state"]=="pending" and first["id"]!=current["id"]
        decision["proposals"]=[current["id"]]
        duplicate=dict(decision,proposals=decision["proposals"]*2)
        assert client.post(endpoint,headers=check,json=duplicate).status_code==409
        saved=client.post(endpoint,headers=check,json=decision)
        assert saved.json()==dict(action="approved",rules=decision["proposals"],writes_to_source=0)
        assert client.post(endpoint,headers=check,json=decision).status_code==409
        active,=client.get(read,headers=check).json()["items"]
        assert active["state"]=="active" and not active["examples"]
        decision["decision"]="revoke"
        assert client.post(endpoint,headers=check,json=decision).json()["action"]=="revoked"
        assert client.post(endpoint,headers=check,json=decision).status_code==409
        assert client.get(read,headers=check).json()["items"][0]["state"]=="revoked"
    with closing(sqlite3.connect(tmp_path/"rules.db")) as db:
        assert db.execute("SELECT actor FROM events WHERE action='approved'").fetchone()==("web:c",)
    with closing(sqlite3.connect(tmp_path/"events.sqlite")) as db:
        assert db.execute("SELECT amount FROM sales WHERE dept='F'").fetchone()==("CNY 10.02",)
