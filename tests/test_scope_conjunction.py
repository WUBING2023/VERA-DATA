"""Both an asset category and an event status can constrain the same query."""
import json
from types import SimpleNamespace

import duckdb
import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.ordinary import run
from nexus.harness.population_filter import conditions, covers, locate, optional_rollup

ASK = "在移动探头中，只看采集状态为成功的读数，平均电流是多少？"
GOOD = ("SELECT AVG(CAST(r.x AS DOUBLE)) AS m FROM readings r JOIN devices d "
        "ON d.code=r.probe WHERE d.fam='移动' AND r.st='成功'")


@pytest.fixture
def assets(tmp_path):
    (tmp_path/"s.csv").write_text("code,fam\nx,移动\ny,固定\nz,移动\n",encoding="utf-8")
    (tmp_path/"t.csv").write_text("id,probe,st,x\n1,x,成功,10\n2,x,失败,70\n3,y,成功,60\n4,z,成功,16\n",encoding="utf-8")
    cfg=LocalWorkspace.model_validate(dict(purpose="aggregates",sources={
        "devices":dict(file="s.csv",label="探头档案",columns={"code":"machine","fam":None},primary=["code"],
                       labels={"code":"设备编号","fam":"探头类型"}),
        "readings":dict(file="t.csv",label="采集日志",columns={"id":"receipt","probe":"machine","st":None,"x":None},
                        primary=["id"],labels={"id":"记录号","probe":"设备编号","st":"采集状态","x":"电流"})}))
    return cfg,load_tables(cfg,tmp_path)


class Actions:
    model=SimpleNamespace(model="controlled-test")
    def __init__(self,*plans):
        self.plans=iter(plans)
        self.receipts=[]
        self.prompts=[]

    def __call__(self,messages):
        self.receipts.append({})
        self.prompts.append(json.dumps(messages,ensure_ascii=False))
        return json.dumps(next(self.plans)),"stop",len(self.receipts)


@pytest.mark.parametrize("omitted",["devices","readings"])
def test_required_sources_and_each_predicate(tmp_path,assets,omitted):
    cfg,tables=assets
    scopes=conditions(locate(ASK,cfg,tables))
    assert [(b["source"],b["value"]) for b in scopes]==[("devices","移动"),("readings","成功")]
    drop="d.fam='移动' AND " if omitted=="devices" else " AND r.st='成功'"
    actions=Actions({"action":"query","sources":[s for s in tables if s!=omitted]},
                    {"action":"investigate","sources":list(tables)},dict(sql=GOOD.replace(drop,"")),
                    dict(sql=GOOD),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),ASK,actions)
    assert actions.receipts[0]["binding_error"]=="population_source_missing"
    assert result.status=="candidate",result.reason
    assert [float(row[0]) for row in result.value["rows"]]==[13.]
    assert result.planning["execution"]["measurement_conflicts"][0]["source"]==omitted
    assert conditions(result.value["checks"]["population_filter"])==scopes
    assert all("固定" not in p and "失败" not in p for p in actions.prompts)


SQL=("WITH total AS (SELECT site, dev AS id, SUM(x) AS grams FROM cargo WHERE ok='有效' GROUP BY site, dev) "
     "SELECT a.team, COALESCE(SUM(t.grams),0) AS wt FROM assets a LEFT JOIN total t "
     "ON t.id=a.dev AND a.site=t.site GROUP BY a.team")
CONSTRAINT=dict(source="cargo",field="ok",value="有效")


def test_equivalence_requires_all_keys_and_frozen_counterexample():
    with duckdb.connect(config={"enable_external_access":False}) as db:
        db.execute("CREATE TABLE assets(site TEXT,dev INT,team TEXT)")
        db.execute("CREATE TABLE cargo(site TEXT,dev INT,ok TEXT,x INT)")
        db.execute("INSERT INTO assets VALUES ('A',1,'F'),('B',1,'K')")
        db.execute("INSERT INTO cargo VALUES ('A',1,'有效',7), ('B',1,'退回',10)")
        scalar=lambda q:db.execute(q).fetchone()[0]
        assert not covers(SQL,CONSTRAINT)
        assert optional_rollup(SQL,CONSTRAINT,scalar)==(None,1)
        db.execute("INSERT INTO cargo VALUES ('B',1,'有效',9)")
        sql,unmatched=optional_rollup(SQL,CONSTRAINT,scalar)
        assert unmatched==0 and covers(sql,CONSTRAINT)
        assert sorted(db.execute(SQL).fetchall())==sorted(db.execute(sql).fetchall())==[("F",7),("K",9)]
        db.execute("INSERT INTO assets VALUES ('C', NULL,'T')")
        assert optional_rollup(SQL,CONSTRAINT,scalar)==(None,1)


@pytest.mark.parametrize("bad",[
    SQL.replace(" AND a.site=t.site",""),
    SQL.replace("t.id=a.dev","t.id>=a.dev"),
    SQL.replace(" AND "," OR "),
    SQL.replace("有效","作废"),
    SQL.replace("LEFT JOIN","RIGHT JOIN"),
    SQL.replace("GROUP BY a.team","WHERE a.team='T' GROUP BY a.team"),
    SQL.replace("GROUP BY site, dev","GROUP BY ROLLUP(site, dev)"),
])
def test_no_equivalence_shortcut(bad):
    assert optional_rollup(bad,CONSTRAINT,lambda _:pytest.fail("unexpected probe")) is None
