"""No benchmark question, previous answer or paid service is used by these tests."""
import json
from types import SimpleNamespace

import pytest

from nexus.algorithms.coded_categories import Category, inspect, decide
from nexus.harness.category_roles import binding, GroupingAnswer
from nexus.harness.local_sql import private_session, guarded, _run

CATALOG={
    "reg":{"columns":dict(pid="VARCHAR",cid="VARCHAR",title="VARCHAR",edition="VARCHAR")},
    "events":{"columns":dict(pid="VARCHAR",elapsed="INTEGER",eligible="BOOLEAN")}}
PAIR=Category("reg","cid","title",("edition",))
ROWS=[("a","007","General","x"),("b","008","General","x"),("c","009","Mobile","x"),
      ("d","007","Alternate","x"),("e",None,"[Unknown]","x"),("f","009","Mobile","y")]


def measure(sql, rows=ROWS, pair=PAIR):
    with private_session() as db:
        db.execute("create table reg(pid varchar, cid varchar,title varchar,edition varchar)")
        db.executemany("INSERT INTO reg VALUES (?,?,?,?)",rows)
        db.execute("""create table events as select * from (values ('a',20,true),('a',25,true),('b',10,true),
            ('c',19,true),('d',8,false),('e',1,false),('g',20,true)) e(pid,elapsed,eligible)""")
        def counts(probe):
            sel,_=guarded(db,probe,CATALOG,aggregate_only=True)
            _,out=_run(db,sel)
            assert len(out)==1
            return out[0]
        return inspect(sql,CATALOG,pair,counts)


@pytest.mark.parametrize("stmt",[
    "select title,avg(elapsed) from reg join events on reg.pid=events.pid where eligible group by 1",
    """with a as (select pid p,title label from reg), valid as (select pid,elapsed from events where eligible)
       select r.label as label, sum(e.elapsed) as s from a r join valid e on r.p=e.pid group by r.label order by s""",
    """with a as (select pid,title label from reg), b as (select a.label k,a.pid,e.elapsed from a
           inner join events e on e.pid=a.pid where e.eligible),
           nums as (select k,sum(elapsed) n from b group by k having sum(elapsed)>15)
           select k,n from nums order by n desc limit 1""",
    """select c.h,sum(m.elapsed) as s from (select pid,title h from reg) c
       join events m on c.pid=m.pid where m.eligible group by c.h order by c.h limit 1"""])
def test_pre_group_population_keeps_joins_filters_and_observation_grain(stmt):
    check=measure(stmt)
    assert (check["rows"],check["codes"],check["displays"],check["pairs"])==(4,3,2,3)
    assert check["relation"]=="code_refines_display"
    assert decide(check,prefer_lossless_code=True)=="category_use_code"
    assert decide(check)=="category_choice_needed"
    assert decide(check,"display") is None
    assert "General" not in json.dumps(check) and "007" not in str(check["codes"])


@pytest.mark.parametrize("last,expected",[(2,"code_refines_display"),(4,"overlap"),(5,"incomplete"),
                                          (6,"mixed_namespaces")])
def test_cardinality_is_not_identity(last,expected):
    result=measure("select cid,count(*) from reg group by cid",ROWS[:last])
    assert result["relation"]==expected
    assert decide(result,prefer_lossless_code=True)==(None if last==2 else "category_use_display")
    assert decide(result,"code")==("category_code_incomplete" if last>=5 else None)
    assert decide(result,"display")=="category_use_display"


def test_equal_cardinality_may_hide_crossed_categories():
    sql="select title,count(*) from reg group by title"
    collision=measure(sql,ROWS[:4])
    assert collision["codes"]==collision["displays"]==3 and collision["pairs"]==4
    assert decide(collision)=="category_choice_needed"
    assert decide(collision,prefer_lossless_code=True) is None
    equal=measure(sql,[ROWS[0],ROWS[2]])
    assert equal["relation"]=="one_to_one" and decide(equal) is None
    assert decide(equal,"code")=="category_use_code"
    aliases=measure(sql,[ROWS[0],ROWS[3]])
    assert aliases["relation"]=="display_refines_code" and decide(aliases)=="category_choice_needed"


@pytest.mark.parametrize("stmt",[
    "select lower(title),count(*) from reg group by lower(title)",
    "select title,count(*) from (select distinct title from reg) x group by title",
    "select title,count(*) from (select title from reg limit 1) x group by title",
    "select title,count(*) from reg where false group by title",
    "select title,count(*) from reg group by title union all select cid,count(*) from reg group by cid",
    "select count(*) from reg"])
def test_unproven_lineage_never_falls_back_to_whole_table(stmt):
    assert measure(stmt) is None and decide(None,"display")=="category_unverified"


def test_hidden_fields_and_extra_statements_cannot_be_used():
    with pytest.raises(ValueError,match="unknown_category_fields"):
        inspect("select title from reg",CATALOG,Category("reg","private","title"),pytest.fail)
    with pytest.raises(ValueError,match="one_select_required"):
        measure("select title,count(*) from reg group by title;select * from events")
    with pytest.raises(ValueError,match="category_probe_collision"):
        measure("select title,count(*) as __nx_pair_0 from reg group by title")


def test_union_of_parent_and_child_memberships_with_different_denominators():
    sql="""with p as (select distinct pid,cid category from reg where edition='x' and cid is not null),
       totals as (select category, count(*) n from p group by 1),
       times as (select p.category, avg(e.elapsed) v from events e join p on e.pid=p.pid
          where eligible group by p.category)
       select totals.category,totals.n,times.v from totals left join times on totals.category=times.category"""
    assert measure(sql) is None  # DISTINCT can't be widened without verified determinants.
    pair=Category("reg","cid","title",("edition",),("pid",))
    measured=measure(sql,pair=pair)
    assert measured["branches"]==2 and measured["population"]=="source_identities"
    assert measured["rows"]==4 and measured["relation"]=="overlap"
    assert decide(measured,"code") is None
    assert decide(measured)=="category_choice_needed"
    assert measure(sql,pair=Category("reg","cid","title",("edition",),("pid","edition"))) is None
    assert measure(sql.replace("and cid is not null",""),pair=pair)["relation"]=="incomplete"


def test_count_by_category_after_visit_reduction_requires_complete_visit_key():
    sql="""WITH v AS (SELECT r.pid,r.title,max(e.elapsed) wait_time
        FROM reg r INNER JOIN events e ON e.pid=r.pid WHERE e.eligible GROUP BY r.pid,r.title)
        SELECT title,avg(wait_time) mean_wait FROM v GROUP BY title"""
    pair=Category("reg","cid","title",("edition",),("pid",))
    measured=measure(sql,pair=pair)
    assert measured["rows"]==3 and measured["relation"]=="code_refines_display"
    unused="with unused as (select cid,count(*) n from reg group by cid) select count(*) from events"
    assert measure(unused,pair=pair) is None
    assert measure(sql.replace("r.pid,r.title","e.pid,r.title"),pair=pair) is None


def test_the_provider_code_can_itself_be_the_declared_directory_key():
    direct=Category("reg","cid","title",("edition",),("cid",))
    check=measure("select cid,count(*) from reg group by cid",rows=ROWS[:3],pair=direct)
    assert check["relation"]=="code_refines_display" and decide(check,"code") is None
    assert check["codes"]==3 and check["displays"]==2


def test_roles_use_authorized_labels_and_snapshot_not_named_sites():
    fields=dict(v1="病理类型登记编码",v2="病理类型显示名称",v3="病理类型编码版本",site="发生部位代码")
    cfg=SimpleNamespace(sources={"book":SimpleNamespace(labels=fields,primary=[])})
    tables={"book":SimpleNamespace(fields=fields)}
    req="请按病理类型分组。"
    bind=lambda text,key,answer=None:binding(cfg,tables,text,["permit",key],answer)
    review=bind(req,"v1")
    assert (review["code"],review["display"],review["scope"])==("v1","v2",["v3"])
    assert bind("按病理类型名称统计","v1")["requested"]=="display"
    assert bind("按病理类型登记编码统计","v1")["requested"]=="code"
    assert bind("按发生部位分组","v1") is None
    answer=GroupingAnswer(representation="display",revision=review["revision"])
    assert bind(req,"v1",answer)["basis"]=="answer"
    with pytest.raises(ValueError,match="category_context_changed"):
        bind(req,"v2",answer)
    with pytest.raises(ValueError,match="category_choice_conflict"):
        bind("不按病理类型名称，而按病理类型编码分组","v1")
    assert binding(cfg,{"book":SimpleNamespace(fields=["v2"])},req,["permit","v1"]) is None


def test_frozen_workspace_without_business_labels_uses_only_granted_names():
    cfg=SimpleNamespace(sources={"observations":SimpleNamespace(primary=())})
    data={"observations":SimpleNamespace(fields=["service_code","service_name"])}
    assert binding(cfg,data,"Count by service name",[])["requested"]=="display"
    assert binding(cfg,data,"Count total items",[]) is None


@pytest.mark.parametrize("status,used",[(400,1),(401,1),(402,1),(403,1),(429,1),(502,2),(503,2),(504,2)])
def test_transient_transport_gets_at_most_one_budgeted_retry(monkeypatch,status,used):
    import httpx
    from nexus.harness.agent import LocalPlanner
    from nexus.harness.ordinary import Transport,_plan
    from nexus.model import ChatModel
    attempts=[]
    def reject(url,**settings):
        attempts.append(settings["content"])
        return httpx.Response(status,json={"error":{"message":"never log arbitrary gateway text"}},
                              request=httpx.Request("POST",url))
    monkeypatch.setattr(httpx,"post",reject)
    ask=Transport(LocalPlanner(ChatModel("http://localhost:8080/v1","local","unused")),5)
    from nexus.harness.local import LocalWorkspace
    cfg=LocalWorkspace.model_validate(dict(sources={"records":dict(file="r.csv",columns={"kind":None})},max_steps=5))
    data={"records":SimpleNamespace(fields={"kind":SimpleNamespace(type="text",namespace=None)})}
    with pytest.raises(ValueError,match="model_unavailable"):
        _plan(cfg,data,"统计总笔数",ask)
    assert len(attempts)==len(ask.receipts)==used and len(set(attempts))==1
    assert "arbitrary gateway" not in str(ask.receipts)
    assert all(a["http_status"]==status for a in ask.receipts)


def test_interrupted_repair_is_not_reported_as_unresolved_business_meaning(tmp_path):
    from nexus.harness.ordinary import run
    from nexus.harness.databases import load_tables
    from nexus.harness.local import LocalWorkspace,_local_scope
    (tmp_path/"survey.csv").write_text("service_code,service_name\n01,a\n02,a\n",encoding="utf8")
    cfg=LocalWorkspace.model_validate(dict(sources={"survey":dict(file="survey.csv",columns={
              "service_code":None,"service_name":None})},max_steps=5))
    class Down:
        model=SimpleNamespace(model="local-test")
        def __init__(self):
            self.receipts=[]
        def __call__(self,msg):
            self.receipts.append({})
            n=len(self.receipts)
            if n==1:return json.dumps(dict(action="query",sources=["survey"])),"stop",n
            if n==2:return json.dumps(dict(sql="SELECT service_name,count(*) FROM survey GROUP BY service_name")),"stop",n
            return "","unavailable",n
    result=run(cfg,tmp_path,load_tables(cfg,tmp_path),_local_scope(cfg),"Count by service code",Down())
    assert result.reason=="model_unavailable" and result.value is None
    assert result.planning["execution"]["grouping_checks"][0]["problem"]=="category_use_code"


def test_explicit_display_never_combines_unknown_labels_as_one_category(tmp_path):
    from nexus.harness.databases import load_tables
    from nexus.harness.local import LocalWorkspace, _local_scope
    from nexus.harness.ordinary import run
    (tmp_path/"schedule.csv").write_text("team_code,team_name\n01,\n02,\n03,Central\n",encoding="utf8")
    spec=LocalWorkspace(sources={"roster":dict(file="schedule.csv",
            columns={"team_code":None,"team_name":None})})
    class Ask:
        model=SimpleNamespace(model="local-test")
        def __init__(self):
            self.receipts=[]
        def __call__(self,messages):
            self.receipts.append({})
            candidate=[dict(action="query",sources=["roster"]),
                       dict(sql="SELECT team_name,count(*) AS n FROM roster GROUP BY team_name"),
                       dict(keep=True)][len(self.receipts)-1]
            return json.dumps(candidate),"stop",len(self.receipts)
    result=run(spec,tmp_path,load_tables(spec,tmp_path),_local_scope(spec),"Count by team name",Ask())
    assert result.reason=="category_code_incomplete" and result.value is None
