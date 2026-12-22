"""Unrelated warehouse, settlement and tax cases. No benchmark fixtures."""
import json
from decimal import Decimal

import pytest

from nexus.studio.balance import Balance, BoundBalance
from nexus.studio.catalog import open_local,read_snapshot
from nexus.studio.metrics import Measure
from nexus.studio.session import Session,failed


Q="按货站统计运单运费金额，主单只算已签收，扣除已到账赔款金额。运费用元，赔款用分。"
MASTER="field,ticket,hub,freight,stage\nA,07,北,0.11,已签收\nB,07,北,103.33,未签收\nC,07,东,74.08,已签收\nA,08,北,130.01,已签收\n"
LINES="txn,branch,number,recovery,state\nr1,A,07,1,已到账\nr2,A,07,2,已到账\nr3,B,07,9930,已到账\nr4,A,08,881,作废\n"


def warehouse(folder,lines=LINES,main=MASTER):
    (folder/"transactions.csv").write_text(lines,"utf8")
    (folder/"shipping.csv").write_text(main,"utf8")
    cfg=folder/"workspace.json"
    cfg.write_text(json.dumps({"sources":{
        "consignment":{"label":"运单","file":"shipping.csv","primary":["field","ticket"],
            "columns":{"field":"warehouse","ticket":"ticket","hub":None,"freight":None,"stage":None},
            "labels":{"field":"出发地","ticket":"托运号","hub":"货站","freight":"运费金额","stage":"签收状态"}},
        "payment":{"file":"transactions.csv","primary":["txn"],"columns":{"txn":"entry",
            "branch":"warehouse","number":"ticket","recovery":None,"state":None},
            "labels":{"recovery":"赔款金额","state":"处理结果"}}}}),"utf8")
    return cfg


def fixture(folder,**kw):
    slot=open_local(warehouse(folder,**kw),preview=10)
    return Session(slot,agent=True),read_snapshot(slot)[-1]


def spec(**kw):
    return Balance.model_validate(dict(parent="consignment",detail="payment",amount="freight",group="hub",
        adjustment="recovery",operation="subtract",unit="hundredths",parent_filter={"field":"stage","value":"已签收"},
        detail_filter={"field":"state","value":"已到账"})|kw)


def test_reconcile(tmp_path):
    service,snap=fixture(tmp_path)
    result=service.ask(Q,snap,measurement=spec())
    proof=result["verification"]
    assert proof["entries"]==2 and proof["accepted"]==3 and proof["zero_detail"]==2 and proof["keys"]==2
    assert result["rows"]==[["东","1","74.08","0.00","74.08"],["北","2","130.12","0.03","130.09"]]
    assert result["status"]=="candidate" and result["source_writes"]==0 and result["published"] is False
    assert result["methods"]==["plan_and_read"] and result["model_calls"]==0
    tables=read_snapshot(service.slot)[0]
    bound=BoundBalance(service.slot.workspace,tables,Q,spec())
    assert bound.verify(result)["cells"]==10
    result["rows"][1][-1]=Decimal("130.10")
    with pytest.raises(ValueError,match="mismatched_metric"):
        bound.verify(result)
    result["rows"][1]=result["rows"][0]
    with pytest.raises(ValueError,match="mismatched_group"):
        bound.verify(result)


def test_split_actions_do_not_inflate(tmp_path):
    service,snap=fixture(tmp_path)
    q="按货站统计运单运费金额，加上所有赔款金额。单位相同。"
    plan=spec(parent_filter=None,detail_filter=None,operation="add",unit="same")
    candidate=service.ask(q,snap,measurement=plan)
    assert candidate["rows"][-1]==["北","3","233.45","10814.00","11047.45"]
    assert candidate["verification"]["entries"]==4


@pytest.mark.parametrize("overrides,reason",[
    ({"unit":"same"},"ambiguous_adjustment"),({"operation":"add"},"ambiguous_adjustment"),
    ({"group":"stage"},"invalid_binding"),({"detail_filter":None},"ambiguous_adjustment"),
    ({"parent_filter":None},"ambiguous_adjustment"),
    ({"parent_filter":{"field":"stage","value":"未签收"}},"ambiguous_adjustment"),
    ({"detail_filter":{"field":"state","value":"已到账' OR 1=1"}},"ambiguous_adjustment"),
    ({"adjustment":"number"},"invalid_binding")])
def test_cannot_change_grain_or_intent(tmp_path,overrides,reason):
    service,snap=fixture(tmp_path)
    with pytest.raises(ValueError,match=reason):
        service.ask(Q,snap,measurement=spec(**overrides))


def test_stop_on_missing_units_or_intervals(tmp_path):
    service,snap=fixture(tmp_path)
    for text,why in [
        (Q+"仅看上个月","event_window_not_registered"),
        (Q.replace("元，赔款用分","分，赔款用元"),"units_unconfirmed"),
        (Q.replace("运费用元，赔款用分。",""),"units_unconfirmed"),
        (Q+"排除有多笔的运单","ambiguous_adjustment")]:
        with pytest.raises(ValueError,match=why):
            service.ask(text,snap,measurement=spec())
    with pytest.raises(ValueError,match="adjustment_plan_needed") as exc:
        service.ask(Q,snap,measurement=Measure(base="consignment"))
    assert failed(exc.value)["status"]=="review"


def test_missing_branch_and_fractional_cents(tmp_path):
    for lines,reason in [
        (LINES+"r5,D,07,1,已到账\n","relationship_incomplete"),
        (LINES+"r5,A,08,0.1,已到账\n","invalid_money"),
        (LINES+"r5,A,08,-2,已到账\n","invalid_money"),
        (LINES+"r5,A,08,,已到账\n","invalid_money")]:
        service,snap=fixture(tmp_path,lines=lines)
        with pytest.raises(ValueError,match=reason):
            service.ask(Q,snap,measurement=spec())


def test_list_conjunction_is_not_an_addition():
    from nexus.studio.balance import guard
    guard("Report statements, plus the four columns: original in dollars minus credits in cents.",spec())
    for text,reason in [
        ("Given all invoices, add fees in dollars minus rebates in cents.","ambiguous_adjustment"),
        ("Please do not deduct fees in cents from items in dollars.","units_unconfirmed"),
        ("Do not subtract costs, both in dollars.","ambiguous_adjustment"),
        ("Add payments in dollars and credits in euros.","units_unconfirmed"),
        ("运费用人民币元，赔款用美元，主单金额加上明细。","units_unconfirmed"),
        ("主单款项减去调整金额又加上原金额。单位相同。","ambiguous_adjustment")]:
        with pytest.raises(ValueError,match=reason):
            guard(text,spec())


@pytest.mark.parametrize("once,extra",[
    ("Count each sale only once.","Only processed sales."),
    ("主单只算一次。","只算已签收的单据。"),
    ("每张订单只计入一次。","只保留有效明细。")])
def test_count_once_keeps_all_groups_but_never_forgets_a_limit(tmp_path,once,extra):
    service,snap=fixture(tmp_path)
    q="按货站统计运单运费金额，扣除赔款金额。运费用元，赔款用分。"+once
    plan=spec(parent_filter=None,detail_filter=None)
    verified=service.ask(q,snap,measurement=plan)
    assert verified["verification"]["accepted"]==4
    with pytest.raises(ValueError,match="ambiguous_adjustment"):
        service.ask(q+extra,snap,measurement=plan)
