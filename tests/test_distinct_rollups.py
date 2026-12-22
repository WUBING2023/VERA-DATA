"""Overlapping populations cannot be added without checking distinct members."""
from types import SimpleNamespace
import json

import pytest

from nexus.harness.local import LocalWorkspace,_local_scope
from nexus.harness.ordinary import run
from nexus.harness.databases import load_tables
from nexus.harness.clock_roles import typed_window
from nexus.harness.category_roles import align_headings,requested_headings


class Script:
    model=SimpleNamespace(model="local")
    def __init__(self,*answers):
        self.answers=iter(answers)
        self.receipts=[]
        self.prompts=[]
    def __call__(self,msg):
        self.receipts.append({})
        self.prompts.append(str(msg))
        return json.dumps(next(self.answers)),"stop",len(self.receipts)


TASK="只看至少有两笔的订单。按门店统计去重客户数 buyers、订单数 orders、合计金额 amount，按门店升序。"
SQL=("""
WITH eligible AS (
 SELECT store,document, COUNT(DISTINCT client) AS n,SUM(value) AS paid
 FROM invoices GROUP BY store,document HAVING COUNT(*)>=2
)
SELECT store,SUM(n) AS buyers,COUNT(*) AS orders,SUM(paid) AS amount
FROM eligible GROUP BY store ORDER BY store
""")
PLAN=dict(action="query",sources=["invoices"])


def sample(path,bad=False):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(path/"raw.db")) as db,db:
        db.execute("CREATE TABLE bills (pos INTEGER,store TEXT,document TEXT,client TEXT,value INTEGER)")
        rows=[(1,"A","A1","m001",1),(2,"A","A1","m001",2),(3,"A","A2","m001",3),
              (4,"A","A2","m001",4),(5,"B","B1","m001",5),(6,"B","B1","m001",6),
              (7,"A","A3","m002",8),(8,"A","A3","m002",10),(9,"A","A4","m003",40)]
        if bad:
            rows.append((10,"A","A1","m004" if bad=="two" else None,1))
        db.executemany("INSERT INTO bills VALUES (?,?,?,?,?)",rows)
    cfg=LocalWorkspace(sources={"invoices":dict(file="raw.db",table="bills",primary=["pos"],
        columns=dict(pos="line",store="location",document="order",client="member",value=None),
        labels=dict(client="客户全局编号",document="订单编号"))})
    return cfg,load_tables(cfg,path)


def test_proven_member_can_be_carried_without_altering_eligibility_or_amounts(tmp_path):
    cfg,tables=sample(tmp_path)
    script=Script(PLAN,dict(sql=SQL),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),TASK,script)
    assert result.status=="candidate"
    out=result.value
    assert out["rows"]==[("A",2,3,28),("B",1,1,11)]
    check=out["checks"]["distinct_rollup"]
    assert check["groups_with_overlap"]==1 and check["overcount"]==1
    assert check["before"]!=check["after"]==out["lineage"]["sql_sha256"]
    assert not any(m in str(script.prompts) for m in ("m001","m002","m003"))
    assert "COUNT(DISTINCT" in out["sql"] and '"__nx_once"' not in out["columns"]


@pytest.mark.parametrize("bad",["two","missing"])
def test_never_reduce_mixed_or_missing_members_to_a_representative(tmp_path,bad):
    cfg,tables=sample(tmp_path,bad)
    script=Script(PLAN,dict(sql=SQL),dict(abstain=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),TASK,script)
    assert result.reason=="measurement_conflict" and result.value is None
    assert result.planning["execution"]["measurement_conflicts"]==[
        {"check":"nonadditive_distinct","problem":"unproven_group_membership"}]


def test_explicit_sum_of_counts_is_a_different_question(tmp_path):
    cfg,tables=sample(tmp_path)
    text=TASK.replace("去重客户数","每笔订单分别去重客户数之和")
    result=run(cfg,tmp_path,tables,_local_scope(cfg),text,Script(PLAN,dict(sql=SQL),dict(keep=True)))
    assert result.value["rows"]==[("A",3,3,28),("B",1,1,11)]
    assert "distinct_rollup" not in result.value["checks"]


def test_local_identifiers_do_not_allow_global_deduplication(tmp_path):
    cfg,tables=sample(tmp_path)
    cfg.sources["invoices"].labels["client"]="客户局部编号"
    result=run(cfg,tmp_path,tables,_local_scope(cfg),TASK,Script(PLAN,dict(sql=SQL),dict(abstain=True)))
    assert result.reason=="measurement_conflict" and result.value is None


def test_only_the_selected_source_clock_is_cast():
    policy={"requested":["events","d41"]}
    catalog={"events":{"columns":{"d41":"VARCHAR"}}}
    sql="SELECT e.d41 FROM events e JOIN notes t ON e.no=t.no WHERE e.d41>=DATE '2026-03-01' AND t.d41<DATE '2026-04-01'"
    fixed=typed_window(sql,policy,catalog)
    assert "CAST(e.d41 AS DATE)" in fixed and "CAST(t.d41 AS DATE)" not in fixed
    assert typed_window(fixed,policy,catalog)==fixed
    unknown=sql.replace("WHERE e.d41","WHERE d41")
    assert typed_window(unknown,policy,catalog)==unknown


def test_exact_group_heading_requires_both_a_direct_key_and_a_count():
    choice={"role":"服务类别","display":"caption","code":"kind"}
    pair=requested_headings(choice,"按服务类别统计，按名称分组，只输出类别、申请数，按类别升序。")
    assert pair==["类别","申请数"]
    assert requested_headings(choice,"只输出房间、客户数。") is None
    labels={"grouped":["display"]}
    sql="SELECT caption AS 服务类别, COUNT(*) AS 申请数 FROM events GROUP BY caption ORDER BY caption"
    fixed=align_headings(sql,choice,labels,pair)
    assert 'AS "类别"' in fixed
    assert align_headings(sql.replace("COUNT(*)","SUM(x)"),choice,labels,pair) is None
    assert align_headings(sql.replace("caption","other"),choice,labels,pair) is None


@pytest.mark.parametrize("selected,field,rows",[
    ("display","caption",[("甲",2)]),("code","family",[("011",1),("012",1)])])
def test_original_two_answers_keep_the_cohort_and_exact_column_order(tmp_path,selected,field,rows):
    from nexus.harness.category_roles import GroupingAnswer
    csv=("campus,form_no,state,d08,d41,caption,family\n"
         "a,01,DONE,2026-02-28,2026-03-01,甲,011\n"
         "b,01,DONE,2026-03-28,2026-03-31,甲,012\n"
         "c,01,VOID,2026-03-10,2026-03-15,乙,013\n"
         "a,02,DONE,2026-03-25,2026-04-01,乙,013\n")
    (tmp_path/"forms.csv").write_text(csv,encoding="utf8")
    cfg=LocalWorkspace(max_steps=6,sources={"requests":dict(file="forms.csv",primary=["campus","form_no"],
        columns=dict.fromkeys(csv.splitlines()[0].split(",")),
        labels={"family":"服务类别登记编码","caption":"服务类别显示名称"})})
    tables=load_tables(cfg,tmp_path)
    plan=dict(action="query",sources=["requests"])
    question="按签收日统计 2026 年 3 月状态为 DONE 的申请，按服务类别统计。只输出类别、申请数，按类别升序。"
    def ask(column,**kw):
        query=(f'WITH filtered AS (SELECT "{column}", "campus", "form_no" FROM "requests" '
               "WHERE state='DONE' AND d41>=DATE '2026-03-01' AND d41<DATE '2026-04-01') "
               f'SELECT "{column}" AS "服务类别", COUNT(DISTINCT ("campus","form_no")) AS "申请数" '
               f'FROM filtered GROUP BY "{column}" ORDER BY "{column}"')
        return run(cfg,tmp_path,tables,_local_scope(cfg),question,Script(plan,dict(sql=query),dict(keep=True)),**kw)
    first=ask("caption")
    assert first.reason=="calendar_definition_needed"
    clock=SimpleNamespace(revision=first.planning["clarification"]["revision"],field="d41")
    second=ask("caption",clock_answer=clock)
    assert second.reason=="category_definition_needed"
    group=GroupingAnswer(revision=second.planning["clarification"]["revision"],representation=selected)
    result=ask(field,clock_answer=clock,grouping_answer=group)
    assert result.status=="candidate"
    assert result.value["columns"]==["类别","申请数"] and result.value["rows"]==rows
    assert {"typed_date_filter","requested_headings","category"} <= result.value["checks"].keys()
    assert result.value["lineage"]["calendar"]["field"]=="d41"
    assert result.value["lineage"]["grouping"]["verified"]==[selected]
