"""Ordinary queries, no reference data available to the product."""
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from nexus.harness import asof
from nexus.harness.local import LocalWorkspace,_local_scope
from nexus.harness.databases import load_tables
from nexus.harness.ordinary import Task,_target_request,run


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


def workspace(path):
    (path/"bills.csv").write_text("site,num,total\nα,1,55\nα,2,20\nβ,1,25\n",encoding="utf8")
    # The same invoice number exists on both sites. The reversal on the cutoff
    # day counts. The other two settlements are future movements.
    (path/"flow.csv").write_text(
        "site,num,line,booked,state,credit,private\nα,1,1,2024-02-20,posted,10,secret-1\n"
        "α,1,2,2024-02-29,posted,-2,secret-2\nα,1,3,2024-03-01,posted,7,secret-3\n"
        "α,1,4,2024-02-21,cancelled,60,secret-4\nβ,1,1,2024-03-02,posted,25,secret-5\n",encoding="utf8")
    cfg=LocalWorkspace.model_validate(dict(max_steps=7,sources={
        "bills":dict(file="bills.csv",columns=dict.fromkeys(["site","num","total"]),primary=["site","num"]),
        "flow":dict(file="flow.csv",columns=dict.fromkeys(["site","num","line","booked","state","credit"]),
                    primary=["site","num","line"],label="收款流水",labels={"booked":"入账日期","state":"状态"})}))
    return cfg,load_tables(cfg,path)


def execute(path,request,script):
    cfg,d=workspace(path)
    return run(cfg,path,d,_local_scope(cfg),request,script)


REQUEST="按站点汇总截至2024年2月29日仍未付的余额，所有账单都算，收款流水只计 posted，冲减为负。"
PLAN=dict(action="investigate",sources=["bills","flow"])
SQL=("WITH net AS (SELECT site,num,SUM(CAST(credit AS INT)) AS n FROM flow AS f WHERE state='posted' {} GROUP BY site,num) "
     "SELECT b.site,SUM(CAST(b.total AS INT)-COALESCE(p.n,0)) AS due FROM bills AS b LEFT JOIN net AS p "
     "ON b.site=p.site AND b.num=p.num GROUP BY b.site ORDER BY b.site")
SAFE=SQL.format("AND CAST(f.booked AS DATE)<DATE '2024-03-01'")


def test_shadow_proves_omission_then_repairs_with_user_fields_only(tmp_path):
    ask=Script(PLAN,dict(sql=SQL.format("")),dict(sql=SAFE),dict(keep=True))
    result=execute(tmp_path,REQUEST,ask)
    assert result.status=="candidate" and result.value["rows"]==[("α",67),("β",25)]
    proof=result.planning["execution"]
    assert proof["measurement_conflicts"]==[dict(check="as_of_detail",source="flow",column="booked",
                                                 through="2024-02-29",later_movements_change_result=True)]
    assert result.value["checks"]["as_of_detail"]["invariant_to_later_movements"] is True
    assert "later_movements_change_result" in ask.prompts[2]
    assert all(x not in str(ask.prompts) for x in ["secret-","2024-03-02","2024-02-20","α","β"])
    assert result.planning["source_writes"]==0 and not result.planning["published"]


@pytest.mark.parametrize("extra",["","AND (booked<='2024-02-29' OR CAST(credit AS INT)>0)","AND NOT (booked<'2024-03-01')"])
def test_later_movements_must_not_affect_end_of_day(tmp_path,extra):
    result=execute(tmp_path,REQUEST,Script(PLAN,dict(sql=SQL.format(extra)),dict(abstain=True)))
    assert result.status=="review" and not result.value and result.reason=="measurement_conflict"


def test_no_unrequested_cutoff_on_cohort_rollup(tmp_path):
    result=execute(tmp_path,REQUEST+"收款流水不限日期。",Script(PLAN,dict(sql=SQL.format("")),dict(keep=True)))
    assert result.status=="candidate" and result.value["rows"]==[("α",60),("β",0)]
    assert "as_of_detail" not in result.value["checks"]


@pytest.mark.parametrize("q",["截至2024-01-01的余额和截至2024-01-02的余额","截至11月1日的余额",
                              "截至2025年2月29日的余额","截至2024年2月29日上午的余额",
                              "截至2024年2月29日 15:30 的余额","截至2024年2月29日的总数",
                              "截至2024年2月29日的余额不含当天","2024年5月1日结算，截至5月2日的余额",
                              "截至2025-09-30及2025-10-31的余额","2022-06-04和2023-06-04对比，截至6月4日的欠款"])
def test_avoid_ambiguous_or_unrequested_calendar(q):
    assert asof.cutoff("收款流水"+q) is None


def test_same_day_reference_and_explicit_english_date():
    assert asof.cutoff("2024-08-01到期，截至8月1日的回款后余额")=="2024-08-01"
    assert asof.cutoff("Outstanding balance after payments as of 2023-03-09.")=="2023-03-09"


def test_ambiguous_clock_without_authority_does_not_trigger(tmp_path):
    cfg,d=workspace(tmp_path)
    aliases={k:k for k in d}
    shown={k:{"columns":v.fields} for k,v in d.items()}
    assert asof.find(REQUEST,d,cfg,aliases,shown)
    cfg.sources["flow"].labels["line"]="交易日期"
    assert not asof.find(REQUEST,d,cfg,aliases,shown)
    cfg.sources["flow"].labels.pop("line")
    d["flow"].records[-1]["data"]["booked"]="2024-02-30"
    assert not asof.find(REQUEST,d,cfg,aliases,shown)


def test_shadow_applies_to_multiple_physical_uses_only():
    sql=("WITH x AS (SELECT booked FROM flow), y AS (SELECT booked FROM flow) "
         "SELECT a.booked FROM x a JOIN y b ON a.booked=b.booked")
    plan=dict(column="booked",source="flow",through="2025-12-01")
    assert asof.shadow(sql,plan,{"flow":{"columns":["booked"]}}).count("2025-12-01")==2
    with pytest.raises(ValueError,match="source_coverage"):
        asof.shadow("WITH flow AS (SELECT booked FROM other) SELECT booked FROM flow",plan,{})


def test_only_output_names_accept_plain_han_headings():
    task=Task(action="build",sources=["flow"],columns=["场站","单数_1"],grain=["场站"],required=["单数_1"])
    assert task.columns[0]=="场站" and not _target_request("做一下按月汇总，给出金额")
    for field,value in [("columns",["单数（笔）"]),("grain",["场站;"]),("required",["名"*65]),
                        ("sources",["场站"]),("bindings",{"flow":["状态"]})]:
        with pytest.raises(ValidationError):
            Task.model_validate({**task.model_dump(),field:value})


def test_report_grain_chinese_headings_and_contract_repair(tmp_path):
    q="做一张每个场站一行的汇总表，按场站升序，列场站、单数。"
    good=dict(action="build",sources=["bills"],columns=["场站","单数"],grain=["场站"])
    sql='SELECT site AS "场站",COUNT(*) AS "单数" FROM bills GROUP BY site ORDER BY site'
    script=Script({**good,"columns":["场站","单数（单位）"]},good,dict(sql=sql),dict(keep=True))
    result=execute(tmp_path,q,script)
    assert "contract:columns" in script.prompts[1] and "单数（单位）" not in script.prompts[1]
    assert result.status=="candidate" and result.value["columns"]==good["columns"]
    assert result.value["rows"]==[("α",2),("β",1)] and "grain" in result.value["checks"]


def test_category_qualifying_a_separately_named_metric_is_not_a_heading(tmp_path):
    q="生成每站一行的汇总表，场站 site、成功（posted）的收款净额 net，按场站升序。"
    good=dict(action="build",sources=["flow"],columns=["site","net"],grain=["site"])
    sql="SELECT site,SUM(CASE WHEN state='posted' THEN CAST(credit AS INT) ELSE 0 END) AS net FROM flow GROUP BY site ORDER BY site"
    ask=Script({**good,"columns":["site","posted","net"]},good,dict(sql=sql),dict(keep=True))
    result=execute(tmp_path,q,ask)
    assert ask.receipts[0]["binding_error"]=="category_as_output"
    assert result.status=="candidate" and result.value["columns"]==good["columns"]
    assert result.value["rows"]==[("α",15),("β",25)]
