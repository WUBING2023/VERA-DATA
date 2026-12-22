"""Regressions for losing locally scoped identities inside an aggregation."""
from types import SimpleNamespace
import json,sqlite3

import pytest

from nexus.harness.local import LocalWorkspace,_local_scope
from nexus.harness.databases import load_tables
from nexus.harness.ordinary import run
from nexus.harness.local_sql import private_session,materialize,guarded,_run
from nexus.harness.scoped_groups import local_numbers,inspect_groups


TEXT="报检编号只在各个网点内唯一。按片区汇总报检量。"


def inputs(tmp_path):
    db=sqlite3.connect(tmp_path/"checks.db")
    try:
        with db:
            db.executescript("""
                CREATE TABLE checks(office TEXT,form_no TEXT,region TEXT,cost INTEGER,PRIMARY KEY(office,form_no));
                INSERT INTO checks VALUES
                    ('West','A','North',3),('West','B','North',4),
                    ('East','A','North',5),('East','B','North',7),
                    ('East','C','North',9),('Bay','A','South',5);
            """)
    finally:
        db.close()
    schema=dict(file="checks.db",table="checks",columns=dict.fromkeys(["office","form_no","region","cost"]),
                primary=["office","form_no"])
    cfg=LocalWorkspace.model_validate(dict(sources={"checks":schema}))
    return cfg,load_tables(cfg,tmp_path)


@pytest.mark.parametrize("stmt,expected",[
    ("SELECT region, form_no, MAX(cost) FROM checks GROUP BY region, form_no",2),
    ("SELECT region, form_no AS n, SUM(cost) FROM checks GROUP BY 1, 2",2),
    ("SELECT region, form_no AS n, MAX(cost) FROM checks GROUP BY region, n",2),
    ("SELECT region,COUNT(DISTINCT form_no) AS n FROM checks GROUP BY region",2),
    ("SELECT DISTINCT region,form_no FROM checks",2),
    ("SELECT row_number() OVER(PARTITION BY form_no ORDER BY cost DESC) AS seq FROM checks",2),
    ("WITH x(v,n,r) AS (SELECT office,form_no,region FROM checks) SELECT r, n FROM x GROUP BY n,r",2),
    ("WITH x AS (SELECT form_no AS ref,region FROM checks) SELECT ref,COUNT(*) FROM x GROUP BY ref",None),
    ("SELECT region,form_no FROM checks WHERE office='East' GROUP BY region,form_no",0),
    ("SELECT form_no,office,MAX(cost) FROM checks GROUP BY form_no,office","none"),
    ("SELECT office,SUM(cost) AS s FROM checks GROUP BY office","none"),
    ("SELECT region,COUNT(*) AS n FROM checks GROUP BY region","none"),
    ("SELECT region,row_number() OVER(PARTITION BY office,form_no ORDER BY cost) AS rn FROM checks","none"),
    ("SELECT COUNT(DISTINCT (office,form_no)) FROM checks","none")
])
def test_collision_witnesses_on_exact_group_input(tmp_path,stmt,expected):
    cfg,tables=inputs(tmp_path)
    assert not local_numbers(cfg,tables,{"checks":"checks"},"核对订单的数量")
    assert not local_numbers(cfg,tables,{"checks":"checks"},"编号只在网点内唯一，统计跨网点重号的编号。")
    keys=local_numbers(cfg,tables,{"checks":"checks"},TEXT)
    with private_session() as db:
        schema=materialize(db,tables,[],cfg)
        def count(probe):
            return _run(db,guarded(db,probe,schema,aggregate_only=True)[0])[1][0][0]
        sql,_=guarded(db,stmt,schema)
        checks=inspect_groups(sql,keys,count)
        if expected=="none":
            assert checks==[]
        else:
            assert checks[-1]["conflicts"]==expected


def test_proof_reaches_model_and_repaired_answer_is_verified(tmp_path):
    cfg,tables=inputs(tmp_path)
    steps=iter([dict(action="query",sources=["checks"]),
                {"sql":"WITH wrong AS (SELECT region, form_no, MAX(cost) AS net FROM checks "
                       "GROUP BY region, form_no) SELECT region,COUNT(*) AS n FROM wrong GROUP BY region"},
                {"sql":"SELECT region,COUNT(*) AS n FROM checks GROUP BY region ORDER BY region"},{"keep":True}])
    class Model:
        model=SimpleNamespace(model="scripted-test")
        receipts=[]
        prompts=[]
        def __call__(self,messages):
            self.receipts.append({})
            self.prompts.append(json.dumps(messages))
            return json.dumps(next(steps)),"stop",len(self.receipts)
    transport=Model()
    outcome=run(cfg,tmp_path,tables,_local_scope(cfg),TEXT,transport)
    assert outcome.status=="candidate"
    assert outcome.value["rows"]==[("North",5),("South",1)]
    assert outcome.planning["execution"]["local_number_groups"][0]["conflicts"]==2
    assert "local_number_aggregation" in transport.prompts[2]
    assert not any(k in str(transport.prompts) for k in ["North","West","Bay"])


def linked(tmp_path):
    inputs(tmp_path)
    with sqlite3.connect(tmp_path/"checks.db") as db:
        db.executescript("""
            CREATE TABLE charges(site TEXT,ticket TEXT,part INT,fee INT);
            INSERT INTO charges VALUES
              ('West','A',1,30),('West','A',2,30),('East','A',1,1),
              ('East','A',2,0),('Bay','A',1,100);
        """)
    db.close()
    fields={"checks":["office","form_no","region","cost"],"charges":["site","ticket","part","fee"]}
    cfg=LocalWorkspace.model_validate(dict(max_steps=6,sources={
        k:dict(file="checks.db",table=k,columns=dict.fromkeys(v),
               primary=v[:2] if k=="checks" else v[:3]) for k,v in fields.items()}))
    return cfg,load_tables(cfg,tmp_path)


QUESTION="报检单号仅在网点内唯一。按网点统计 North 报检单数量和金额。"
SOURCE=(" FROM checks a LEFT JOIN charges c ON a.form_no=c.ticket AND a.office=c.site ")
QUERY=("SELECT a.office, COUNT(*) FILTER(WHERE a.region='North') AS n, SUM(c.fee) AS amount"+
       SOURCE+"GROUP BY a.office")


@pytest.mark.parametrize("count,metric,where,repeated,other",[
    ("count(*)","sum(c.fee)","",2,1),
    ("count(1)","sum(c.fee)"," WHERE a.office='West'",1,0),
    ("count(a.form_no)","sum(c.fee)"," WHERE a.office='Bay'",0,1),
    ("count(*)","sum(c.fee) FILTER(WHERE a.region='North')","",2,0),
    ("count(*)","sum(CASE WHEN a.region='North' THEN c.fee ELSE 0 END)","",2,0),
    ("COUNT(DISTINCT (a.office,a.form_no))","sum(c.fee)","",None,1),
    ("COUNT(DISTINCT (a.office,a.form_no))","sum(c.fee) FILTER(WHERE a.region='North')","",None,None)
])
def test_count_and_amount_may_disagree_independently(tmp_path,count,metric,where,repeated,other):
    cfg,tables=linked(tmp_path)
    keys=local_numbers(cfg,tables,{"checks":"checks"},QUESTION)
    with private_session() as db:
        schema=materialize(db,tables,[],cfg)
        def probe(sql):
            return _run(db,guarded(db,sql,schema,aggregate_only=True)[0])[1][0][0]
        query=QUERY.replace("COUNT(*)",count).replace("SUM(c.fee)",metric).replace("GROUP BY",where+" GROUP BY")
        sql,_=guarded(db,query,schema)
        checks=inspect_groups(sql,keys,probe,request=QUESTION)
        if repeated is None and other is None:
            assert not checks
        else:
            assert checks[0].get("duplicate_keys")==repeated and checks[0]["amount_rows_outside_count"]==other
            assert checks[0]["conflicts"]==(repeated or other)
        assert not inspect_groups(sql,keys,probe,request=QUESTION+"另外统计明细笔数。")


def test_parent_check_in_real_cte_prevents_unsafe_answer(tmp_path):
    cfg,tables=linked(tmp_path)
    q=("WITH doc AS (SELECT office AS oft, form_no AS parent,region FROM checks) "+
       QUERY.replace("a.office","a.oft").replace("a.form_no","a.parent").replace("FROM checks","FROM doc"))
    fixed=("WITH paid AS (SELECT site,ticket,SUM(fee) AS total FROM charges GROUP BY site,ticket) "
           "SELECT a.office, COUNT(*) AS n, SUM(COALESCE(c.total,0)) AS amount "
           "FROM checks a LEFT JOIN paid c ON a.form_no=c.ticket AND a.office=c.site "
           "WHERE a.region='North' GROUP BY a.office ORDER BY a.office")
    steps=iter([dict(action="investigate",sources=["checks","charges"]),{"sql":q},{"sql":fixed},{"keep":True}])
    class Model:
        model=SimpleNamespace(model="scripted-test")
        receipts=[]
        prompts=[]
        def __call__(self,messages):
            self.receipts.append({})
            self.prompts.append(json.dumps(messages))
            return json.dumps(next(steps)),"stop",len(self.receipts)
    transport=Model()
    result=run(cfg,tmp_path,tables,_local_scope(cfg),QUESTION,transport)
    assert result.status=="candidate"
    assert result.value["rows"]==[("East",3,1),("West",2,60)]
    question=result.planning["execution"]["scope_failures"][0]
    assert question["duplicate_keys"]==2 and question["amount_rows_outside_count"]==1
    assert "repeated_parent_count" in transport.prompts[2]
    assert not any(k in str(transport.prompts) for k in ["East","West","Bay"])


@pytest.mark.parametrize("owner,serial,question",[
    ("门店","交易流水号","按区域计算各门店交易笔数"),
    ("站点","登记号","按归属片区汇总，不同站点会有多次。给出服务次数。"),
    ("中心","受理号","统计中心受理件数"),
    ("Branch","Registration ID","How many? Show the total registrations by branch."),
])
def test_registered_occurrence_is_not_a_global_number(tmp_path,owner,serial,question):
    cfg,tables=inputs(tmp_path)
    cfg.sources["checks"].labels={"office":owner,"form_no":serial}
    roles=local_numbers(cfg,tables,{"checks":"active"},question)
    assert roles==[dict(table="active",scope="office",number="form_no")]
    def never(_):raise AssertionError("The outer projection already dropped the owner")
    bad="WITH v AS (SELECT form_no AS num,region FROM active) SELECT region,COUNT(DISTINCT num) FROM v GROUP BY region"
    assert inspect_groups(bad,roles,never,request=question)==[
        dict(table="active",scope="office",number="form_no",operation="count_distinct",conflicts=None)]
    assert not inspect_groups("SELECT region,COUNT(DISTINCT (office,form_no)) FROM active GROUP BY region",
                              roles,never,request=question)


@pytest.mark.parametrize("owner,serial,question",[
    ("网点","登记号","统计网点服务次数，同时给出不同登记号数量"),
    ("门店","客户号","统计门店交易笔数"),
    ("网点","","统计网点服务次数"),
    ("部门","员工编号","统计部门交易笔数"),
    ("","流水号","计算次数"),
    ("门店","流水号","统计门店不同客户数"),
    ("站点","受理号","核对各业务区的受理件数"),
    ("网点","受理号","不分网点，按原始号统计受理次数"),
    ("网点","交易号","统计不同网点共用的编号以及交易次数"),
])
def test_no_business_identity_invented(tmp_path,owner,serial,question):
    cfg,tables=inputs(tmp_path)
    cfg.sources["checks"].labels={"office":owner,"form_no":serial}
    assert not local_numbers(cfg,tables,{"checks":"active"},question)


def test_qualified_new_count_still_belongs_to_its_own_entity(tmp_path):
    cfg,tables=inputs(tmp_path)
    cfg.sources["checks"].labels={"office":"门店","form_no":"登记号"}
    text="跨门店按片区统计服务次数，同时计算涉及多少家门店。"
    script=iter([dict(action="query",sources=["checks"]),
                 dict(sql="SELECT region,COUNT(DISTINCT form_no),COUNT(DISTINCT office) FROM checks GROUP BY region"),
                 dict(sql="SELECT region,COUNT(*),COUNT(DISTINCT office) FROM checks GROUP BY region ORDER BY region"),
                 dict(keep=True)])
    class Model:
        model=SimpleNamespace(model="test")
        prompts=[]
        receipts=[]
        def __call__(self,messages):
            self.prompts.append(json.dumps(messages))
            self.receipts.append({})
            return json.dumps(next(script)),"stop",len(self.receipts)
    m=Model()
    result=run(cfg,tmp_path,tables,_local_scope(cfg),text,m)
    assert result.status=="candidate" and result.value["rows"]==[("North",5,2),("South",1,1)]
    assert result.planning["execution"]["scope_failures"][0]["conflicts"]==2
    assert "compound row keys" in m.prompts[1] and "West" not in str(m.prompts)
