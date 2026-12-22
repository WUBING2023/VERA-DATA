"""Counterexamples for negative membership and aggregation grain."""
from datetime import date, timedelta
from itertools import product
import json
from random import Random
from types import SimpleNamespace

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.ordinary import run
from nexus.harness import output_grain, validity_absence


def test_coverage_equals_exhaustive_membership_with_overlaps():
    day=lambda n:(date(2024,2,20)+timedelta(days=n)).isoformat()
    for seed in range(12):
        rand=Random(7701+seed)
        keys=list(product(["001","1","9"],["A","B"]))
        terms=[]
        for pos in range(60):
            a=rand.randrange(22)
            b=a+rand.randrange(10)
            terms.append((rand.choice(keys[:-1]),day(a),day(b)))
        events=[(key,day(d)) for key in keys for d in range(32)]
        for lo,hi in product((">",">="),("<","<=")):
            wanted=sum(not any(k==key and (a<d or (lo==">=" and a==d))
                               and (b>d or (hi=="<=" and d==b)) for k,a,b in terms)
                       for key,d in events)
            assert validity_absence.count_missing(terms,events,lo,hi)==wanted


@pytest.fixture
def source(tmp_path):
    (tmp_path/"b.csv").write_text(
        "id,warehouse,recorded,stage\n"
        "1,z1,2024-05-01,出仓\n2,z1,2024-05-02,出仓\n3,z1,2024-05-03,出仓\n"
        "4,z1,2024-05-05,出仓\n5,z2,2024-05-02,出仓\n6,z1,2024-05-04,退回\n",encoding="utf-8")
    (tmp_path/"p.csv").write_text(
        "wh,lo,hi\nz1,2024-05-01,2024-05-03\nz1,2024-05-02,2024-05-04\n"
        "z2,2024-05-03,2024-05-07\n",encoding="utf-8")
    cfg=LocalWorkspace.model_validate(dict(purpose="test",sources={
        "parcel":dict(file="b.csv",primary=["id"],label="包裹登记",
                      columns={"id":"id","warehouse":"house","recorded":None,"stage":None},
                      labels={"id":"流水号","warehouse":"仓储点","recorded":"寄出日","stage":"包裹状态"}),
        "rules":dict(file="p.csv",primary=["wh","lo"],label="承运协议",
                      columns={"wh":"house","lo":None,"hi":None},
                      labels={"wh":"仓储点","lo":"生效日","hi":"失效日"})}))
    return cfg,load_tables(cfg,tmp_path)


Q="已出仓的包裹中，寄出日找不到有效的承运协议的有多少笔？不含生效日，含失效日。只需要总数。"
RIGHT=("SELECT COUNT(*) AS n FROM parcel p LEFT JOIN rules r ON p.warehouse=r.wh AND "
       "p.recorded>r.lo AND p.recorded<=r.hi WHERE p.stage='出仓' AND r.wh IS NULL")


class Host:
    model=SimpleNamespace(model="unit")
    def __init__(self,bad):
        self.sent=[]
        self.receipts=[]
        self.plans=iter([dict(action="investigate",sources=["parcel","rules"]),dict(sql=bad),
                         dict(sql=RIGHT),dict(keep=True)])
    def __call__(self,messages):
        self.sent.append(json.dumps(messages,ensure_ascii=False))
        self.receipts.append({})
        return json.dumps(next(self.plans)),"stop",len(self.receipts)


@pytest.mark.parametrize("sql",[RIGHT.replace("COUNT(*)","COUNT(r.wh)"),RIGHT.replace("LEFT JOIN","INNER JOIN")])
def test_zero_does_not_prove_the_absence_of_gaps(tmp_path,source,sql):
    cfg,tables=source
    client=Host(sql)
    result=run(cfg,tmp_path,tables,_local_scope(cfg),Q,client)
    assert result.status=="candidate",result.reason
    assert len(client.receipts)==4
    proof=result.planning["execution"]
    assert proof["measurement_conflicts"][0]["check"]=="validity_absence"
    assert proof["validity_absence"]["verified"]
    assert result.value["rows"][0][0]==3
    assert all("退回" not in s and "2024-05" not in s for s in client.sent)
    assert "interval_coverage_disagreement" in client.sent[2]


@pytest.mark.parametrize("extra",["各部门分别统计","按部门分组","只统计本月","去重后","12月","工时大于三小时"])
def test_do_not_assume_scope_with_more_than_one_business_constraint(source,extra):
    cfg,tables=source
    rule=dict(event=["parcel","recorded"],start=["rules","lo"],end=["rules","hi"],lower=">",upper="<=")
    q=[dict(source="parcel",field="stage",value="出仓")]
    params=(rule,q,cfg,tables,{n:n for n in tables})
    assert validity_absence.prepare(Q,*params).expected==3
    assert validity_absence.prepare(Q+extra,*params) is None


def test_one_per_document_is_not_one_output_row_per_document():
    query="SELECT branch,COUNT(*) AS n FROM shipments GROUP BY branch,platform"
    labels={"shipments":{"columns":{"branch":"作业区"}}}
    def guard(q):
        return output_grain.inspect(q,labels,query,["作业区","张数"],[("中区",1),("中区",2)])
    assert guard("各作业区有多少笔订单？每笔不管分装几次都只算一次。")["repeated"]==1
    assert guard("各作业区出现过多少种不同的批号？")["repeated"]==1
    assert not guard("各作业区有多少笔订单？请列出每笔的明细。")
    assert not guard("各作业区有多少笔订单？每笔只算一次，列出每笔一行。")
