"""User-declared grain and arithmetic are checked after real execution planning."""
import json
import sqlite3
from types import SimpleNamespace

import pytest

from nexus.harness.local import LocalWorkspace,_local_scope
from nexus.harness.databases import load_tables
from nexus.harness.ordinary import run
from nexus.harness.measure_claims import contradicts,requested_measures,supporting_lookups


def sample(tmp_path):
    db=sqlite3.connect(tmp_path/"guest.sqlite")
    try:
        db.executescript("""
            CREATE TABLE rooms(site TEXT, room TEXT, stay_day TEXT, units INTEGER);
            INSERT INTO rooms VALUES ('S1','001','2025-10-01',2), ('S1','002','2025-10-01',3),
                                    ('S1','003','2025-10-02',1), ('S2','002','2025-10-02',3);
            CREATE TABLE fees(branch TEXT, price INTEGER);
            INSERT INTO fees VALUES ('S1',105),('S2',29);
            CREATE TABLE locations(site_id TEXT,district TEXT);
            INSERT INTO locations VALUES ('S1','Zulu'),('S2','Nova');
        """)
    finally:
        db.close()
    fields={"rooms":["site","room","stay_day","units"],"fees":["branch","price"],
            "locations":["site_id","district"]}
    cfg=LocalWorkspace.model_validate(dict(max_steps=6,sources={
        k:dict(file="guest.sqlite",table=k,columns=dict.fromkeys(v),
               primary=v[:3] if k=="rooms" else v[:1]) for k,v in fields.items()}))
    return cfg,load_tables(cfg,tmp_path)


class Script:
    model=SimpleNamespace(model="test")
    def __init__(self,*steps):
        self.receipts=[]
        self.prompts=[]
        self.sequence=iter(steps)
    def __call__(self,messages):
        self.receipts.append({})
        self.prompts.append(json.dumps(messages,ensure_ascii=False))
        return json.dumps(next(self.sequence)),"stop",len(self.receipts)


TASK="按房晚统计各店间夜数和费用，用数量乘单价，保留整数。跨库只输出 site、n、fees_total。"
PLAN=dict(action="investigate",sources=["rooms","locations","fees"])
SQL=("SELECT r.site, COUNT(*) AS n, SUM(r.units*f.price) AS fees_total FROM rooms AS r "
     "JOIN fees AS f ON f.branch=r.site GROUP BY r.site ORDER BY r.site")


def test_two_different_technical_counterexamples_then_clean_answer(tmp_path):
    cfg,tables=sample(tmp_path)
    script=Script(PLAN,dict(sql=SQL.replace("COUNT(*)","COUNT(DISTINCT r.stay_day)")),
                  dict(sql=SQL.replace(" AS fees_total","/100 AS fees_total")),dict(sql=SQL),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),TASK,script)
    assert result.status=="candidate" and result.value["rows"]==[("S1",3,630),("S2",1,87)]
    assert result.value["lineage"]["source_tables"]==["fees","rooms"]
    proof=result.planning["execution"]
    assert proof["inputs_considered"]==PLAN["sources"]
    assert list(proof["optional_lookups"])==["locations"]
    assert proof["measurement_conflicts"]==[dict(check="entity_day",repeated_date_groups=1),
                                           dict(check="direct_product",extra_factor_detected=True)]
    assert "repeated_date_groups" in script.prompts[2] and "extra_factor_detected" in script.prompts[3]
    assert not any(v in str(script.prompts) for v in ["Zulu","Nova","S1","S2"])
    assert result.planning["published"] is False and result.planning["source_writes"]==0


def test_measurement_guard_does_not_return_or_choose_an_unsafe_incumbent(tmp_path):
    cfg,tables=sample(tmp_path)
    script=Script(PLAN,dict(sql=SQL.replace("COUNT(*)","COUNT(DISTINCT r.stay_day)")),dict(abstain=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),TASK,script)
    assert result.status=="review" and result.value is None and result.reason=="measurement_conflict"


@pytest.mark.parametrize("mention",["locations","district","具体区域","site_id","所有表","必须关联",
                                    "全部3个数据源","访问权限","all 3 tables","all three sources全部使用",
                                    "every table","all the sources","ACL授权"])
def test_cannot_drop_explicit_source_or_enrichment(tmp_path,mention):
    cfg,tables=sample(tmp_path)
    cfg.sources["locations"].labels={"district":"具体区域"}
    request=TASK+"并核对"+mention
    assert not supporting_lookups(cfg,tables,SimpleNamespace(**PLAN),request,[])
    result=run(cfg,tmp_path,tables,_local_scope(cfg),request,Script(PLAN,dict(sql=SQL),dict(abstain=True)))
    assert result.status=="review" and result.value is None
    assert result.planning["execution"]["attempts"][0]["shape"]["status"]=="source_coverage"


def test_do_not_drop_export_or_permission_sources(tmp_path):
    cfg,tables=sample(tmp_path)
    task=SimpleNamespace(**PLAN)
    assert not supporting_lookups(cfg,tables,task,"统计各门店间夜数",[])
    assert not supporting_lookups(cfg,tables,task,TASK,[dict(source="locations")])
    short={name:tables[name] for name in ("rooms","locations")}
    assert not supporting_lookups(cfg,short,task,TASK,[])
    tables["locations"].records.pop()
    assert not supporting_lookups(cfg,tables,task,TASK,[])


@pytest.mark.parametrize("expr,wrong",[
    ("SUM(amount * rate) / 10",True),
    ("SUM(CAST(amount AS BIGINT) * rate * 0.001)",True),
    ("CAST(SUM(amount * rate) * 1000 AS BIGINT)",True),
    ("SUM(amount / 100 * rate)",True),
    ("SUM(amount * rate)",False),
    ("SUM(amount * rate), SUM(amount)/100",False),
    ("SUM(amount * rate) + 1000",False),
    ("SUM(amount) * 10",False)])
def test_hidden_numerical_scale_on_the_same_multiplication_path(expr,wrong):
    claims=requested_measures("直接用开票数量乘结算单价")
    assert claims==["direct_product"]
    assert bool(contradicts(claims,"SELECT "+expr+" FROM t",None))==wrong
    assert not requested_measures("用数量乘结算单价，再除以100换算成元")
    assert not requested_measures("按要求列出不同的日期和每月设备日数")
    assert not requested_measures("按月统计自然日数")


def test_day_count_not_rejected_if_groups_are_already_unique(tmp_path):
    cfg,tables=sample(tmp_path)
    answer="SELECT site, room, COUNT(DISTINCT stay_day) AS n FROM rooms GROUP BY 1,2 ORDER BY site,room"
    script=Script(dict(action="query",sources=["rooms"]),dict(sql=answer),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),"按门店、房间统计间夜数",script)
    assert result.status=="candidate" and len(result.value["rows"])==4


@pytest.mark.parametrize("text",["同一天重复使用只计一次。","每台设备每天多次开机只算一次",
                                 "Count each user once per calendar day.", "同日重复去重"])
def test_once_a_day_rejects_instant_counterexample_with_real_membership(tmp_path,text):
    cfg,tables=sample(tmp_path)
    for r,v in zip(tables["rooms"].records,["2025-10-01 08:04:11","2025-10-01 09:03:00",
                                          "2025-10-02 09:00:00","2025-10-02 10:00:01"]):
        r["data"]["stay_day"]=v
    # Same room, two instants in one day. A second site is a different group.
    tables["rooms"].records[1]["data"]["room"]="001"
    first="SELECT site,count(DISTINCT (room,stay_day)) AS n FROM rooms GROUP BY 1 ORDER BY 1"
    fixed=first.replace("room,stay_day","room,CAST(stay_day AS DATE)")
    script=Script(dict(action="query",sources=["rooms"]),dict(sql=first),dict(sql=fixed),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),text,script)
    assert result.status=="candidate" and result.value["rows"]==[("S1",2),("S2",1)]
    assert result.planning["execution"]["measurement_conflicts"]==[dict(check="once_daily",multiple_instant_groups=1)]
    assert "multiple_instant_groups" in script.prompts[2] and "08:04:11" not in script.prompts[2]


@pytest.mark.parametrize("text",["分别计算每次开机","每台设备每天多次开机都要分别计算。",
                                 "不要按天去重。","每个营业日只计一次","每个站的总额", "Count every event."])
def test_per_event_does_not_trigger_instant_check(text):
    assert "once_daily" not in requested_measures(text)


def locations(tmp_path):
    with sqlite3.connect(tmp_path/"assets.sqlite") as db:
        db.executescript("""
        CREATE TABLE sales (branch TEXT, order_ref TEXT, agent TEXT);
        INSERT INTO sales VALUES ('east','0005','RA'), ('east','0006','LB'),
                                 ('west','0005','LB'), ('west','0006','RA');
        CREATE TABLE roster (unit TEXT, tag TEXT, zone TEXT);
        INSERT INTO roster VALUES ('east','RA','south'),('east','LB','north'),
                                  ('west','LB','south'),('west','RA','north');
        CREATE TABLE fees (loc TEXT, receipt TEXT, line INT, amount INT);
        INSERT INTO fees VALUES ('east','0005',1,8),('east','0005',2,8),('east','0006',1,9),
                                ('west','0005',1,5),('west','0006',1,4);
        CREATE TABLE activity (office TEXT, printer TEXT, when_used TEXT);
        INSERT INTO activity VALUES ('east','m','2026-01-01 08:10'),('west','m','2026-01-01 08:10'),
                                     ('east','n','2026-01-01 08:10');
        CREATE TABLE outage (department TEXT, device TEXT, down_at TEXT, up_at TEXT);
        INSERT INTO outage VALUES ('east','m','2026-01-01 08:00','2026-01-01 09:00'),
                                  ('west','m','2026-01-01 11:00','2026-01-01 12:00'),
                                  ('west','n','2026-01-01 12:00','2026-01-01 14:00');
        """)
    spec={"sales":"branch order_ref agent","roster":"unit tag zone","fees":"loc receipt line amount",
          "activity":"office printer when_used","outage":"department device down_at up_at"}
    cfg=LocalWorkspace.model_validate(dict(max_steps=6,sources={
        k:dict(file="assets.sqlite",table=k,columns=dict.fromkeys(v.split()),
               primary=v.split()[:2] if k in ("sales","roster") else []) for k,v in spec.items()}))
    return cfg,load_tables(cfg,tmp_path)


HIDDEN_ZERO="""WITH payments AS (SELECT l.zone,SUM(i.amount) AS money FROM fees i
                JOIN roster l ON i.loc=l.unit AND i.receipt=l.tag GROUP BY l.zone),
                cover AS (SELECT r.zone FROM sales s JOIN roster r ON s.branch=r.unit AND s.agent=r.tag
                GROUP BY r.zone)
                SELECT c.zone,coalesce(p.money,0) AS money FROM cover c LEFT JOIN payments p ON c.zone=p.zone
                ORDER BY c.zone"""
ACCOUNT="""SELECT r.zone,SUM(COALESCE(p.amount,0)) AS money FROM sales s INNER JOIN roster r
           ON s.branch=r.unit AND s.agent=r.tag LEFT JOIN fees p ON s.branch=p.loc AND s.order_ref=p.receipt
           GROUP BY r.zone ORDER BY r.zone"""


def test_empty_branch_is_not_zero_when_proposal_never_matches_any_identifier(tmp_path):
    cfg,tables=locations(tmp_path)
    plan=dict(action="investigate",sources=["sales","roster","fees"])
    script=Script(plan,dict(sql=HIDDEN_ZERO),dict(sql=ACCOUNT),dict(keep=True))
    response=run(cfg,tmp_path,tables,_local_scope(cfg),"跨库按区域汇总销售额，没有流水按零计。",script)
    assert response.status=="candidate" and response.value["rows"]==[("north",13),("south",21)]
    q,=response.planning["execution"]["measurement_conflicts"]
    assert q["check"]=="disconnected_measure" and q["raw_common_values"]==0
    assert q["meaning_certified"] is False
    assert [(p["source"],p["target"]) for p in q["technical_possibility"]]==[("fees","sales"),("sales","roster")]
    assert "0005" not in str(script.prompts) and "south" not in str(script.prompts)


@pytest.mark.parametrize("variant",["null","leading_zero","multiple","optional","no_bridge","left_join",
                                    "permitted_unmatched","namespace","no_equality","repeated_parent"])
def test_disjointness_does_not_create_a_relationship(tmp_path,variant):
    from nexus.harness.path_evidence import disconnected
    cfg,t=locations(tmp_path)
    t={k:t[k] for k in ["sales","roster","fees"]}
    sql=HIDDEN_ZERO
    req="Compute total, including zero."
    if variant=="null":t["fees"].records[0]["data"]["receipt"]=None
    if variant=="leading_zero":t["fees"].records[0]["data"]["receipt"]="5"
    if variant=="multiple":
        t["fees"].fields["twin"]=t["fees"].fields["receipt"]
        for v in t["fees"].records:v["data"]["twin"]=v["data"]["receipt"]
    if variant=="optional":sql=sql.replace("i.receipt=l.tag","i.receipt=l.tag OR l.zone IS NULL")
    if variant=="no_bridge":del t["sales"]
    if variant=="left_join":sql=sql.replace("JOIN roster l","LEFT JOIN roster l")
    if variant=="permitted_unmatched":req="List unmatched records"
    if variant=="namespace":t["fees"].fields["receipt"]=t["fees"].fields["receipt"].model_copy(update={"namespace":"holder"})
    if variant=="no_equality":sql=sql.replace("i.receipt=l.tag","lower(i.receipt)=l.tag")
    if variant=="repeated_parent":t["sales"].records[-1]["data"]=t["sales"].records[0]["data"]
    assert not disconnected(sql,cfg,t,{k:k for k in t},req)


INTERVAL="""SELECT a.office,count(*) AS n FROM activity a LEFT JOIN outage b
    ON a.printer=b.device AND a.when_used>=b.down_at AND a.when_used<b.up_at
    WHERE b.device IS NULL GROUP BY a.office ORDER BY a.office"""


def test_detect_service_windows_from_other_owners_before_exclusion(tmp_path):
    cfg,tables=locations(tmp_path)
    fix=INTERVAL.replace("ON a.printer","ON a.office=b.department AND a.printer")
    plan=dict(action="investigate",sources=["activity","outage"])
    script=Script(plan,dict(sql=INTERVAL),dict(sql=fix),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),"各分店设备编号跨分店会重号，排除停机时段统计各分店印量。",script)
    assert result.status=="candidate" and result.value["rows"]==[("east",1),("west",1)]
    issue,=result.planning["execution"]["measurement_conflicts"]
    assert issue["cross_scope_pairs"]==1 and issue["different_scopes"]==2
    assert "cross_partition_interval" in script.prompts[2] and "west" not in script.prompts[2]


@pytest.mark.parametrize("variant",["no_local_scope","ambiguous","aligned","unaligned","no_contradiction","negative"])
def test_scope_contradiction_must_be_real(tmp_path,variant):
    from nexus.harness.path_evidence import interval_leak
    cfg,tables=locations(tmp_path)
    q=INTERVAL
    msg="设备编号跨分店会重号"
    if variant=="no_local_scope":msg="遵循企业统一设备编号"
    if variant=="negative":msg+="，本次不区分分店"
    if variant=="aligned":q=q.replace("ON a.printer","ON a.office=b.department AND a.printer")
    if variant=="unaligned":tables["activity"].records[0]["data"]["office"]="elsewhere"
    if variant=="ambiguous":
        a=tables["activity"]
        a.fields["extra"]=a.fields["office"]
        for r in a.records:r["data"]["extra"]=r["data"]["office"]
    count=[]
    assert not interval_leak(q,tables,{k:k for k in tables},msg,lambda q:count.append(q) or 0)
    assert len(count)==int(variant=="no_contradiction")


@pytest.mark.parametrize("question",[
    "生成按月的对账表，只返回日期、总额，按日期升序。",
    "按门店汇总写入目标表，只输出名称、金额，按金额降序。",
    "按月统计每个项目一行，只列出项目和次数，按项目升序。",
    "按组统计，只列名称。",
    "Create a new dataset of totals, return only name and total, sorted by name",
    "只输出排名第一的医院名称，按年度升序",
])
def test_rollup_intent_preserves_tables_grains_and_nongrouped_readers(question):
    from nexus.harness.ordinary import _rollup_question
    assert not _rollup_question(question)


def test_report_columns_keep_grain_checks_and_use_all_sources(tmp_path):
    cfg,tables=locations(tmp_path)
    command="按区域汇总收款，没有流水按零计。只输出 zone、money，按区域升序。"
    plan=dict(action="build",sources=["sales","roster","fees"],columns=["zone","money"],grain=["zone"])
    script=Script(plan,dict(sql=ACCOUNT),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),command,script)
    assert result.status=="candidate" and result.planning["selected"]=="investigate"
    assert result.planning["requested_rollup"]["proposed"]=="build"
    assert result.planning["execution"]["retained_output_contract"]
    assert not result.value["checks"]["violations"]
    assert not result.value["checks"]["grain"]["repeated"]
    assert result.value["rows"]==[("north",13),("south",21)]
    assert result.value["lineage"]["source_tables"]==["fees","roster","sales"]
    as_asset=run(cfg,tmp_path,tables,_local_scope(cfg),"生成对账月表，"+command,
                 Script(plan,dict(sql=ACCOUNT),dict(keep=True)))
    assert as_asset.planning["selected"]=="build" and "requested_rollup" not in as_asset.planning
    bad=run(cfg,tmp_path,tables,_local_scope(cfg),command,
            Script(plan,dict(sql="SELECT zone, count(*) AS money FROM roster GROUP BY zone"),dict(abstain=True)))
    assert bad.status!="candidate" and not bad.value


def test_retained_path_is_a_scoped_hypothesis_not_an_authorization(tmp_path):
    cfg,t=locations(tmp_path)
    # One additional record in an existing directory group. No related payment.
    t["sales"].records.append(dict(t["sales"].records[0],data=dict(branch="east",order_ref="0016",agent="RA")))
    ask=Script(dict(action="investigate",sources=["sales","roster","fees"]),dict(abstain=True))
    result=run(cfg,tmp_path,t,_local_scope(cfg),"按区域合计，没有流水按零计",ask)
    path=result.planning["execution"]["retained_chain"]
    assert path["without_raw_details"]==1 and path["meaning_certified"] is False
    assert [t["target"] for t in path["possibility"]]==["sales","roster"]
    assert "Measured candidate chain" in ask.prompts[1]
    assert "0016" not in str(ask.prompts)
    assert result.status=="review" and result.value is None


@pytest.mark.parametrize("variant",["missing","competing","two","partial","unmatched","forced","reversal","alias"])
def test_reject_chain_advice_without_a_unique_scoped_path(tmp_path,variant):
    from nexus.harness.path_evidence import retained_chain
    cfg,all_tables=locations(tmp_path)
    tables={k:all_tables[k] for k in ("sales","roster","fees")}
    tables["sales"].records.append(dict(tables["sales"].records[0],data=dict(branch="east",order_ref="0016",agent="RA")))
    question="按区汇总收款"
    if variant=="missing":tables["fees"].records[0]["data"]["receipt"]=None
    if variant=="competing":
        tables["sales"].fields["candidate"]=tables["sales"].fields["agent"]
        for r in tables["sales"].records:r["data"]["candidate"]=r["data"]["agent"]
    if variant=="two":del tables["roster"]
    if variant=="partial":tables["fees"].records[-1]["data"]["receipt"]="unreferenced"
    if variant=="forced":question+="仅用两张表直接匹配"
    if variant=="unmatched":question="只查找未到账的记录"
    if variant=="reversal":tables["sales"].records.pop()
    aliases={t:t for t in tables}
    if variant=="alias":aliases["sales"]="roster"
    assert not retained_chain(cfg,tables,aliases,question)


DIRECTORY="统计各区已出库订单的单数和运费，只输出 region、orders、charges，按区域升序。"


def dispatch_scope(location):
    with sqlite3.connect(location/"logistics.sqlite") as db:
        db.executescript("""
            CREATE TABLE orders(region TEXT,doc TEXT,firm TEXT,units INTEGER);
            INSERT INTO orders VALUES ('A','100','b',7),('A','101','c',9),
              ('B','100','b',3),('B','101','c',5),('B','102','c',6);
            CREATE TABLE firms(branch TEXT, firm_code TEXT, district TEXT);
            INSERT INTO firms VALUES ('A','b','Red'),('A','c','Blue'),('B','b','Green'),('B','c','Blue');
            CREATE TABLE dispatch(office TEXT,document TEXT,charges INTEGER);
            INSERT INTO dispatch VALUES ('A','100',10),('A','101',12),('B','100',50),
              ('B','101',20),('B','102',30);
        """)
    declared=dict(orders="region doc firm units",firms="branch firm_code district",dispatch="office document charges")
    cfg=LocalWorkspace.model_validate(dict(max_steps=5,sources={
        k:dict(file="logistics.sqlite",table=k,columns=dict.fromkeys(cols.split()),
               primary=cols.split()[:2] if k!="dispatch" else []) for k,cols in declared.items()}))
    cfg.sources["firms"].labels={"district":"承运片区"}
    return cfg,load_tables(cfg,location)


def test_scoped_directory_is_not_a_required_relationship_for_a_regional_count(tmp_path):
    cfg,t=dispatch_scope(tmp_path)
    proposal=dict(action="investigate",sources=list(t))
    answer=("SELECT o.region, COUNT(*) AS orders, SUM(d.charges) AS charges FROM orders o "
            "JOIN dispatch d ON o.region=d.office AND o.doc=d.document GROUP BY o.region ORDER BY o.region")
    script=Script(proposal,dict(sql=answer),dict(keep=True))
    result=run(cfg,tmp_path,t,_local_scope(cfg),DIRECTORY,script)
    assert result.status=="candidate"
    assert result.value["rows"]==[("A",2,22),("B",3,100)]
    assert result.value["lineage"]["source_tables"]==["dispatch","orders"]
    plan=result.planning["execution"]
    assert set(plan["inputs_considered"])==set(t) and "firms" not in plan["inputs_used"]
    hint=plan["optional_lookups"]["firms"]
    assert hint["reference_keys"]==4 and hint["meaning_certified"] is False
    assert all(k not in str(script.prompts) for k in ["Green","Red","Blue"])


@pytest.mark.parametrize("extra",["必须使用","请关联 firms","用承运片区过滤","保留 firm_code","只看 district",
                                  "需要关联","权限核查","三个来源全部明确使用","all sources","每张表"])
def test_explicit_verified_source_or_use_blocks_optional_scoped_lookup(tmp_path,extra):
    cfg,t=dispatch_scope(tmp_path)
    assert not supporting_lookups(cfg,t,SimpleNamespace(**PLAN),DIRECTORY+extra,[])


@pytest.mark.parametrize("conflict",["missing_value","whitespace","unused_keys","security","ambiguous",
                                     "other_scope","typed","no_owner","protected_rule","two_possible","renamed",
                                     "omitted_scope","duplicate","different_namespace"])
def test_scoped_directory_keeps_uncertain_and_protected_references(tmp_path,conflict):
    cfg,t=dispatch_scope(tmp_path)
    question=DIRECTORY
    applied=[]
    if conflict=="missing_value":t["orders"].records[0]["data"]["firm"]=None
    if conflict=="whitespace":t["orders"].records[0]["data"]["firm"]=" b"
    if conflict=="unused_keys":t["orders"].records[0]["data"]["firm"]="c"
    if conflict=="security":cfg.sources["firms"].label="审批权限"
    if conflict=="other_scope":cfg.sources["orders"].primary=["doc","units"]
    if conflict=="protected_rule":applied=[dict(source="firms")]
    if conflict=="ambiguous":
        t["orders"].fields["replica"]=t["orders"].fields["firm"]
        for x in t["orders"].records:x["data"]["replica"]=x["data"]["firm"]
    if conflict=="two_possible":
        t["extra"]=t["orders"]
        cfg.sources["extra"]=cfg.sources["orders"]
    if conflict=="typed":t["firms"].fields["district"]=t["firms"].fields["district"].model_copy(update={"type":"integer"})
    if conflict=="no_owner":cfg.sources["orders"].primary=[]
    if conflict=="renamed":
        t["orders"].fields["person"]=t["orders"].fields.pop("firm")
        for x in t["orders"].records:x["data"]["person"]=x["data"].pop("firm")
    if conflict=="omitted_scope":question=DIRECTORY.replace("region","department")
    if conflict=="duplicate":t["firms"].records.append(t["firms"].records[0])
    if conflict=="different_namespace":t["firms"].fields["branch"]=t["firms"].fields["branch"].model_copy(update={"namespace":"custom"})
    assert not supporting_lookups(cfg,t,SimpleNamespace(**PLAN),question,applied)
