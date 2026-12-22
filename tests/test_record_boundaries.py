"""Cross-source controls independent of the public benchmark."""
import json
from types import SimpleNamespace

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.local_sql import _run, guarded, materialize, private_session
from nexus.harness.ordinary import run
from nexus.harness.population_filter import locate
from nexus.harness.scoped_groups import inspect_groups, local_numbers, projected_numbers
from nexus.harness.validity_window import _bounds, covers
from nexus.harness.validity_window import locate as window


@pytest.fixture()
def site(tmp_path):
    a="batch,ref,date_slot,flag,district\n"
    a+="alpha,1,2024-04-16,核准,A\nalpha,2,2024-04-17,驳回,A\n"
    a+="beta,1,2024-04-13,核准,A\nbeta,2,2024-04-15,核准,A\n"
    b="unit,key_no,entry\nalpha,1,1\nalpha,1,2\nbeta,1,3\nbeta,2,4\n"
    c="office,start_day,stop_day,label\nalpha,2024-04-16,2024-04-21,secret1\n"
    c+="beta,2024-04-10,2024-04-15,secret2\n"
    for name,text in (("forms",a),("notes",b),("calendar",c)):
        (tmp_path/(name+".csv")).write_text(text,encoding="utf-8")
    cfg=LocalWorkspace.model_validate(dict(purpose="control",sources={
        "forms":dict(file="forms.csv",primary=["batch","ref"],label="核销记录",
                     columns={"batch":"place","ref":"number","date_slot":None,"flag":None,"district":None},
                     labels={"batch":"站点代码","ref":"站内核销号","date_slot":"办理日","flag":"核销状态","district":"片区"}),
        "notes":dict(file="notes.csv",primary=["entry"],label="附录",
                     columns={"unit":"place","key_no":"number","entry":"line"},
                     labels={"unit":"站点代码","key_no":"站内核销号","entry":"附录序号"}),
        "calendar":dict(file="calendar.csv",primary=["office","start_day"],label="合作协议",
                        columns={"office":"place","start_day":None,"stop_day":None,"label":None},
                        labels={"office":"站点代码","start_day":"生效日","stop_day":"失效日","label":"协议类别"}),
    }))
    return cfg,load_tables(cfg,tmp_path)


REQUEST="每个片区有多少笔核销至少有一条附录？同一笔核销只算一次。"
BASE=("WITH d AS (SELECT DISTINCT unit AS loc,key_no AS ident FROM notes),"
      "x AS (SELECT batch,ref,district FROM forms) "
      "SELECT district,COUNT(DISTINCT d.ident) AS n FROM d JOIN x "
      "ON x.batch=d.loc AND x.ref=d.ident ")
BAD=BASE+"GROUP BY district"
GOOD=BAD.replace("DISTINCT d.ident","DISTINCT (d.loc,d.ident)")


def test_follow_composite_roles_into_detail_after_two_renames(site):
    cfg,tables=site
    aliases={t:t for t in tables}
    keys=local_numbers(cfg,tables,aliases,REQUEST)
    references=projected_numbers(cfg,tables,aliases,keys)
    assert references==[dict(table="notes",scope="unit",number="key_no")]
    with private_session() as db:
        catalog=materialize(db,tables,[],cfg)
        def count(sql):
            return _run(db,guarded(db,sql,catalog)[0])[1][0][0]
        def check(sql):
            return inspect_groups(sql,keys,count,request=REQUEST,references=references)
        assert check(BAD)[-1]["conflicts"]==1
        assert check(BASE+"WHERE d.loc='beta' GROUP BY district")[-1]["conflicts"]==0
        assert not check(GOOD)
    cfg.sources["notes"].labels["unit"]="录入人"
    assert not projected_numbers(cfg,tables,aliases,keys)
    cfg.sources["notes"].labels["unit"]="站点代码"
    tables["notes"].records[0]["data"]["unit"]="outside"
    assert not projected_numbers(cfg,tables,aliases,keys)


@pytest.mark.parametrize("question",[
    "统计有多少笔核销，忽略站点只按号码去重",
    "汇总核销涉及多少个账号",
    "统计站点有多少种不同编号",
    "统计待核销金额",
    "对比片区之间共用的号码，列出核销笔数",
])
def test_declared_key_alone_does_not_redefine_count(site,question):
    cfg,tables=site
    assert not local_numbers(cfg,tables,{t:t for t in tables},question)


def test_local_number_in_english_catalog(site):
    cfg,tables=site
    cfg.sources["forms"].label="Releases"
    cfg.sources["forms"].labels.update(batch="Site ID",ref="Site-local release number")
    assert local_numbers(cfg,tables,{t:t for t in tables},"How many releases per district?") == [
        dict(table="forms",scope="batch",number="ref")]
    assert not local_numbers(cfg,tables,{t:t for t in tables},"Count distinct numbers, ignore sites")


@pytest.mark.parametrize("q",[
    "各片区有多少已核准的核销记录？",
    "按片区统计核准的核销笔数",
    "已核准核销记录中有多少办理日有效？含生效日，不含失效日。",
    "只看已核准且有协议的核销记录。合计多少笔？",
    "核准了多少笔核销？",
    "状态为核准的核销记录有多少笔？",
])
def test_status_only_echoes_the_callers_own_words(site,q):
    cfg,tables=site
    b=locate(q,cfg,tables)
    assert b["source"]=="forms" and b["field"]=="flag" and b["value"]=="核准"
    assert b["phrase"] in q and b["value"] in q
    assert not locate(q,cfg.model_copy(update={"allow_row_tables":False}),tables)


@pytest.mark.parametrize("q",[
    "核销记录统计其他状态为核准的费用有多少笔",
    "统计不需要核准的核销笔数","统计禁止核准的核销笔数",
    "统计没核准的核销有多少笔","各片区已核准的核销占比是多少",
    "统计核准或驳回的核销笔数","统计未核准的核销笔数",
    "请统计不是已核准的核销笔数","统计全部核销笔数，不论是否核准",
    "统计已核准的核销笔数和未核准的核销笔数","按状态统计核准的核销数量",
    "精确匹配已核准的核销记录有多少笔？","统计核销的金额和核准的请假记录",
    "仅用其他表，统计核准的核销笔数","统计核准的核销记录以外的申请数量",
])
def test_no_invented_positive_population(site,q):
    assert not locate(q,*site)


def test_two_observed_spellings_do_not_imply_the_same_thing(site):
    cfg,tables=site
    tables["forms"].records[0]["data"]["flag"]="已核准"
    assert not locate("已核准的核销有多少笔",cfg,tables)


def binding(site,request="核销办理日按协议生效日和失效日计算，含生效日，不含失效日。"):
    cfg,tables=site
    return window(request,tables,cfg,{t:t for t in tables},{t:dict(columns=x.fields) for t,x in tables.items()})


RANGE=("WITH uses AS (SELECT batch,date_slot AS d FROM forms),"
       " terms AS (SELECT office,start_day AS a,stop_day AS b FROM calendar) "
       "SELECT COUNT(*) AS n FROM uses r LEFT JOIN terms t "
       "ON r.batch=t.office AND %s WHERE t.office IS NULL")


@pytest.mark.parametrize("where,ok",[
    ("r.d>=t.a AND r.d<t.b",True),("t.a<=r.d AND t.b>r.d",True),
    ("CAST(r.d AS DATE)>=CAST(t.a AS DATE) AND CAST(r.d AS DATE)<CAST(t.b AS DATE)",True),
    ("r.d>=t.a AND (t.b IS NULL OR r.d<t.b)",True),
    ("r.d>=t.a AND (t.office IS NULL OR r.d<t.b)",False),
    ("r.d>=t.a AND (r.d<t.b OR 1=1)",False),("r.d>=t.a",False),
    ("r.d BETWEEN t.a AND t.b",False),("r.d>=t.a AND r.d<=t.b",False),
    ("r.d>t.a AND r.d<t.b",False),("r.d<=t.a AND r.d>t.b",False),
    ("r.d>=t.a AND r.d<t.b AND r.d<t.a",False),
])
def test_interval_is_a_live_join_condition(site,where,ok):
    assert covers(RANGE%where,binding(site)) is ok


def test_scope_and_limits(site):
    cfg,tables=site
    assert _bounds("不含生效日，含失效日")==(">","<=")
    assert _bounds("从生效日当天开始，失效日当天就不能再用")==(">=","<")
    assert _bounds("including the start date, excluding the end date")==(">=","<")
    assert _bounds("包含生效日，不包含失效日")==(">=","<")
    assert not _bounds("包含生效日，是否包含失效日？")
    assert not _bounds("是否包含生效日？不含失效日。")
    assert not _bounds("生效日计入，失效日计入又不含失效日")
    b=binding(site)
    assert not covers("WITH decoy AS (SELECT count(*) FROM forms f JOIN calendar c "
                      "ON f.batch=c.office AND f.date_slot>=c.start_day AND f.date_slot<c.stop_day) "
                      "SELECT COUNT(*) FROM calendar",b)
    assert covers(RANGE%"r.d BETWEEN t.a AND t.b",binding(site,"含生效日，含失效日"))
    tables["calendar"].records[0]["data"]["start_day"]="03/05/2024"
    assert not binding(site)


class Steps:
    model=SimpleNamespace(model="scripted-test")
    def __init__(self,*items):
        self.actions=iter(items)
        self.prompts=[]
        self.receipts=[]

    def __call__(self,messages):
        self.receipts.append({})
        self.prompts.append(json.dumps(messages,ensure_ascii=False))
        return json.dumps(next(self.actions),ensure_ascii=False),"stop",len(self.receipts)


def test_reject_reused_reference_then_accept_count_by_pair(tmp_path,site):
    cfg,tables=site
    ask=Steps(dict(action="investigate",sources=["forms","notes"]),dict(sql=BAD),dict(sql=GOOD),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),REQUEST,ask)
    assert result.status=="candidate"
    assert result.value["rows"]==[("A",3)]
    assert "local_number_aggregation" in ask.prompts[2]


def test_two_different_defects_repaired_in_order(tmp_path,site):
    cfg,tables=site
    question="统计已核准的核销记录中办理日没有有效协议的总数，含生效日，不含失效日。"
    bad=RANGE%"r.d>=t.a AND r.d<=t.b"
    middle=bad.replace("FROM forms","FROM forms WHERE flag='核准'")
    good=middle.replace("<=t.b","<t.b")
    ask=Steps(dict(action="investigate",sources=["forms","calendar"]),dict(sql=bad),dict(sql=middle),
              dict(sql=good),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),question,ask)
    assert result.status=="candidate"
    assert result.value["rows"]==[(1,)]
    assert result.value["checks"]["validity_bounds"]["upper"]=="<"
    assert result.value["checks"]["population_filter"]["field"]=="flag"
    assert "population_scope" in ask.prompts[2] and "validity_bounds" in ask.prompts[3]
    assert "secret1" not in str(ask.prompts) and "驳回" not in str(ask.prompts)


def _lookup(tmp_path):
    (tmp_path/"fees.csv").write_text("area,loc,kind\na,3,自助\nb,3,人工\nc,3,人工\n",encoding="utf8")
    (tmp_path/"logs.csv").write_text("place,serial,idx,minutes\na,3,1,8\nb,3,2,7\nb,3,3,3\n",encoding="utf8")
    (tmp_path/"area.csv").write_text("loc,county\na,南岸\nb,北岸\nc,南岸\n",encoding="utf8")
    cfg=LocalWorkspace.model_validate(dict(purpose="duration",sources={
        "fees":dict(file="fees.csv",primary=["area","loc"],label="网点名录",
                    columns=dict(area="town",loc="branch",kind=None),
                    labels=dict(area="营业区编码",loc="区内网点号",kind="网点类型")),
        "logs":dict(file="logs.csv",primary=["idx"],label="受理记录",
                    columns=dict(place="town",serial="branch",idx="case",minutes=None),
                    labels=dict(place="营业区编码",serial="区内网点号",idx="受理号",minutes="用时")),
        "area":dict(file="area.csv",primary=["loc"],label="营业区",
                    columns=dict(loc="town",county=None),labels=dict(loc="营业区编码",county="所在区"))}))
    return cfg,load_tables(cfg,tmp_path)


EVERY="仅统计所有网点的受理记录，每条都算一次。仅列所在区、平均用时。"


def test_only_redundant_type_attribute_may_be_skipped(tmp_path):
    from nexus.harness.measure_claims import supporting_lookups
    cfg,rows=_lookup(tmp_path)
    def look(text=EVERY):
        return supporting_lookups(cfg,rows,SimpleNamespace(action="investigate"),text,[])
    result=look()
    assert set(result)=={"fees"}
    assert result["fees"]["reference_keys"]==3 and result["fees"]["observed_keys"]==2
    for text in ("只统计自助网点的受理记录，每条都算一次。仅列所在区、平均用时。",
                 EVERY+"必须关联名录",EVERY+"每家网点等权",EVERY+"还要给出网点类型",
                 EVERY+"单看人工网点",EVERY+"按网点名录为准",EVERY+"按白名单",
                 EVERY+"也要包括没有受理的网点",EVERY+"需要使用全部表"):
        assert not look(text)
    cfg.sources["fees"].labels["loc"]="地区编号"
    assert not look()
    cfg.sources["fees"].labels["loc"]="区内网点号"
    rows["logs"].records[1]["data"]["serial"]="4"
    assert not look()


def test_only_real_contributing_sources_in_lineage(tmp_path):
    cfg,tables=_lookup(tmp_path)
    stmt=("SELECT a.county AS 所在区,AVG(CAST(l.minutes AS INTEGER)) AS 平均用时 FROM logs l "
          "JOIN area a ON a.loc=l.place GROUP BY a.county")
    ask=Steps(dict(action="investigate",sources=["logs","area","fees"]),dict(sql=stmt),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),EVERY,ask)
    assert result.status=="candidate"
    assert {a:b for a,b in result.value["rows"]}=={"南岸":8,"北岸":5}
    assert set(result.value["sources"])=={"logs","area"}
    assert "fees" in result.planning["execution"]["optional_lookups"]


def test_annual_binding_uses_only_unambiguous_roles():
    from nexus.harness.series_binding import annual
    q="按部门合计件数，求各年度指数移动平均，权重为0.4，给出2020年取得最大值的部门编号。"
    catalog={"flow":dict(columns={"sx":"VARCHAR","dx":"INTEGER","mx":"BIGINT"},description="preapproved")}
    labels={"flow":dict(columns=dict(sx="部门编号",dx="年度",mx="核准件数"))}
    verified=annual(q,catalog,labels)
    assert verified["fields"]==dict(series_column="sx",year_column="dx",count_column="mx")
    note=catalog["flow"]["description"]
    assert note.startswith("preapproved") and "2020" not in note and "0.4" not in note
    for changed in (q.replace("年度","季度"),q.replace("件数","件数中位数")):
        assert not annual(changed,catalog,labels)
    labels["flow"]["columns"]["mx"]="年度"
    assert annual(q,catalog,labels) is None
    assert catalog["flow"]["description"]==note


def test_daily_closing_values_do_not_supply_ambiguous_dates():
    from nexus.harness.series_binding import monthly
    records=[{"data":dict(a=name,d=day,q=price,c="not-released")}
             for name,day,price in [("Q","2023-01-02",123),("Q","2023-01-03",44),("W","2023-01-01",88)]]
    cfg=SimpleNamespace(primary=["a","d"],labels={"a":"公开交易代码","d":"交易日","q":"收盘价","c":"基金名称"})
    roles=dict(symbol="a",caption="c",price="q")
    def check(request="每月最后一个交易日按收盘价定额投资"):
        return monthly(request,cfg,SimpleNamespace(records=records),roles,cfg.labels)
    facts=check()
    assert facts["fewer_names_than_ids"] and facts["multiple_observations_per_month"]
    assert "not-released" not in str(facts) and "123" not in str(facts)
    assert not check("每月最后一个交易日按开盘价等额买入")
    records[1]["data"]["q"]=0
    assert not check()
    records[1]["data"]["q"]=1
    records[1]["data"]["d"]="2023-01-02"
    assert not check()
    records[1]["data"]["d"]="03/02/2023"
    assert not check()
