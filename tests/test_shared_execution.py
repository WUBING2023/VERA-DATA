"""Local, offline security, correctness and evidence tests for the ordinary entry."""
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from nexus.algorithms import discovery
from nexus.algorithms.query_identity import verify_revision
from nexus.harness.databases import load_tables, principal
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.local_sql import guarded, private_session
from nexus.harness.ordinary import run
from nexus.harness.rulebook import apply_approved, propose, review


def sqlfile(path, sql):
    db = sqlite3.connect(path)
    try:
        db.executescript(sql)
    finally:
        db.close()


def table(file, name, *cols, **roles):
    return {"file":file, "table":name, "columns":{**dict.fromkeys(cols),**roles}}


def plant(tmp_path, **updates):
    sqlfile(tmp_path/"a.sqlite", """
        CREATE TABLE "单据" (operation TEXT PRIMARY KEY, plant TEXT, "物料" TEXT,
                            amount TEXT, ship_date TEXT, secret TEXT);
        INSERT INTO "单据" VALUES
            ('A', 'U', 'S', '$1,200.00', '20/02/2026', 'DO NOT SHARE'),
            ('B', 'U', 'S', '$98.34', '02/03/2026', 'never send rows'),
            ('C', 'W', 'S', '$4.12', '02/03/2026', 'private');
        CREATE VIEW indirect AS SELECT * FROM "单据";
    """)
    sqlfile(tmp_path/"dict.sqlite", """
        CREATE TABLE dictionary(site TEXT, short TEXT, long_name TEXT);
        INSERT INTO dictionary VALUES ('U','S','tools_UNIQUE_v3'),('W','S','samples_UNIQUE_v3');
        CREATE TABLE schedule(job TEXT, rate INT);
        INSERT INTO schedule VALUES ('A', 2),('B', 3),('C', 5);
    """)
    orders = table("a.sqlite","单据","plant","material","amount","ship_date",operation="order")
    orders.update(headers={"material":"物料"},primary=["operation"])
    config = dict(organization="alpha",purpose="audit",sources={
        "sales":orders, "dict":table("dict.sqlite","dictionary","site","short","long_name"),
        "jobs":table("dict.sqlite","schedule","rate", job="order")},
        writable={"sales":["material","amount","ship_date"]},
        rulebook={"file":"approved.db", "reviewers":[principal()],
                  "standards":[dict(source="sales",field="material",reference="dict",key="short",
                                    value="long_name",partition={"plant":"site"})]})
    config.update(updates)
    return LocalWorkspace.model_validate(config)


class Script:
    model = SimpleNamespace(model="scripted-test")
    def __init__(self,*steps):
        self.steps = iter(steps)
        self.receipts = []
        self.prompts = []
    def __call__(self,messages):
        self.prompts.append(json.dumps(messages,ensure_ascii=False))
        self.receipts.append({})
        return json.dumps(next(self.steps)), "stop", len(self.receipts)


def execute(tmp_path, cfg, text, script):
    raw = load_tables(cfg,tmp_path)
    return run(cfg,tmp_path,raw,_local_scope(cfg),text,script)


def bind(action, sources, **data):
    return dict(action=action,sources=sources,**data)


def test_scoped_currency_evidence_without_known_column():
    from nexus.harness.rulebook import _derive
    rule, values, problem = _derive("x43", ["CNY 1,528.37","5 RMB","人民币 2.01 元",None], [])
    assert not problem and rule["unit"]=="CNY" and values==["1528.37","5","2.01",None]
    for invalid in ["$ 7.50","21.20","CNY 009","12.4.8","12分","¥ 50"]:
        assert not _derive("unfamiliar", ["CNY 1.83",invalid], [])[0]
    assert not _derive("invoice_id", ["CNY 11.00"], [])[0]
    assert not _derive("ref", ["AutoCAD","2020"], [])[0]


@pytest.mark.parametrize("aggregate", [
    "SUM(try_cast(v AS DOUBLE))", "COALESCE(SUM(try_cast(v AS BIGINT)),0)",
    "COUNT(try_cast(v AS DECIMAL(20,4)))", "AVG(COALESCE(try_cast(v AS INTEGER),0))",
])
def test_silent_partial_total_is_not_a_verified_answer(aggregate):
    from nexus.harness.local_sql import check_numeric_casts
    desc={"x":{"columns":{"v":"VARCHAR","k":"INTEGER"}}}
    with private_session() as db:
        db.execute("CREATE TABLE x(v VARCHAR, k INTEGER)")
        db.execute("INSERT INTO x VALUES ('71',1), ('CNY 20',2), (NULL,3)")
        sql=f"WITH y AS (SELECT v, k FROM x) SELECT {aggregate} AS result FROM y"
        with pytest.raises(ValueError,match="unsafe_numeric_cast"):
            check_numeric_casts(db,sql,desc)
        check_numeric_casts(db,sql+" WHERE k<>2",desc)


def test_failed_aggregate_does_not_disclose_values(tmp_path):
    cfg=plant(tmp_path)
    q=bind("query",["sales"])
    ask=Script(q,{"sql":"SELECT plant,SUM(try_cast(amount AS DECIMAL(19,2))) AS total FROM nx_sales GROUP BY plant"},
                 {"abstain":True})
    result=execute(tmp_path,cfg,"统计各个厂的总金额",ask)
    assert result.status=="review" and result.reason=="unsafe_numeric_cast" and result.value is None
    assert "$1,200.00" not in str(ask.prompts)
    assert "unsafe_numeric_cast" in ask.prompts[-1]


def test_reconsider_derived_target_once_without_ever_forcing_a_decision(tmp_path):
    from nexus.harness.ordinary import _plan
    cfg=plant(tmp_path)
    request="生成季度汇总表，每厂每季度一行，按地点和季度汇总笔数"
    raw=load_tables(cfg,tmp_path)
    decline=bind("review",[])
    candidate=bind("build",["sales"],columns=["plant","quarter","qty"],grain=["plant","quarter"])
    ask=Script(decline,candidate)
    assert _plan(cfg,raw,request,ask).action=="build" and len(ask.prompts)==2
    ask=Script(decline,decline)
    assert _plan(cfg,raw,request,ask).action=="review" and len(ask.prompts)==2
    ask=Script(decline)
    assert _plan(cfg,raw,"这个月怎么样",ask).action=="review" and len(ask.prompts)==1


def setup_rules(tmp_path,cfg):
    intent = bind("clean",["sales"],bindings={"sales":["amount","material","ship_date"]})
    result = execute(tmp_path,cfg,"分析清洗规则",Script(intent))
    assert result.status=="candidate",result
    items = result.value["rules"]
    assert {r["rule"]["kind"] for r in items}=={"lookup","calendar","decimal"}
    ids = [r["id"] for r in items]
    assert not apply_approved(cfg,tmp_path,load_tables(cfg,tmp_path))[1]
    review(cfg,tmp_path,ids)
    return items


def test_rulebook_reuse_without_cell_egress(tmp_path):
    cfg = plant(tmp_path)
    path = tmp_path/"a.sqlite"
    old = hashlib.sha256(path.read_bytes()).hexdigest()
    items = setup_rules(tmp_path,cfg)
    labels=next(row for row in items if row["field"]=="material")["preview"]
    assert [row["partition"] for row in labels[:2]]==[{"plant":"U"},{"plant":"W"}]
    assert labels[0]["before"]==labels[1]["before"] and labels[0]["after"]!=labels[1]["after"]
    raw = load_tables(cfg,tmp_path)
    assert all("secret" not in r["data"] for r in raw["sales"].records)
    edited, used, invalid = apply_approved(cfg,tmp_path,raw)
    assert not invalid and len(used)==3
    assert edited["sales"].records[0]["data"]["amount"]=="1200.00"
    assert edited["sales"].records[1]["data"]["ship_date"]=="2026-03-02"
    assert [r["data"]["material"] for r in edited["sales"].records]==["tools_UNIQUE_v3","tools_UNIQUE_v3","samples_UNIQUE_v3"]
    assert raw["sales"].records[0]["data"]["amount"]=="$1,200.00"
    ask = Script(bind("investigate",["sales","jobs"]),
            {"sql":'SELECT material, SUM(amount*rate) AS total FROM nx_sales s JOIN jobs j ON s.operation=j.job GROUP BY material ORDER BY 1'},
            {"keep":True})
    result = execute(tmp_path,cfg,"跨库计算两表的按物料加权金额，只交汇总",ask)
    assert result.status=="candidate",result
    assert result.planning["contributing"]==["clean","investigate"]
    assert [[a,float(b)] for a,b in result.value["rows"]]==[["samples_UNIQUE_v3",20.6],["tools_UNIQUE_v3",2695.02]]
    assert all(txt not in str(ask.prompts) for txt in ("DO NOT SHARE","secret","单据","tools_UNIQUE_v3","samples_UNIQUE_v3","$1,200"))
    assert hashlib.sha256(path.read_bytes()).hexdigest()==old
    assert b"1,200.00" not in (tmp_path/"approved.db").read_bytes()
    for attrs in [{"organization":"beta"},{"purpose":"dispatch"}]:
        foreign = cfg.model_copy(update=attrs)
        assert apply_approved(foreign,tmp_path,raw)[1:]==([],[])
    review(cfg,tmp_path,[item["id"] for item in items],revoke=True)
    assert not apply_approved(cfg,tmp_path,raw)[1]


def test_coverage_lookup_invalidation_and_scope(tmp_path):
    cfg = plant(tmp_path)
    setup_rules(tmp_path,cfg)
    sqlfile(tmp_path/"a.sqlite","INSERT INTO 单据 VALUES ('D','U','S','$3.00','01/04/2026','x');")
    _, used, invalid = apply_approved(cfg,tmp_path,load_tables(cfg,tmp_path))
    assert len(used)==3 and all(x["batch_changed"] for x in used) and not invalid
    sqlfile(tmp_path/"dict.sqlite","UPDATE dictionary SET long_name='other' WHERE site='U';")
    _, used, invalid = apply_approved(cfg,tmp_path,load_tables(cfg,tmp_path))
    assert {i["field"] for i in used}=={"amount","ship_date"}
    assert [v["field"] for v in invalid]==["material"]
    sqlfile(tmp_path/"dict.sqlite","INSERT INTO dictionary VALUES('U','S','conflicting');")
    result = execute(tmp_path,cfg,"查询物料", Script(bind("query",["sales"])))
    assert result.status=="review" and result.planning["recheck"][0]["reason"]=="conflicting_dictionary"
    sqlfile(tmp_path/"a.sqlite","UPDATE 单据 SET amount='€3.00' WHERE operation='C';")
    _, used, invalid = apply_approved(cfg,tmp_path,load_tables(cfg,tmp_path))
    assert any(v["reason"]=="mixed_units" for v in invalid)
    assert len(used)==1


def test_dict_discovery_never_resolves_full_coverage_tie(tmp_path):
    cfg=plant(tmp_path)
    auto=cfg.rulebook.standards[0].model_copy(update={"key":None,"value":None,"partition":{}})
    cfg.rulebook.standards=(auto,)
    actual=load_tables(cfg,tmp_path)
    pending,=propose(cfg,tmp_path,actual,[("sales","material")])["rules"]
    assert pending["state"]=="pending" and pending["rule"]["policy"]["partition"]=={"plant":"site"}
    review(cfg,tmp_path,[pending["id"]])
    assert len(apply_approved(cfg,tmp_path,actual)[1])==1
    sqlfile(tmp_path/"a.sqlite","ALTER TABLE 单据 ADD COLUMN backup TEXT; UPDATE 单据 SET backup=plant;")
    cfg.sources["sales"].columns["backup"]=None
    tables=load_tables(cfg,tmp_path)
    ambiguous,=propose(cfg,tmp_path,tables,[("sales","material")])["rules"]
    assert ambiguous["reason"]=="competing_dictionary_bindings" and ambiguous["state"]=="unavailable"
    assert ambiguous["discovery"]["compatible"]==2 and not ambiguous["preview"]
    edited,used,invalid=apply_approved(cfg,tmp_path,tables)
    assert not used and invalid[0]["reason"]=="competing_dictionary_bindings"
    assert edited["sales"].records[0]["data"]["material"]=="S"
    with pytest.raises(ValueError):
        review(cfg,tmp_path,[ambiguous["id"]])


def test_no_unapproved_substitution(tmp_path):
    cfg=plant(tmp_path)
    result=execute(tmp_path,cfg,"按已经批准的规则计算",Script(bind("query",["sales"])))
    assert result.reason=="approved_rules_missing" and result.status=="review"


def test_only_pure_consumed_dictionary_leaves_sql(tmp_path):
    from nexus.harness.ordinary import _bound_lookups,Task
    cfg=plant(tmp_path)
    task=Task(action="investigate",sources=("sales","dict","jobs"))
    used=[dict(source="sales",field="material",kind="lookup")]
    assert _bound_lookups(cfg,task,[],"按物料汇总")[0]==task
    for explicit in ["还要核查原始编码","按 dict 单独列出","对照字典明细"]:
        assert _bound_lookups(cfg,task,used,explicit)[0]==task
    remaining,refs=_bound_lookups(cfg,task,used,"按物料汇总")
    assert remaining.sources==("sales","jobs") and refs==["dict"] and remaining.action=="investigate"
    cfg.sources["dict"].columns["price"]=None
    assert _bound_lookups(cfg,task,used,"按物料汇总")[0]==task


def test_source_majority_requires_provenance(tmp_path):
    cfg=plant(tmp_path)
    sqlfile(tmp_path/"dict.sqlite","CREATE TABLE backup(job TEXT, rate INT);"
                                 "INSERT INTO backup VALUES ('A',2),('B',5),('C',5);")
    cfg.sources["backup"]=cfg.sources["jobs"].model_copy(update={"table":"backup"})
    request="合并 jobs 和 backup 的计费结果，按来源严格多数，保留冲突中的证据。"
    wrong=bind("build",["jobs","backup"],columns=["job","decision"],grain=["job"])
    correct=bind("fuse",["jobs","backup"],bindings={"jobs":["job"],"backup":["job"]},
                     measures={"charge":["rate","rate"]})
    result=execute(tmp_path,cfg,request,Script(wrong,correct))
    assert result.status=="candidate" and result.planning["contributing"]==["fuse"]
    assert result.value["merged"]==3 and result.value["conflicts"]==1
    disputed,=[x["fields"]["charge"] for x in result.value["entities"] if x["fields"]["charge"]["conflict"]]
    assert disputed["value"] is None and len(disputed["evidence"])==2
    blocked=execute(tmp_path,cfg,request,Script(wrong,wrong))
    assert blocked.status=="review" and blocked.reason=="source_vote_required" and not blocked.value


def test_grants_and_stale_approval(tmp_path):
    cfg = plant(tmp_path)
    before = load_tables(cfg,tmp_path)
    with pytest.raises(ValueError):
        propose(cfg,tmp_path,before,[("sales","secret")])
    item = propose(cfg,tmp_path,before,[("sales","amount")])["rules"][0]
    denied = cfg.model_copy(deep=True)
    denied.rulebook.reviewers = frozenset()
    with pytest.raises(ValueError):
        review(denied,tmp_path,[item["id"]])
    sqlfile(tmp_path/"a.sqlite","UPDATE 单据 SET amount='$0' WHERE operation='A';")
    with pytest.raises(ValueError):
        review(cfg,tmp_path,[item["id"]])
    for field,value in [("file","../outside.db"),("table","indirect"),("table","sqlite_schema"),
                        ("table",'单据"; DROP TABLE 单据;--')]:
        bad = cfg.model_copy(deep=True)
        setattr(bad.sources["sales"],field,value)
        with pytest.raises((OSError,ValueError)):
            load_tables(bad,tmp_path)
    bad = cfg.model_copy(deep=True)
    bad.rulebook.file = "a.sqlite"
    with pytest.raises(ValueError):
        load_tables(bad,tmp_path)
    bad = cfg.model_copy(deep=True)
    bad.sources["sales"].primary = ("material",)
    with pytest.raises(ValueError):
        load_tables(bad,tmp_path)
    denied.allow_row_tables = False
    result = execute(tmp_path,denied,"给出每条记录",Script(bind("query",["sales"])))
    assert result.status=="blocked" and result.value is None


def test_named_target_does_not_require_a_superfluous_join(tmp_path):
    cfg=plant(tmp_path)
    cfg.sources["sales"].labels={"plant":"供货地"}
    sql={"sql":"SELECT plant, COUNT(*) AS n FROM nx_sales GROUP BY plant ORDER BY plant"}
    q=bind("build",["sales","jobs"],columns=["plant","n"],grain=["plant"])
    ask=Script(q,sql,{"keep":True})
    result=execute(tmp_path,cfg,"基于 sales 生成汇总表，每个供货地一行",ask)
    assert result.status=="candidate",result
    assert result.value["lineage"]["source_tables"]==["sales"]
    assert result.trace[-1]["handles"]==["sales"]
    assert result.value["checks"]["entity_grain"][0]["groups"]==2
    assert result.planning["execution"]["inputs_considered"]==["sales","jobs"]
    assert "供货地" in ask.prompts[1]
    cross=Script(q,sql,{"abstain":True})
    failed=execute(tmp_path,cfg,"把 sales 与 jobs 关联后生成汇总表，每个供货地一行",cross)
    assert failed.status=="review"
    assert failed.planning["execution"]["attempts"][0]["shape"]["status"]=="source_coverage"


def test_selecting_rows_and_counting_entities_are_different(tmp_path):
    cfg=plant(tmp_path)
    sqlfile(tmp_path/"dict.sqlite","INSERT INTO schedule VALUES ('A',4)")
    q=bind("investigate",["sales","jobs"])
    sql="SELECT count(s.operation) AS n FROM nx_sales s JOIN jobs j ON j.job=s.operation"
    revised=sql.replace("count(s.operation)","count(DISTINCT s.operation)")
    result=execute(tmp_path,cfg,"跨库核对，计算不重复工单数量",Script(q,{"sql":sql},{"sql":revised},{"keep":True}))
    assert result.status=="candidate",result
    assert result.value["rows"]==[(3,)]
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="repeated_identity"
    assert result.value["checks"]["entity_grain"][0]["groups_with_fanout"]==1
    entries=execute(tmp_path,cfg,"跨库核对，计算记录数",Script(q,{"sql":sql},{"keep":True}))
    assert entries.value["rows"]==[(4,)]


def test_monetary_units_never_infer_exchange_rate(tmp_path):
    from nexus.harness.rulebook import _derive
    from nexus.harness.workspace_cli import instruction
    rule,vals,issue=_derive("amount",["人民币 1,200.00 元","8.25 RMB","CNY 12.02",None],[])
    assert not issue and rule["unit"]=="CNY" and vals==["1200.00","8.25","12.02",None]
    assert "CNY" in instruction(None,{"rule":rule})
    for wrong in ("1,2.00 RMB","¥ 1","￥100","$2.1","USD 1","1.2","103分","0002"):
        assert _derive("amount",["CNY 5",wrong],[])[2]


def test_identity_probe_traces_direct_column_but_not_a_mutated_id(tmp_path):
    cfg=plant(tmp_path)
    for expr,direct in [("operation",True),("upper(operation)",False),("plant",False)]:
        stmt=f"""WITH inside AS (SELECT {expr} AS old,plant FROM nx_sales WHERE plant IS NOT NULL),
                     renamed AS (SELECT old AS id,plant FROM inside)
                 SELECT plant,count(DISTINCT id) AS n FROM renamed GROUP BY plant"""
        request=Script(bind("query",["sales"]),dict(sql=stmt),dict(keep=True))
        response=execute(tmp_path,cfg,"各个厂有几张不同的工单？",request)
        assert response.status=="candidate",response
        check=response.value["checks"].get("entity_grain")
        assert bool(check)==direct
        if direct:
            assert check[0]["groups"]==2 and check[0]["identifier"]=="operation"


def test_query_retry_and_target_grain(tmp_path):
    cfg = plant(tmp_path)
    q = bind("build",["sales"],columns=["plant","orders"],grain=["plant"])
    script = Script(q, {"sql":"SELECT plant,1 AS orders FROM sales"},
                       {"sql":"SELECT COUNT(*) AS orders,plant FROM nx_sales GROUP BY plant ORDER BY plant"},
                       {"keep":True})
    result = execute(tmp_path,cfg,"生成目标表，按厂统计订单笔数",script)
    assert result.status=="candidate",result
    assert [tuple(x) for x in result.value["rows"]]==[("U",2),("W",1)]
    assert result.value["checks"]["grain"]["repeated"]==0
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="unknown_table"
    script = Script(q,{"sql":"SELECT plant,1 AS orders FROM nx_sales"},
                    {"sql":"SELECT plant, COUNT(*) AS orders FROM nx_sales GROUP BY plant"},
                    {"keep":True})
    result = execute(tmp_path,cfg,"生成目标表，按厂统计订单笔数",script)
    assert result.status=="candidate"
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="grain_contract"


@pytest.mark.parametrize("stmt",[
    "select * from jobs","select rate from jobs; DELETE from jobs",
    "select rate from jobs, read_csv('private.csv')", "select getenv('HOME') from jobs",
    "select (select count(*) from sqlite_master) from jobs",
    "select current_setting('home_directory') from jobs",
    "select version() from jobs","select current_user from jobs",
    "select * from information_schema.tables","select query('select * from jobs') from jobs",
    "WITH RECURSIVE f AS (SELECT rate FROM jobs) SELECT rate from f",
    "select rate into x from jobs", "select repeat('a',1000000) from jobs",
])
def test_sql_isolation(stmt):
    with private_session() as db:
        with pytest.raises(ValueError):
            guarded(db,stmt,["jobs"])


def test_query_preserves_identity():
    old = "select count(distinct a.id) from author a join books b on a.id=b.author_id"
    new = "select count(*) from author a join books b on a.id=b.author_id"
    def reader(sql):
        if sql==old:
            return {(2,)}
        if sql==new:
            return {(3,)}
        return {(1,),(2,)}
    assert verify_revision("多少作者",old,new,{("author","id")},reader)["candidate_count"]==3
    assert not verify_revision("多少条记录",old,new,{("author","id")},reader)
    assert not verify_revision("多少作者",old,new.replace("books","novels"),{("author","id")},reader)


def test_discovery_request_never_substitutes_a_join(tmp_path):
    from nexus.harness.ordinary import _discovery_request
    cfg = plant(tmp_path)
    question = "使用操作编号 sales.operation 找出可关联的表和列，按匹配情况排序，先不要合并。"
    assert _discovery_request(question)
    assert not _discovery_request("找出关联表，然后按工厂统计退货金额。")
    assert not _discovery_request("请统计哪些记录没有按要求入库")
    sql_only = bind("investigate",["sales","jobs"])
    found = execute(tmp_path, cfg, question, Script(sql_only,bind("seek",["sales"],bindings={"sales":["operation"]})))
    assert found.reason == "verified_candidate"
    assert found.value["automatic_join"] is False and found.value["candidates"][0]["common"] == 3
    result = execute(tmp_path, cfg, question, Script(sql_only,sql_only))
    assert result.reason == "discovery_probe_required" and not result.value


def test_wrong_binding_feedback_is_bounded_and_excludes_model_content(tmp_path):
    from nexus.harness.ordinary import _plan
    cfg = plant(tmp_path)
    source = load_tables(cfg,tmp_path)
    script=Script({"action":"investigate","sources":["sales","jobs"],"BAD_CELL_KEY":"private",
                   "columns":["营业额（元）"]},bind("investigate",["sales","jobs"]))
    assert _plan(cfg,source,"核算净额",script).action=="investigate"
    assert len(script.prompts)==2 and "unexpected_key_or_format" in script.prompts[-1]
    assert "BAD_CELL_KEY" not in script.prompts[-1] and "营业额（元）" not in script.prompts[-1]
    assert script.receipts[0]["binding_error"].startswith("contract:columns")


def test_discovery_uses_trained_numeric_classifier(tmp_path):
    cfg = plant(tmp_path)
    result = execute(tmp_path,cfg,"识别单号关系",Script(bind("seek",["sales"],bindings={"sales":["operation"]})))
    assert result.value["candidates"]==[dict(source="jobs",column="job",common=3,keys=3,matches=3,
                                             multiple=0,declared_namespace="order",action="investigate")]
    assert discovery.trees()["balanced"]["size"]==65
    assert result.value["automatic_join"] is False


@pytest.mark.parametrize("bad",[
    "SELECT x.id FROM x JOIN y ON x.id=y.no",
    "SELECT x.id FROM x JOIN y ON x.id=y.no OR x.plant=y.location",
    "SELECT x.id FROM x JOIN y ON x.id=y.location AND x.plant=y.no",
    "WITH one AS (SELECT id FROM x) SELECT one.id FROM one JOIN y ON one.id=y.no",
    "SELECT x.id FROM x CROSS JOIN y",
])
def test_scoped_ids(bad):
    from nexus.harness.local_sql import validate_join_scope
    known = {"x":{"id":"order","plant":"site"},"y":{"no":"order","location":"site"}}
    with pytest.raises(ValueError,match="identity_scope"):
        validate_join_scope(bad,known)
    validate_join_scope("SELECT x.id FROM x JOIN y ON x.id=y.no AND x.plant=y.location",known)
    validate_join_scope("WITH one AS (SELECT id,plant FROM x) SELECT one.id FROM one JOIN y "
                        "ON one.id=y.no AND one.plant=y.location",known)


def catalogue_pair(tmp_path,*,separate=False,primary=False):
    sqlfile(tmp_path/"sites.db","""
        CREATE TABLE field(keycode TEXT,printed TEXT,area TEXT);
        INSERT INTO field VALUES ('p0001','Styx','X'),('p0002','Styx','X'),
                                 ('p0003','Delta','X'),('p0004','Mesa','Y');
        CREATE TABLE central(mark TEXT,caption TEXT,kind TEXT);
        INSERT INTO central VALUES ('s0001','STYX','X'), ('s0002','delta','X'),('s0003','mesa','Y');
    """+("UPDATE central SET caption='Other-'||caption" if separate else ""))
    a=table("sites.db","field","keycode","printed","area")
    if primary:a["primary"]=["keycode"]
    return LocalWorkspace.model_validate(dict(sources={"sites":a,
             "records":table("sites.db","central","mark","caption","kind")},max_steps=6))


def cat_plan(reverse_id):
    return bind("link",["sites","records"],bindings={
        "sites": ["printed","keycode","area"] if reverse_id else ["keycode","printed","area"],
        "records":["mark","caption","kind"]})


def test_overturned_empty_catalogue_with_role_evidence_and_independent_decision(tmp_path):
    cfg=catalogue_pair(tmp_path)
    script=Script(cat_plan(True),cat_plan(False))
    result=execute(tmp_path,cfg,"按名称和地区对照两份目录，仅给一一对应的编号。",script)
    assert result.status=="candidate" and result.planning["empty_link_check"]["accepted"]
    assert result.planning["entity_binding"]["sites"][0]=="keycode"
    assert sorted(p["left"] for p in result.value)==["p0003","p0004"]
    assert len(script.prompts)==2 and "shared_typed_names" in script.prompts[-1]
    assert all(x not in str(script.prompts) for x in ["p0001","s0001","Styx","Mesa"])


@pytest.mark.parametrize("revision",[cat_plan(True),bind("review",[]),bind("query",["sites"]),
    bind("link",["records","sites"],bindings=cat_plan(False)["bindings"]),{"action":"not_a_task"}])
def test_no_auto_switch_on_overlap_and_no_additional_tools(tmp_path,revision):
    cfg=catalogue_pair(tmp_path)
    script=Script(cat_plan(True),revision)
    result=execute(tmp_path,cfg,"匹配两份目录。",script)
    assert result.status=="review" and result.reason=="entity_roles_unresolved"
    assert not result.value and not result.planning["published"] and len(script.prompts)==2


def test_truly_disjoint_catalogues_do_not_invent_a_relation(tmp_path):
    cfg=catalogue_pair(tmp_path,separate=True)
    script=Script(cat_plan(False))
    result=execute(tmp_path,cfg,"匹配两份目录。",script)
    assert result.status=="candidate" and result.value==[]
    assert len(script.prompts)==1 and "empty_link_check" not in result.planning


def test_scope_feedback_with_only_bound_identifiers():
    from nexus.harness.local_sql import validate_join_scope
    diagnostics=[]
    roles={"main":{"parcel":"piece","unit":"owner"},"detail":{"part":"piece","hub":"owner"}}
    with pytest.raises(ValueError,match="identity_scope"):
        validate_join_scope("SELECT u.parcel FROM main u LEFT JOIN detail v ON u.parcel=v.part "
                            "AND v.hub='confidential wording'",roles,failures=diagnostics)
    assert diagnostics==[dict(reason="missing_key_components",required_input_columns=[["main","unit"],["detail","hub"]])]
    assert "confidential" not in str(diagnostics)


def test_scope_feedback_part_of_real_interaction(tmp_path):
    sqlfile(tmp_path/"ledger.db","""
        CREATE TABLE origin(site TEXT,k INT);
        INSERT INTO origin VALUES ('First',1),('Second',1),('First',2);
        CREATE TABLE offset_table(agency TEXT,document INT,delta INT);
        INSERT INTO offset_table VALUES ('First',1,15), ('Second',1,7);
    """)
    cfg=LocalWorkspace.model_validate(dict(max_steps=6,sources={
        "head":table("ledger.db","origin",site="place",k="item"),
        "offsets":table("ledger.db","offset_table","delta",agency="place",document="item")}))
    first=bind("investigate",["head","offsets"])
    partial="SELECT h.site,SUM(o.delta) AS qty FROM head h JOIN offsets o ON h.k=o.document"
    bad={"sql":partial+" GROUP BY h.site"}
    good={"sql":partial+" AND h.site=o.agency GROUP BY h.site"}
    script=Script(first,bad,bad,good,{"keep":True})
    answer=execute(tmp_path,cfg,"跨表按站点汇总对应的变化量",script)
    assert answer.status=="candidate" and len(answer.value["rows"])==2
    assert "identity_check" in script.prompts[2] and "First" not in str(script.prompts)
    assert answer.planning["execution"]["scope_failures"][0]["reason"]=="missing_key_components"
    stopped=execute(tmp_path,cfg,"跨表按站点汇总对应的变化量",Script(first,bad,{"abstain":True}))
    assert stopped.reason=="identity_scope_unresolved" and not stopped.value


@pytest.mark.parametrize("values,ok",[
    (["2023-11-29","30/11/2023","01/12/2023",None],True),
    (["2023-11-29","11/30/2023","12/01/2023",None],True),
    (["2023-11-29","04/05/2023","05/06/2023"],False),
    (["2023-11-29","02/04/2023","12/31/2023","27/11/2023"],False),
    (["2023-02-29","12/12/2023"],False),
])
def test_review_unfamiliar_days(values,ok):
    from nexus.harness.rulebook import _derive
    rule,after,reason=_derive("v37",values,[])
    assert bool(rule)==ok
    if ok:
        assert after==["2023-11-29","2023-11-30","2023-12-01",None] and not reason
    else:
        assert reason=="ambiguous_or_invalid_calendar" and after is None
    assert not _derive("unknown_code",values,[])[0]


@pytest.mark.parametrize("q",[
    "SELECT COUNT(*) FROM original WHERE when_text >= '2023-11-01'",
    "SELECT SUM(qty) FROM original WHERE when_text BETWEEN '2023-01-01' AND '2024-01-01'",
    "SELECT SUM(qty) FROM original WHERE when_text='2023-11-05'",
    "SELECT SUM(qty) FROM original WHERE TRY_CAST(when_text AS DATE) IS NOT NULL",
    "WITH r AS (SELECT when_text AS booked,qty FROM original) SELECT sum(qty) FROM r WHERE booked<'2024-02-01'",
    "WITH r(booked) AS (SELECT when_text FROM original) SELECT quarter(booked) AS q FROM r",
    "SELECT max(when_text) FROM original",
])
def test_unapproved_day_formats_cannot_hide_records_in_calendar_filters(q):
    from nexus.harness.local_sql import check_date_filter
    with pytest.raises(ValueError,match="unsafe_calendar"):
        check_date_filter(q,{("original","when_text")},{"original"})


def test_mixed_day_rules_allow_unaffected_work():
    from nexus.harness.local_sql import check_date_filter
    for q in ["SELECT when_text,qty FROM original WHERE qty>4",
              "SELECT when_text FROM original WHERE other_day>'2025-01-01'",
              "SELECT COUNT(when_text) FROM original",
              "SELECT o.when_text FROM original o JOIN aux ON o.id=aux.id WHERE aux.when_text>'2025-01-01'"]:
        check_date_filter(q,{("original","when_text")},{"original","aux"})


def test_date_x_cast_shadow():
    from nexus.harness.local_sql import check_numeric_casts
    with private_session() as db:
        db.execute("CREATE TABLE x(day_value VARCHAR, amount VARCHAR)")
        db.execute("INSERT INTO x VALUES ('2026-01-14','oops'),('invalid','12')")
        meta={"x":{"columns":{"day_value":"VARCHAR","amount":"VARCHAR"}}}
        with pytest.raises(ValueError,match="unsafe_calendar"):
            check_numeric_casts(db,"SELECT amount FROM x WHERE TRY_CAST(day_value AS DATE) IS NOT NULL",meta)
        with pytest.raises(ValueError,match="unsafe_numeric_cast"):
            check_numeric_casts(db,"SELECT SUM(TRY_CAST(amount AS DECIMAL)) FROM x "
                                  "WHERE TRY_CAST(day_value AS DATE) IS NOT NULL AND day_value!='invalid'",meta)


def test_mixed_raw_calendar_requires_review_and_then_works(tmp_path):
    cfg=plant(tmp_path)
    # Approved amount or string rules should not excuse a missing calendar.
    from nexus.harness.rulebook import review
    sqlfile(tmp_path/"a.sqlite","UPDATE 单据 SET ship_date='2026-03-02' WHERE operation='C';")
    plan=bind("query",["sales"])
    sql={"sql":"SELECT COUNT(*) AS n FROM nx_sales WHERE ship_date>='2026-03-01'"}
    script=Script(plan,sql)
    stopped=execute(tmp_path,cfg,"三月以来的条数",script)
    assert stopped.reason=="unsafe_calendar" and stopped.status=="review" and len(script.receipts)==2
    raw=load_tables(cfg,tmp_path)
    proposal=propose(cfg,tmp_path,raw,[("sales","ship_date")])
    rid=proposal["rules"][0]["id"]
    review(cfg,tmp_path,[rid])
    result=execute(tmp_path,cfg,"三月以来的条数",Script(plan,sql,{"keep":True}))
    assert result.status=="candidate" and int(result.value["rows"][0][0])==2


def test_subject_signal_ties_have_a_measurable_secondary_order():
    from nexus.harness.ordinary import Task,_rank
    task=Task(action="curate",sources=["a","b","c"],
              bindings={x:["question","answer"] for x in "abc"},discipline="math")
    panels={"a":[("one",""), ("two","y")],"b":[("one","x"),("one","x")],"c":[("one","x"),("two","y")]}
    data={name:SimpleNamespace(records=[{"data":{"question":q,"answer":a}} for q,a in pairs])
          for name,pairs in panels.items()}
    result=_rank(task,data)
    assert result["signal_tie"] and result["ranked"][0]["source"]=="c" and result["proxy_only"]
    assert {r["quality_signal"] for r in result["ranked"]}=={0.0}


@pytest.mark.parametrize("user_request, preserve",[
    ("每位员工的所有报销，没有明细也要保留",True),
    ("各柜台合计，计入零交易的柜台",True),
    ("没有补贴的活动也要算",True),
    ("无报账金额按零处理",True),
    ("无退款的单不参与",False),
    ("Include departments without eligible claims.",True),
    ("Count all invoices, even if no matches were recorded.",True),
    ("不包括零交易的柜台",False),
    ("Only invoices with approved detail rows",False),
    ("Do not include accounts without receipts.",False),
])
def test_host_reads_inclusion_policy(user_request,preserve):
    from nexus.harness.measure_guard import retain_unmatched
    assert retain_unmatched(user_request)==preserve


@pytest.mark.parametrize("where",["", " WHERE v.state='paid'"])
def test_protected_totals_reject_parent_loss_and_accept_safe_alternative(tmp_path,where):
    sqlfile(tmp_path/"office.db","""
        CREATE TABLE employees (team TEXT, employee INT);
        INSERT INTO employees VALUES ('a',51),('b',51),('a',73);
        CREATE TABLE claims(dept TEXT,staff INT,state TEXT,amount INT);
        INSERT INTO claims VALUES ('a',51,'paid',3),('a',51,'paid',12),('b',51,'paid',8);
    """)
    cfg=LocalWorkspace.model_validate(dict(max_steps=6,sources={
        "team":table("office.db","employees", team="section",employee="person"),
        "claims":table("office.db","claims","state","amount",dept="section",staff="person")}))
    first=bind("investigate",["team","claims"])
    bad={"sql":"SELECT t.team,COUNT(DISTINCT t.employee),SUM(v.amount) FROM team t "
         +("LEFT " if where else "")+"JOIN claims v ON t.team=v.dept AND t.employee=v.staff"
         +where+" GROUP BY t.team"}
    good={"sql":"WITH q AS (SELECT dept,staff,SUM(amount) AS n FROM claims WHERE state='paid' GROUP BY dept,staff) "
          "SELECT t.team,COUNT(*) AS people,SUM(COALESCE(q.n,0)) as total FROM team t "
          "LEFT JOIN q ON t.team=q.dept AND t.employee=q.staff GROUP BY t.team ORDER BY t.team"}
    text="按部门汇总人数和已付款报销，没有明细也要保留。"
    script=Script(first,bad,good,{"keep":True})
    result=execute(tmp_path,cfg,text,script)
    assert result.status=="candidate" and [list(r) for r in result.value["rows"]]==[["a",2,15],["b",1,8]]
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="unmatched_parent_loss"
    assert "unmatched_parent_loss" in script.prompts[2]
    stopped=execute(tmp_path,cfg,text,Script(first,bad,{"abstain":True}))
    assert stopped.status=="review" and stopped.reason=="unmatched_parent_loss" and not stopped.value


def test_source_identifier_conflict_cannot_become_a_verified_empty_answer(tmp_path):
    cfg=catalogue_pair(tmp_path,primary=True)
    cfg.sources["records"].primary=("mark",)
    bad=bind("link",["sites","records"],bindings={
        "sites":["printed","keycode","area"],"records":["caption","mark","kind"]})
    txt="按名称和地区匹配商户，双向唯一才给出两边的编号。"
    script=Script(bad,cat_plan(False))
    result=execute(tmp_path,cfg,txt,script)
    assert result.status=="candidate" and len(result.value)==2
    assert script.receipts[0]["binding_error"]=="catalogue_key_as_name"
    assert "Styx" not in str(script.prompts) and "s0001" not in str(script.prompts)
    for retry in [bad,bind("query",["records"]),bind("review",[])]:
        rejected=execute(tmp_path,cfg,txt,Script(bad,retry))
        assert rejected.reason=="entity_roles_unresolved" and rejected.value is None


@pytest.mark.parametrize("predicate",[
    "r.mark='settled'", "lower(r.mark)='settled'", "(r.mark='settled' OR r.ref IS NULL)",
    "r.mark IS NOT NULL", "mark='settled'", "case when r.mark='settled' then true else false end",
    "coalesce(r.mark,'settled')='settled'",
])
def test_membership_check_when_missing_and_duplicate_cancel(tmp_path,predicate):
    sqlfile(tmp_path/"membership.db","""
        CREATE TABLE shipments(hub TEXT,num INT,eligible BOOLEAN);
        INSERT INTO shipments VALUES ('x',1,true),('x',2,true),('x',3,true),('y',1,false);
        CREATE TABLE rebates(station TEXT,ref INT,mark TEXT,funds INT);
        INSERT INTO rebates VALUES ('x',1,'settled',10),('x',1,'settled',10),
                                   ('x',2,'pending',24), ('y',1,'pending',9);
    """)
    cfg=LocalWorkspace.model_validate(dict(max_steps=7,sources={
        "shipments":table("membership.db","shipments","eligible",hub="org",num="local"),
        "rebates":table("membership.db","rebates","mark","funds",station="org",ref="local")}))
    plan=bind("investigate",["shipments","rebates"])
    bad={"sql":"SELECT s.hub, COUNT(*) AS n, SUM(r.funds) AS amount FROM shipments s "
         "LEFT JOIN rebates r ON s.hub=r.station AND s.num=r.ref WHERE s.eligible AND "
         +predicate+" GROUP BY s.hub"}
    good={"sql":"WITH refunds AS (SELECT station,ref,SUM(funds) AS fund FROM rebates "
          "WHERE mark='settled' GROUP BY station,ref) SELECT s.hub, COUNT(*) AS n, "
          "SUM(COALESCE(r.fund,0)) AS amount FROM shipments s LEFT JOIN refunds r "
          "ON s.hub=r.station AND s.num=r.ref WHERE s.eligible GROUP BY s.hub"}
    request="请跨库按网点汇总有效运单数和已到账款。无退款的运单也保留。"
    seq=Script(plan,bad,good,{"keep":True})
    result=execute(tmp_path,cfg,request,seq)
    assert result.status=="candidate" and [list(r) for r in result.value["rows"]]==[["x",3,20]]
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="unmatched_parent_loss"
    assert result.value["checks"]["relationships"][0]["omitted_keys"]==0


@pytest.mark.parametrize("statement",[
    "SELECT sum(value) FROM detail WHERE posted>= DATE '2026-05-01'",
    "SELECT sum(value) FROM detail WHERE year(parsed_posted)=2026",
    "WITH x(pay,v) AS (SELECT parsed_posted,value FROM detail) SELECT sum(v) FROM x WHERE month(pay)=6",
    "SELECT sum(CASE WHEN d.posted BETWEEN '2026-01-01' AND '2026-02-01' THEN value END) FROM detail d",
    "WITH x AS (SELECT CAST(posted AS DATE) AS t, value FROM detail) SELECT sum(value) FROM x WHERE t<'2026-05-01'",
])
def test_prohibit_a_second_calendar_unrelated_to_cohort(statement):
    from nexus.harness.measure_guard import calendar_scope,verify_calendar_scope
    labels={"head":{"columns":{"placed":"下单日"}},"detail":{"columns":{"posted":"销账日"}}}
    observed={**labels,"detail":{"columns":["value","posted","parsed_posted"]}}
    policy=calendar_scope("以2026年6月为窗口，按下单日筛选订单，算结清的全部款项。",labels,observed)
    assert policy["requested"]==["head","placed"]
    with pytest.raises(ValueError,match="additional_calendar_window"):
        verify_calendar_scope(statement,policy)
    for valid in [
            "SELECT placed FROM head WHERE year(placed)=2026 AND month(placed)=6",
            "SELECT posted FROM detail WHERE posted IS NOT NULL ORDER BY parsed_posted",
            "SELECT d.value FROM detail d JOIN head h ON h.placed < d.posted WHERE h.placed>='2026-01-01'",
            "SELECT posted, CASE WHEN value>10 THEN value ELSE 0 END FROM detail"]:
        verify_calendar_scope(valid,policy)
    for q in ["2026 年 4 月下的单，按销账日排序只保留最新金额。","本月按下单日和销账日共同统计",
              "按下单日分组，统计今年收齐的金额。","每张单最新一笔款，按销账日判断，查去年下单的。",
              "按下单日取所有记录。","2026年对账"]:
        assert calendar_scope(q,labels,observed) is None


def test_cross_period_amount_rejected_then_repaired_by_regular_reader(tmp_path):
    sqlfile(tmp_path/"post.db","""
        CREATE TABLE orders(id INT,placed TEXT);
        INSERT INTO orders VALUES (1,'2026-06-15'),(2,'2026-06-29'),(3,'2026-07-01');
        CREATE TABLE credits(parent INT,posted TEXT,amount INT);
        INSERT INTO credits VALUES (1,'2026-06-29',15),(2,'2026-07-01',73),(3,'2026-07-02',58);
    """)
    head=table("post.db","orders","placed",id="serial")
    head.update(labels={"placed":"下单日"})
    detail=table("post.db","credits","posted","amount",parent="serial")
    detail.update(labels={"posted":"销账日"})
    cfg=LocalWorkspace.model_validate(dict(max_steps=6,sources={"orders":head,"credits":detail}))
    first=bind("investigate",["orders","credits"])
    text="按下单日筛选2026年上半年的单据，跨表计算对应的已收金额总数。"
    stmt="SELECT SUM(c.amount) AS total FROM orders h JOIN credits c ON h.id=c.parent WHERE h.placed >= '2026-01-01' AND h.placed < '2026-07-01'"
    bad={"sql":stmt+" AND c.posted < '2026-07-01'"}
    seq=Script(first,bad,{"sql":stmt},{"keep":True})
    result=execute(tmp_path,cfg,text,seq)
    assert result.status=="candidate" and result.value["rows"][0][0]==88
    assert result.planning["execution"]["calendar_scope"]==["orders","placed"]
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="additional_calendar_window"
    assert "additional_calendar_window" in seq.prompts[2]
    assert "2026-06-29" not in str(seq.prompts)


def _opaque_dates(tmp_path,labels=None):
    sqlfile(tmp_path/"stage.db","""
        CREATE TABLE parcel(parcel_no INT, col_47 TEXT,d1 TEXT,amount INT, not_permitted TEXT);
        INSERT INTO parcel VALUES (1,'2024-01-31','2024-02-01',100,'2024-02-28'),
                                  (2,'2024-02-01','2024-02-10',200,'2024-03-01'),
                                  (3,'2024-02-29','2024-03-02',300,'2024-02-05'),
                                  (4,'2024-03-01','2024-03-10',400,'2024-02-20');
    """)
    head=table("stage.db","parcel","parcel_no","col_47","d1","amount")
    head.update(labels=labels or {},label="包裹")
    return LocalWorkspace.model_validate(dict(max_steps=6,sources={"events":head}))


CLOCK_Q="按发出日期查 2024 年 2 月的总金额。"


def test_opaque_days_only_ask_when_the_period_differs(tmp_path):
    cfg=_opaque_dates(tmp_path)
    first=bind("query",["events"])
    response=execute(tmp_path,cfg,CLOCK_Q,Script(first))
    assert response.reason=="calendar_definition_needed"
    item=response.planning["clarification"]
    assert item["changed"]==2 and item["window"]==["2024-02-01","2024-03-01"]
    assert item["role"]=="发出日期" and item["options"]==["col_47","d1"]
    assert "4 条是 col_47 较早" in item["context"] and "2 条记录" in item["impact"]
    assert len(response.planning["llm"])==1 and "2024-01-31" not in str(item)
    assert "not_permitted" not in str(item)
    assert response.value is None and not response.planning["published"]
    for k,amount in zip(item["options"],[500,300],strict=True):
        text=CLOCK_Q+"本次发出日期用 events."+k+"。"
        sql=f"SELECT sum(e.amount) AS total FROM events e WHERE CAST(e.{k} AS DATE) BETWEEN '2024-02-01' AND '2024-02-29'"
        steps=Script(first,{"sql":sql},{"keep":True})
        done=execute(tmp_path,cfg,text,steps)
        assert done.status=="candidate" and done.value["rows"][0][0]==amount
        assert done.planning["execution"]["calendar_membership_verified"]
        assert done.value["lineage"]["calendar"]["field"]==k
        assert done.value["lineage"]["calendar"]["basis"]=="this_request"
        assert "2024-01-31" not in str(steps.prompts)
    assert not cfg.sources["events"].labels
    for text in ["发出日期是 d1。","本次 events.d1 表示发出日期。"]:
        decision=execute(tmp_path,cfg,CLOCK_Q+text,Script(first,{"sql":sql},{"keep":True}))
        assert decision.value["lineage"]["calendar"]["field"]=="d1"
    for text in ["发出日期是 d1。也有例外。","发出日期是 d1。col_47 是发出日期。"]:
        conflict=execute(tmp_path,cfg,CLOCK_Q+text,Script(first))
        assert conflict.reason=="calendar_choice_conflict" and not conflict.value
    for text in ["发出日期是不是 d1？","发出日期不是 d1。"]:
        check=execute(tmp_path,cfg,CLOCK_Q+text,Script(first))
        assert check.reason=="calendar_definition_needed" and not check.value
    for text in ["2024年一季度的金额，按发出日期排序。","按发出日期算2024年上半年的金额。","查所有包裹总额。"]:
        answer=execute(tmp_path,cfg,text,Script(first,{"sql":"SELECT sum(amount) AS total FROM events"},{"keep":True}))
        assert "clarification" not in answer.planning and answer.status=="candidate"


@pytest.mark.parametrize("condition,diagnosis",[
    ("e.d1 LIKE '2024-02-%'","unrequested_calendar"),
    ("e.col_47 >= '2024-02-01' AND e.col_47 < '2024-02-29'","calendar_membership_mismatch"),
    ("e.amount>0","no_independent_source_filter"),
    ("e.col_47 >= '2024-02-01' OR e.amount > 0","no_independent_source_filter"),
])
def test_opaque_days_require_local_membership_proof(tmp_path,condition,diagnosis):
    cfg=_opaque_dates(tmp_path,{"d1":"抵达日","col_47":"发出日期"})
    first=bind("query",["events"])
    stmt="SELECT sum(e.amount) AS total FROM events e WHERE "
    fix="e.col_47>='2024-02-01' AND e.col_47<'2024-03-01'"
    steps=Script(first,{"sql":stmt+condition},{"sql":stmt+fix},{"keep":True})
    answer=execute(tmp_path,cfg,CLOCK_Q,steps)
    assert answer.status=="candidate"
    assert answer.planning["execution"]["calendar_issues"]==[diagnosis]
    assert diagnosis in steps.prompts[2] and "2024-01-31" not in steps.prompts[2]
    assert answer.value["rows"][0][0]==500
    assert answer.value["lineage"]["calendar"]["basis"]=="registered"
    for code in ["events.d1","other.d1","events.not_permitted"]:
        conflict=execute(tmp_path,cfg,CLOCK_Q+"本次发出日期用 "+code+"。",Script(first))
        assert conflict.reason=="calendar_choice_conflict" and not conflict.value


def test_locate_bare_user_codes_without_transmitting_cells(tmp_path):
    sqlfile(tmp_path/"returns.db","""
        CREATE TABLE returns(order_type TEXT,status TEXT,direction TEXT,ref TEXT,subtitle TEXT);
        INSERT INTO returns VALUES ('retail','CLOSED','out','pen','out'),
                                   ('return','confirmed','in','CLOSED','closed'),
                                   ('closed','open','out','in','PRIVATE_WORD');
    """)
    head=table("returns.db","returns","order_type","status","direction","ref","subtitle")
    cfg=LocalWorkspace.model_validate(dict(max_steps=5,sources={"returns":head}))
    request="核对closed的单，统计 direction 为 out 的笔数。另见 pen。"
    actions=Script(bind("query",["returns"]),
                   {"sql":"SELECT COUNT(*) AS n FROM returns WHERE lower(status)='closed' AND direction='out'"},
                   {"keep":True})
    answer=execute(tmp_path,cfg,request,actions)
    assert answer.status=="candidate" and answer.value["rows"][0][0]==1
    checks=answer.planning["execution"]["request_codes"]
    assert {(item["field"],request[a:b]) for item in checks for a,b in [item["request_range"]]}=={
        ("status","closed"),("order_type","closed"),("direction","out")}
    assert "PRIVATE_WORD" not in str(actions.prompts) and "retail" not in str(actions.prompts)
    assert "CLOSED" not in str(actions.prompts) and "CLOSED" not in str(checks)
    assert "Category codes" in actions.prompts[1] and "Category codes" not in actions.prompts[0]


def _district_votes(tmp_path):
    sqlfile(tmp_path/"votes.db","""
        CREATE TABLE office (unit TEXT, num TEXT, verdict TEXT);
        INSERT INTO office VALUES ('a','1','book'),('b','1','hold'),('a','2','book'),('a','2','book');
        CREATE TABLE review (site TEXT, serial TEXT, decision TEXT);
        INSERT INTO review VALUES ('a','1','book'),('b','1','defer'),('a','2','book');
        CREATE TABLE finance (site TEXT, serial TEXT, decision TEXT);
        INSERT INTO finance VALUES ('b','1','defer');
    """)
    a=table("votes.db","office","verdict",unit="town",num="serial")
    b=table("votes.db","review","decision",site="town",serial="serial")
    a.update(label="初审")
    b.update(label="复核")
    return LocalWorkspace.model_validate(dict(sources={"dept":a,"judge":b}))


def test_complete_only_unambiguous_declared_identity(tmp_path):
    cfg=_district_votes(tmp_path)
    text="把初审和复核按严格多数合并，保留冲突和每个来源的依据。"
    proposed=bind("fuse",["dept","judge"],bindings={"dept":["num"],"judge":["serial"]},
                  measures={"decision":["verdict","decision"]})
    script=Script(proposed)
    result=execute(tmp_path,cfg,text,script)
    assert result.status=="candidate"
    assert result.planning["vote_identity"]=={"dept":["num","unit"],"judge":["serial","site"]}
    assert script.receipts[0]["completed_declared_keys"]=={"dept":["unit"],"judge":["site"]}
    assert len(script.prompts)==1 and "book" not in script.prompts[0]
    assert result.value["merged"]==2 and result.value["conflicts"]==1
    assert len(result.value["entities"])==5 and len(result.value["collisions"])==1
    assert len([1 for g in result.value["entities"] if g["fields"]["decision"]["value"] is None])==1


@pytest.mark.parametrize("failure",["undeclared","unknown_role","different","non_key","repeated","conflicting_request",
                                     "measured_id","omitted_source","ambiguous","limited_scope","denied"])
def test_incomplete_vote_must_not_invent_or_expand_authority(tmp_path,failure):
    cfg=_district_votes(tmp_path)
    text="把初审和复核按严格多数合并，保留冲突和来源证据。"
    proposed=bind("fuse",["dept","judge"],bindings={"dept":["num"],"judge":["serial"]},
                  measures={"decision":["verdict","decision"]})
    if failure=="undeclared":cfg.sources["judge"].columns["site"]=None
    if failure=="unknown_role":cfg.sources["dept"].columns["num"]=None
    if failure=="different":cfg.sources["judge"].columns["site"]="employee"
    if failure=="non_key":proposed["bindings"]["dept"]=["verdict"]
    if failure=="repeated":proposed["bindings"]["judge"]=["serial","serial"]
    if failure=="ambiguous":cfg.sources["dept"].columns["unit"]="serial"
    if failure=="measured_id":
        proposed["bindings"]={"dept":["num","unit"],"judge":["serial","site"]}
        proposed["measures"]["decision"][1]="serial"
    if failure=="omitted_source":
        cfg.sources["panel"]=cfg.sources["judge"].model_copy(update={"label":"财务","table":"finance"})
        text="把初审、复核和财务按严格多数合并，保留冲突和证据。"
        proposed["bindings"]={"dept":["num","unit"],"judge":["serial","site"]}
    if failure=="conflicting_request":text+="单号全局唯一，不分地点。"
    if failure=="limited_scope":text="按严格多数合并两份结论，保留证据。"
    if failure=="denied":cfg.allow_row_tables=False
    script=Script(proposed,{"action":"review","sources":[]})
    result=execute(tmp_path,cfg,text,script)
    assert result.status in ("review","blocked") and not result.value
    assert not result.planning["performed"]
    if failure!="denied":
        assert all("completed_declared_keys" not in r for r in script.receipts)


def _eligible_credits(tmp_path):
    sqlfile(tmp_path/"cash.db","""
        CREATE TABLE docs (shop TEXT, no TEXT, lodged TEXT, deposit INT);
        INSERT INTO docs VALUES ('A','1','2026-01-02',80),('A','2','2026-01-21',130),
        ('B','1','2026-01-03',50),('B','2','2025-12-03',30);
        CREATE TABLE transfers (office TEXT, ref TEXT, rev INT, booked TEXT, credit INT);
        INSERT INTO transfers VALUES ('A','1',1,'2026-01-14',11),('A','1',2,'2026-03-25',11),
        ('B','1',1,'2026-01-08',35),('B','2',1,'2026-01-10',30);
    """)
    head=table("cash.db","docs","shop","no","lodged","deposit")
    head.update(primary=["shop","no"],labels={"shop":"门店","no":"单号","lodged":"申请日"})
    child=table("cash.db","transfers","office","ref","rev","booked","credit")
    child.update(primary=["office","ref","rev"],labels={"office":"门店","ref":"单号","booked":"到账日"})
    return LocalWorkspace.model_validate(dict(max_steps=6,sources={"docs":head,"postings":child}))


_ELIGIBLE_REQUEST="跨库按申请日取 2026 年 1 月各门店押金减已退总额。单号只在门店内唯一，没有退款按零计。"
_ELIGIBLE_SQL="""WITH forms AS (SELECT shop,no,deposit FROM docs WHERE lodged>='2026-01-01' AND lodged<'2026-02-01'),
    sums AS (SELECT t.office,t.ref,sum(t.credit) AS paid FROM postings t JOIN forms k
              ON t.office=k.shop AND t.ref=k.no GROUP BY t.office,t.ref)
    SELECT h.shop, SUM(h.deposit)-SUM(COALESCE(s.paid,0)) AS due FROM forms h
    LEFT JOIN sums s ON s.office=h.shop AND s.ref=h.no GROUP BY h.shop ORDER BY h.shop"""


def test_protect_parent_rows_but_not_irrelevant_child_keys(tmp_path):
    cfg=_eligible_credits(tmp_path)
    scripted=Script(bind("investigate",["docs","postings"]),{"sql":_ELIGIBLE_SQL},{"keep":True})
    result=execute(tmp_path,cfg,_ELIGIBLE_REQUEST,scripted)
    assert result.status=="candidate",result.planning
    assert [list(row) for row in result.value["rows"]]==[["A",188],["B",15]]
    first,end=result.value["checks"]["relationships"]
    assert first["cohort_role"]=="detail_prefilter" and first["unmatched_rows"]==1
    assert end["unmatched_rows"]==1 and end["omitted_keys"]==0
    assert "Preserve every qualifying parent" in scripted.prompts[1]


@pytest.mark.parametrize("bad",[
    _ELIGIBLE_SQL.replace("LEFT JOIN sums","JOIN sums"),
    _ELIGIBLE_SQL.replace(" GROUP BY h.shop"," WHERE s.paid>0 GROUP BY h.shop"),
    _ELIGIBLE_SQL.replace("t.office=k.shop AND ",""),
    _ELIGIBLE_SQL.replace("s.office=h.shop AND ",""),
    _ELIGIBLE_SQL.replace("FROM forms h","FROM docs h"),
    _ELIGIBLE_SQL.replace("GROUP BY t.office,t.ref","WHERE t.booked<'2026-02-01' GROUP BY t.office,t.ref"),
    "SELECT t.office,sum(t.credit) FROM postings t JOIN docs d ON t.office=d.shop AND t.ref=d.no GROUP BY t.office",
])
def test_outer_result_still_must_contain_protected_parent_and_every_key(tmp_path,bad):
    cfg=_eligible_credits(tmp_path)
    script=Script(bind("investigate",["docs","postings"]),{"sql":bad},{"abstain":True})
    result=execute(tmp_path,cfg,_ELIGIBLE_REQUEST,script)
    assert result.status=="review" and not result.value,result.planning
    first=result.planning["execution"]["attempts"][0]["shape"]["status"]
    assert first in {"identity_scope","unmatched_parent_loss","additional_calendar_window"}


# Independent theatre data. A filter on an optional relation can be wrong
# even if every station still has a perfectly plausible nonempty total.
def _theatre(tmp_path):
    sqlfile(tmp_path/"shows.db","""
      CREATE TABLE swaps(site TEXT, code TEXT, placed TEXT, PRIMARY KEY(site,code));
      INSERT INTO swaps VALUES ('x','07','2024-03-01'),('y','07','2024-03-05'),
                         ('x','08','2024-03-28'),('y','08','2024-03-22');
      CREATE TABLE usages(building TEXT,doc TEXT,seq INTEGER,at_day TEXT,stage TEXT,qty INTEGER,
                           PRIMARY KEY(building,doc,seq));
      INSERT INTO usages VALUES ('x','07',12,'2024-03-10','成功',3),
            ('x','07',16,'2024-04-14','成功',4),('x','08',13,'2024-03-29','内部敏感码',101),
            ('y','07',12,'2024-03-10','成功',13),('y','08',12,'2024-03-12','成功',70);
      CREATE TABLE rebates(counter TEXT,paper TEXT,sequence_no INT,bonus INT,
                           PRIMARY KEY(counter,paper,sequence_no));
      INSERT INTO rebates VALUES ('x','07',5,32),('x','07',6,32),('x','08',9,20),
            ('y','07',6,1),('y','08',3,94);
    """)
    swaps=table("shows.db","swaps","site","code","placed")
    swaps.update(label="换票单",primary=["site","code"],labels={"site":"门店","code":"换票单号","placed":"提交日"})
    uses=table("shows.db","usages","building","doc","seq","at_day","stage","qty")
    uses.update(label="核销记录",primary=["building","doc","seq"],
                labels={"stage":"核销状态","at_day":"核销日","building":"门店编码","doc":"换票单号","qty":"张数"})
    rebates=table("shows.db","rebates","counter","paper","sequence_no","bonus")
    rebates.update(label="补偿明细",primary=["counter","paper","sequence_no"],
                   labels={"counter":"开单门店","paper":"换票单号","bonus":"积分"})
    return LocalWorkspace.model_validate(dict(sources=dict(swaps=swaps,usages=uses,rebates=rebates),max_steps=6))


_THEATRE_REQUEST="按门店统计换票单数、核销成功的张数和补偿积分。没有发生的计零。"
_THEATRE_SQL="""WITH u AS (
    SELECT building,doc,SUM(qty) AS num FROM usages WHERE stage='成功' GROUP BY building,doc
), r AS (
    SELECT counter,paper,SUM(bonus) AS total FROM rebates GROUP BY counter,paper
)
SELECT s.site,COUNT(*) AS forms,SUM(COALESCE(u.num,0)) AS redeemed,SUM(COALESCE(r.total,0)) AS points
FROM swaps s LEFT JOIN u ON s.site=u.building AND s.code=u.doc
LEFT JOIN r ON s.site=r.counter AND s.code=r.paper GROUP BY s.site ORDER BY s.site"""


@pytest.mark.parametrize("error",["literal","scope","scope_then_literal","filter_alias"])
def test_ordinary_detects_silent_zero_and_multiple_child_ledgers(tmp_path,error):
    cfg=_theatre(tmp_path)
    invalid=_THEATRE_SQL.replace("'成功'","'核销成功'")
    if error=="filter_alias":
        invalid=invalid.replace("WITH u AS","WITH raw AS (SELECT building,doc,qty,stage AS st FROM usages), u AS")
        invalid=invalid.replace("FROM usages WHERE stage=","FROM raw WHERE st=")
    merge=_THEATRE_SQL.replace("counter,paper","paper").replace("s.site=r.counter AND ","")
    plans={"scope":[merge],"literal":[invalid],"scope_then_literal":[merge,invalid],"filter_alias":[invalid]}
    script=Script(bind("investigate",list(cfg.sources)),*({"sql":s} for s in plans[error]),
                  {"sql":_THEATRE_SQL},{"keep":True})
    result=execute(tmp_path,cfg,_THEATRE_REQUEST,script)
    assert result.status=="candidate",result.planning
    assert [list(r) for r in result.value["rows"]]==[["x",2,7,84],["y",2,83,95]]
    proof=result.planning["execution"]
    assert len(proof["detail_key_checks"])==2
    assert len(script.receipts)==3+len(plans[error])
    if "scope" in error:
        assert proof["scope_failures"][0]["reason"]=="missing_key_components"
    if "literal" in error or error=="filter_alias":
        issue=proof["measurement_conflicts"][0]
        assert issue["check"]=="category_qualifier" and issue["observed_part"]=="成功"
        assert issue["matched_full_phrase"] is False and issue["meaning_certified"] is False
    assert all("内部敏感码" not in s for s in script.prompts)


@pytest.mark.parametrize("text",[
    "检查有没有核销成功的记录","比较核销成功率","要核销成功这个原值的总额",
    "找未核销成功的记录","找“核销成功”的条数","剔除核销成功的记录","不含核销成功",
    "核销成功这个代码是否存在","核销成功与否"])
def test_category_hints_do_not_override_an_exact_or_negated_test(tmp_path,text):
    from nexus.harness.business_filters import category_terms
    cfg=_theatre(tmp_path)
    tables=load_tables(cfg,tmp_path)
    observed={t:{"columns":v.fields} for t,v in tables.items()}
    assert not category_terms(text,tables,cfg,{t:t for t in tables},observed)


def test_qualifier_check_respects_physical_codes_and_user_remains_in_charge(tmp_path):
    from nexus.harness.business_filters import category_terms,contradiction
    cfg=_theatre(tmp_path)
    tables=load_tables(cfg,tmp_path)
    aliases={k:"nx_"+k for k in tables}
    sources={aliases[t]:{"columns":v.fields} for t,v in tables.items()}
    def terms():return category_terms(_THEATRE_REQUEST,tables,cfg,aliases,sources)
    assert len(terms())==1
    for stmt in ["SELECT stage='核销成功' AS flag FROM nx_usages",
                 "SELECT qty FROM nx_usages WHERE stage='成功'",
                 "SELECT qty FROM nx_usages WHERE NOT (stage='核销成功')",
                 "SELECT qty FROM nx_usages WHERE stage='核销成功' OR stage='成功'",
                 "SELECT qty FROM nx_usages WHERE doc='核销成功'"]:
        assert contradiction(stmt,_THEATRE_REQUEST,terms(),sources) is None
    tables["usages"].records[0]["data"]["stage"]="核销成功"
    assert not terms()


def test_unverified_category_requires_a_corrected_binding(tmp_path):
    cfg=_theatre(tmp_path)
    script=Script(bind("investigate",list(cfg.sources)),{"sql":_THEATRE_SQL.replace("'成功'","'核销成功'")},
                  {"abstain":True})
    result=execute(tmp_path,cfg,_THEATRE_REQUEST,script)
    assert result.status=="review" and not result.value
    assert "category_qualifier" in script.prompts[2] and "内部敏感码" not in str(result.planning)


_FLOW = "汇总仓库净变动。入库加、领用减，其他方向不计，给出净数量。"
_NET = ("SELECT SUM(CASE WHEN kind='入库' THEN qty WHEN kind='领用' THEN -qty ELSE 0 END) "
        "AS total FROM stock")


def _movements(path):
    sqlfile(path/"stock.db","""
        CREATE TABLE items(id INTEGER PRIMARY KEY, kind TEXT, qty INT, other TEXT);
        INSERT INTO items VALUES (1,'入库',10,'领用'),(2,'领用',4,'入库'),(3,'入库',2,'敏感方向'),
            (4,'私有枚举',72,'无效');
    """)
    source=table("stock.db","items","id","kind","qty")
    source.update(label="仓库收发",primary=["id"],labels={"kind":"出入方向","qty":"数量"})
    return LocalWorkspace.model_validate(dict(sources=dict(stock=source),max_steps=6))


@pytest.mark.parametrize("bad",[
    _NET.replace("入库","收").replace("领用","发"),
    _NET.replace("入库","进"),
    _NET.replace("入库","领用").replace("kind='领用' THEN -","kind='入库' THEN -"),
    "WITH t AS (SELECT kind AS flag,qty FROM stock) SELECT SUM(CASE flag WHEN 'I' THEN qty "
    "WHEN 'O' THEN -qty ELSE 0 END) AS total FROM t",
])
def test_explicit_flow_directions_guard_silent_zero_and_swapped_signs(tmp_path,bad):
    cfg=_movements(tmp_path)
    s=Script(bind("query",["stock"]),{"sql":bad},{"sql":_NET},{"keep":True})
    result=execute(tmp_path,cfg,_FLOW,s)
    assert result.status=="candidate" and result.value["rows"]==[(8,)]
    assert "signed_categories" in s.prompts[2]
    assert all(secret not in str(s.prompts)+str(result.planning) for secret in ("私有枚举","敏感方向"))


def test_explicit_flow_directions_fail_closed_when_not_repaired(tmp_path):
    cfg=_movements(tmp_path)
    bad=_NET.replace("入库","收").replace("领用","发")
    s=Script(bind("query",["stock"]),{"sql":bad},{"keep":True},{"abstain":True},{"abstain":True})
    result=execute(tmp_path,cfg,_FLOW,s)
    assert result.status=="review" and not result.value


def test_explicit_flow_directions_accept_only_exact_unambiguous_user_roles(tmp_path):
    from nexus.harness.business_filters import signed_terms, contradiction
    cfg=_movements(tmp_path)
    tables=load_tables(cfg,tmp_path)
    visible={"stock":{"columns":tables["stock"].fields}}
    def terms(q):return signed_terms(q,tables,cfg,{"stock":"stock"},visible)
    for text in ("检查原值，甲加、乙减。","不要入库加、领用减。","领用减、退回加。",
                 "入库增加，领用减少。","只算入库加、领用减的笔数。","入库加、领用减。领用加、入库减。"):
        assert not terms(text)
    matches=terms(_FLOW)
    assert len(matches)==1
    for sql in (_NET,_NET.replace("kind","other"),_NET.replace("THEN -qty","THEN qty"),
                "SELECT COUNT(*) FROM stock WHERE kind='没有的状态'",
                "SELECT SUM(CASE WHEN kind='入' THEN qty WHEN kind='出' THEN -id END) FROM stock"):
        assert contradiction(sql,_FLOW,[],visible,signed=matches) is None
    assert not terms("出库加、入库减。")


@pytest.mark.parametrize("case",["different_site","ambiguous_role","uncovered","unknown","no_role","distinct"])
def test_qualified_paths_are_not_inferred_from_coverage_alone(tmp_path,case):
    from nexus.harness.scoped_groups import detail_paths,local_numbers
    cfg=_theatre(tmp_path)
    tables=load_tables(cfg,tmp_path)
    text=_THEATRE_REQUEST
    if case=="different_site":cfg.sources["usages"].labels["building"]="代售门店"
    if case=="ambiguous_role":cfg.sources["usages"].labels["doc"]="备用换票单号"
    if case=="uncovered":tables["usages"].records[1]["data"]["doc"]="00"
    if case=="unknown":cfg.sources["usages"].labels.pop("doc")
    if case=="no_role":cfg.sources["swaps"].labels.pop("site")
    if case=="distinct":text="按原始编号去重，不分门店。"+text
    aliases={t:t for t in tables}
    ids=local_numbers(cfg,tables,aliases,text)
    extra=detail_paths(cfg,tables,aliases,ids,[])
    assert "usages" not in [p["detail"] for p in extra]


def test_calendar_for_document_not_latest_linked_event(tmp_path):
    cfg=_theatre(tmp_path)
    valid="""WITH rated AS (SELECT building,doc,qty,ROW_NUMBER() OVER(
    PARTITION BY building,doc ORDER BY at_day DESC,seq DESC) AS pos FROM usages WHERE stage='成功')
    SELECT s.site,SUM(r.qty) AS total FROM swaps s JOIN rated r ON s.site=r.building AND s.code=r.doc
    WHERE s.placed>='2024-03-01' AND s.placed<'2024-04-01' AND r.pos=1 GROUP BY s.site ORDER BY s.site"""
    invalid=valid.replace("stage='成功'","stage='成功' AND at_day<'2024-04-01'")
    script=Script(bind("investigate",["swaps","usages"]),{"sql":invalid},{"sql":valid},{"keep":True})
    result=execute(tmp_path,cfg,"看 2024 年 3 月提交的换票单，按核销日排序，取每张单最新一笔成功的核销。"
                  "同日按流水递减。按门店汇总张数。",script)
    assert result.status=="candidate",result.planning
    assert [list(r) for r in result.value["rows"]]==[["x",4],["y",83]]
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="additional_calendar_window"


@pytest.mark.parametrize("text",[
    "按核销日排序，查去年提交的最新记录","2024 年 3 月提交的换票单，核销也要在3月，按核销日排序挑最新的。",
    "看2024年3月提交的单子和同期核销，按核销日排序挑第一笔。",
    "2024 年 3 月提交的换票单，按核销日分组", "2024年5月之前提交的换票单按核销日排序取最新",
    "2024年提交的换票单和2025年核销的，取最新，按核销日判断"])
def test_skip_ambiguous_period_or_two_requested_windows(text):
    from nexus.harness.measure_guard import calendar_scope
    labels={"m":{"columns":{"a":"提交日"}},"e":{"columns":{"b":"核销日"}}}
    assert calendar_scope(text,labels,labels) is None


def _vote_planning():
    return bind("fuse",["dept","judge"],bindings={"dept":["num","unit"],"judge":["serial","site"]},
                measures={"result":["verdict","decision"]})


@pytest.mark.parametrize("mode",["complete","again","disallowed","extra_voter","extra_measure","wrong_role",
                                  "refuse","anonymous","exception","limit","missing","substitute"])
def test_one_schema_only_recheck_cannot_promote_review_without_valid_consensus(tmp_path,mode):
    cfg=_district_votes(tmp_path)
    text="请合并初审和复核的判定，每方一票，按严格多数表决，保留证据和冲突。"
    proposal=_vote_planning()
    if mode=="disallowed":cfg.allow_row_tables=False
    if mode=="extra_voter":cfg.sources["panel"]=cfg.sources["judge"].model_copy(update={"label":"财务","table":"finance"})
    if mode=="wrong_role":cfg.sources["dept"].columns["unit"]="building"
    if mode=="extra_measure":proposal["measures"]["other"]=["verdict","decision"]
    if mode=="substitute":proposal=bind("query",["dept"])
    if mode=="refuse":text+="我不确定每个网点是不是单独编号。"
    if mode=="anonymous":text=text.replace("初审和复核","两边")
    if mode=="exception":text+="有特殊情况时以初审优先。"
    if mode=="limit":cfg.max_steps=1
    if mode=="missing":cfg.sources["dept"].columns["unit"]=None
    if mode=="again":proposal=bind("review",[])
    script=Script(bind("review",[]),proposal)
    result=execute(tmp_path,cfg,text,script)
    if mode=="complete":
        assert result.status=="candidate" and result.value["merged"]==2 and result.value["conflicts"]==1
        assert len(result.value["collisions"])==1 and result.planning["performed"]==["fuse"]
        assert all('"book"' not in p and "defer" not in p for p in script.prompts)
    else:
        assert result.status in {"blocked","review"} and not result.value and not result.planning["performed"]
    assert len(script.prompts)==(2 if mode in {"complete","again","extra_measure","substitute"} else 1)


@pytest.mark.parametrize("s,expected",[
    ("按单位统计，只给申请单数和开销合计，按单位升序。",True),
    ("请按处室降序仅提供单数和总额。",True),
    ("生成统计表，按单位升序只给总额。",False),("按部门统计，每个部门一行，只给总额，按部门排序。",False),
    ("按部门统计，只给总额，按部门排序并保存。",False),("只给我按门店升序的单据明细。",False)])
def test_ordered_rollup_vs_stored_asset(s,expected):
    from nexus.harness.ordinary import _rollup_question
    assert _rollup_question(s)==expected


@pytest.mark.parametrize("include_amount",[True,False])
def test_repetition_keeps_full_parent_path_in_feedback(tmp_path,include_amount):
    cfg=_eligible_credits(tmp_path)
    cfg.max_steps=6
    query="按申请日，统计2026年1月申请的单据数、押金和退款合计，没有退款按零计，按门店升序列出。单号在门店内有效。"
    bad="""SELECT d.shop,COUNT(*) AS n,SUM(d.deposit) AS total,SUM(COALESCE(t.credit,0)) AS refunded FROM docs d LEFT JOIN postings t
    ON d.shop=t.office AND d.no=t.ref WHERE d.lodged>='2026-01-01' AND d.lodged<'2026-02-01'
    GROUP BY d.shop ORDER BY d.shop"""
    good="""WITH paid AS (SELECT office,ref,SUM(credit) AS amt FROM postings GROUP BY office,ref)
    SELECT d.shop,COUNT(*) AS n,SUM(d.deposit) AS total,SUM(COALESCE(t.amt,0)) AS refunded FROM docs d LEFT JOIN paid t
    ON d.shop=t.office AND d.no=t.ref WHERE d.lodged>='2026-01-01' AND d.lodged<'2026-02-01'
    GROUP BY d.shop ORDER BY d.shop"""
    expected=[["A",2,210,22],["B",1,50,35]]
    if not include_amount:
        query=query.replace("、押金","")
        bad=bad.replace("SUM(d.deposit) AS total,","")
        good=good.replace("SUM(d.deposit) AS total,","")
        expected=[["A",2,22],["B",1,35]]
    script=Script(bind("investigate",["docs","postings"]),{"sql":bad},{"sql":bad},{"sql":good},{"keep":True})
    result=execute(tmp_path,cfg,query,script)
    assert result.status=="candidate",result.planning
    assert [list(row) for row in result.value["rows"]]==expected
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]==(
        "duplicated_parent_amount" if include_amount else "identity_scope")
    assert "measured_paths" in script.prompts[3] and "Change its structure" in script.prompts[3]
