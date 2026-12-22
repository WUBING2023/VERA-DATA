"""Trust boundary for Explorer drop, native picker, and local database grants."""
from contextlib import closing
import hashlib
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from nexus.studio import database
from nexus.studio.catalog import open_local
from nexus.studio.example import create
from nexus.studio.server import Local, app_for
from nexus.studio.session import Session


# The registration ticket and revision are hex strings. A three-digit
# substring in one of them is not evidence that a private cell was sent.
PRIVATE_ID = "007-LOCAL-SENTINEL"


def fixture(tmp_path):
    file=tmp_path/"院区 调度.sqlite"
    with closing(sqlite3.connect(file)) as db:
        db.executescript(f"""
        CREATE TABLE office(site TEXT,id TEXT,area TEXT,private TEXT,PRIMARY KEY (site,id));
        CREATE TABLE arrivals(uid INTEGER PRIMARY KEY,hall TEXT,section TEXT,
          computed TEXT GENERATED ALWAYS AS (hall || section),
          FOREIGN KEY (hall,section) REFERENCES office(site,id));
        CREATE TABLE transfers(uid TEXT,src TEXT,dst TEXT,
          FOREIGN KEY (src) REFERENCES arrivals(uid),
          FOREIGN KEY (dst) REFERENCES arrivals(uid));
        CREATE VIEW invisible AS SELECT * FROM office;
        INSERT INTO office VALUES ('A','{PRIVATE_ID}','东','HIDE-ME'),('B','{PRIVATE_ID}','南','LOCAL-ONLY');
        INSERT INTO arrivals VALUES(9007199254740993,'A','{PRIVATE_ID}'),(1,'B','{PRIVATE_ID}'),(2,'B','{PRIVATE_ID}');
        """)
    return file


def grants(offer):
    selected=[]
    for i,t in enumerate(offer["tables"]):
        if t["name"] not in {"office","arrivals"}:
            continue
        cols=[dict(index=k,role=c["role"]) for k,c in enumerate(t["columns"]) if c["name"]!="private"]
        selected.append(dict(index=i,columns=cols))
    return dict(ticket=offer["ticket"],tables=selected,preview=10,source_preview=0,confirm="create_local_registration")


def test_saved_connection_change_cancellation_and_consent(tmp_path,monkeypatch):
    file=fixture(tmp_path)
    registration=database.Offer.prepare(file)
    slot=registration.register(database.Register.model_validate(grants(registration.public())))
    original=slot.file.read_bytes()
    demo=Session(open_local(create(tmp_path/"demo"),preview=6))
    local=Local(demo,can_import=True,synthetic=True)
    cli=TestClient(app_for(local,"k"*40,18117),base_url="http://127.0.0.1:18117")
    select="/v1/saved/select"
    resume="/v1/saved/open"
    choose={"source":"picker"}
    assert cli.post(select,json=choose).status_code==401
    cli.headers["Authorization"]="Bearer "+"k"*40
    assert cli.post(select,json=dict(choose,path=str(file))).status_code==422
    monkeypatch.setattr(database,"pick",lambda **_:None)
    assert cli.post(select,json=choose).json()=={"cancelled":True}
    monkeypatch.setattr(database,"pick",lambda *,connection:slot.file if connection else None)
    offer=cli.post(select,json=choose).json()
    assert len(offer["tables"])==2 and all(t["kind"]=="SQLite" for t in offer["tables"])
    assert not any(k in str(offer) for k in ("HIDE-ME","private",str(tmp_path),PRIVATE_ID,"LOCAL-ONLY"))
    body=dict(ticket=offer["ticket"],preview=0,source_preview=0,confirm="reopen_checked_registration")
    assert cli.post(resume,json=dict(body,path=str(file))).status_code==422
    assert cli.post(resume,json=dict(body,source_preview=1)).status_code==409
    slot.file.write_bytes(original+b" ")
    assert cli.post(resume,json=body).status_code==409 and local.active is demo
    slot.file.write_bytes(original)
    old=file.with_name("relocated.db")
    file.rename(old)
    # Approval details are available without accessing the selected data.
    second=cli.post(select,json=choose).json()
    assert second["ticket"]!=body["ticket"]
    moved=dict(body,ticket=second["ticket"])
    assert cli.post(resume,json=moved).status_code==409 and local.active is demo
    old.rename(file)
    assert cli.post(resume,json=body).status_code==409
    masked=cli.post(resume,json=moved).json()["info"]
    assert masked["max_rows"]==0 and all("rows" not in t for t in masked["tables"])
    assert cli.post(resume,json=moved).status_code==409
    third=cli.post(select,json=choose).json()
    allowed=cli.post(resume,json=dict(body,ticket=third["ticket"],preview=5,source_preview=3)).json()["info"]
    assert allowed["max_rows"]==5 and allowed["sample_rows"]==3 and slot.file.read_bytes()==original


def test_host_choice_to_measure_and_agent(tmp_path,monkeypatch):
    file=fixture(tmp_path)
    original=hashlib.sha256(file.read_bytes()).hexdigest()
    slot=open_local(create(tmp_path/"synthetic"),preview=10)
    instance=Local(Session(slot),can_import=True,synthetic=True,database=file)
    address="http://127.0.0.1:18114"
    client=TestClient(app_for(instance,"d"*40,18114),base_url=address)
    inspect="/v1/database/inspect"
    register="/v1/database/open"
    assert client.post(inspect,json={"source":"desktop"}).status_code==401
    client.headers["Authorization"]="Bearer "+"d"*40
    assert client.post(inspect,json={"source":"desktop","path":str(file)}).status_code==422
    offer=client.post(inspect,json={"source":"desktop"}).json()
    assert set(row["name"] for row in offer["tables"])=={"arrivals","office","transfers"}
    assert all(secret not in str(offer) for secret in ("computed","invisible","HIDE-ME",PRIVATE_ID,str(tmp_path)))
    assert not any(c["role"] for c in offer["tables"][-1]["columns"])
    assert not (tmp_path/offer["destination"]).exists()
    payload=grants(offer)
    assert client.post(register,json=dict(payload,ticket="3"*64)).status_code==409
    assert client.post(register,json=dict(payload,preview=0,source_preview=2)).status_code==422
    assert client.post(register,json=dict(payload,confirm="no")).status_code==422
    assert client.post(register,json=dict(payload,path=str(file))).status_code==422
    assert client.post(register,json=dict(payload,tables=payload["tables"]*2)).status_code==422
    reply=client.post(register,json=payload)
    assert reply.status_code==200 and "private" not in reply.text and PRIVATE_ID not in reply.text,reply.text
    info=reply.json()["info"]
    config=tmp_path/reply.json()["saved"]
    assert "private" not in config.read_text("utf8") and "HIDE-ME" not in config.read_text("utf8")
    assert len(info["relations"])==1 and len(info["relations"][0]["left"])==2
    assert info["relations"][0]["matched"]==3 and info["relations"][0]["unique"]
    assert all(c["composite"] for c in info["tables"][1]["fields"][:2])
    assert not info["example"] and not info["sample_rows"]
    row=dict(snapshot=info["snapshot"],revision=info["revision"],requirement="按区域统计报到数",
             measurement={"base":"arrivals","by":["office.area"]})
    result=client.post("/v1/local-workspaces/local/question",json=row).json()
    assert dict(result["rows"])=={"东":"1","南":"2"} and result["verification"]["cells"]==4
    assert not client.get("/v1/session").json()["synthetic"]
    agent=client.post("/v1/agent-config",json=dict(revision=info["revision"],kind="json",preview=5,share_schema=True))
    args=json.loads(agent.json()["text"])["mcpServers"]["nexus"]["args"]
    assert "--synthetic" not in args and "--grant" in args and str(config.resolve()) in args
    assert client.post(register,json=payload).status_code==409
    assert client.post("/v1/files/close",json={}).status_code==200
    assert client.get("/v1/session").json()["synthetic"]
    assert hashlib.sha256(file.read_bytes()).hexdigest()==original
    assert len(Session(open_local(config,preview=5)).info()["relations"])==1
    monkeypatch.setattr(database,"pick",lambda:None)
    assert client.post(inspect,json={"source":"picker"}).json()=={"cancelled":True}
    monkeypatch.setattr(database,"pick",lambda:file)
    assert client.post(inspect,json={"source":"picker"}).json()["destination"]!=config.name
    client.close()


def test_schema_must_match_before_open(tmp_path):
    file=fixture(tmp_path)
    offer=database.Offer.prepare(file)
    q=database.Register.model_validate(grants(offer.public()))
    with closing(sqlite3.connect(file)) as db:
        db.execute("ALTER TABLE office ADD COLUMN extra")
    with pytest.raises(ValueError,match="snapshot_changed"):
        offer.register(q)
    assert not offer.target.exists()
    second=database.Offer.prepare(file)
    second.target.write_text("existing","utf8")
    with pytest.raises(FileExistsError):
        second.register(database.Register.model_validate(grants(second.public())))
    assert second.target.read_text("utf8")=="existing"
