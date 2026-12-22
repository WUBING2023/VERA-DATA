"""Cross-site dispatch, not a copy of the clinical development task."""
import json

import pytest

from nexus.harness import business_filters, paired_events
from nexus.harness.local import LocalWorkspace, load_tables


BOTH = "按班组汇总运单数，每个运单仅计一次。揽件后1至3小时内有入库的扫码，且揽件后2至4天有妥投的记录，均含两端。"
ABSENT = BOTH.replace("且","但").replace("天有妥投","天从未妥投")
PLAN = """
WITH a AS (SELECT DISTINCT x,y FROM scan WHERE state='入库' AND n BETWEEN 1 AND 3),
 b AS (SELECT depot, seq, code AS flag, days FROM finish),
 c AS (SELECT DISTINCT seq, depot FROM b WHERE flag='妥投' AND days BETWEEN 2 AND 4)
SELECT u.unit, COUNT(*) AS total FROM orders u JOIN a ON a.x=u.job AND a.y=u.site
JOIN c ON c.seq=u.job AND c.depot=u.site GROUP BY u.unit
"""


@pytest.fixture
def inputs(tmp_path):
    specs={}
    def add(key, cols, namespaces, labels, ids, rows):
        path=tmp_path/(key+".ndjson")
        path.write_text("".join(json.dumps(dict(zip(cols,row)))+"\n" for row in rows),encoding="utf-8")
        specs[key]=dict(file=path.name, columns=dict(zip(cols,namespaces)),
                        labels=labels,primary=ids)
    add("orders", ["site","job","unit"],["location","parcel",None],{"unit":"班组"},
        ["site","job"],[["A",1,"东"],["B",1,"西"],["A",2,"南"],["B",2,"西"],["A",3,"东"]])
    add("scan",["x","y","n","state"],["parcel","location",None,None],
        {"n":"距揽件小时数","state":"扫描状态"},[],
        [[1,"A",1,"入库"],[1,"A",2,"入库"],[1,"B",1,"退回"],[2,"A",3,"入库"],
         [2,"B",2,"入库"],[3,"A",4,"入库"]])
    add("finish",["seq","depot","days","code"],["parcel","location",None,None],
        {"days":"距揽件天数","code":"配送结果"},[],
        [[1,"A",2,"妥投"],[1,"A",3,"拒收"],[1,"B",4,"妥投"],[2,"A",5,"妥投"],
         [3,"A",4,"妥投"]])
    workspace=LocalWorkspace(sources=specs)
    tables=load_tables(workspace,tmp_path)
    return (workspace,tables,{t:t for t in tables},
            {t:{"columns":dict.fromkeys(src.fields)} for t,src in tables.items()})


def test_both_and_no_matching_detail_are_different_memberships(inputs):
    claim=paired_events.bind(BOTH,*inputs)
    assert claim.matches([["东",1]])
    assert claim.matches([[0,"西"],[1,"东"],[0,"南"]])
    assert claim.binding["events"][0]["keys"]==["y","x"]
    assert claim.proof()["operation"]=="present"
    assert not claim.matches([["东",2]])  # two scans
    assert not claim.matches([["西",1]])  # same total, wrong assignment
    assert not claim.matches([["东",1],["东",1]])
    assert not claim.matches([["东",1],["不存在",0]])
    assert not claim.matches([["东",True]])
    assert not claim.matches([])
    other=paired_events.bind(ABSENT,*inputs)
    assert other.proof()["operation"]=="absent"
    # Both no delivery at all and a delivery outside the time range. A refusal
    # plus a correct delivery for the same order does not count as absent.
    assert other.matches([["南",1],["西",1]])
    assert not other.matches([["东",1],["南",1]])


@pytest.mark.parametrize("change",[
    ("且","或者"),("仅计一次","计多次"),("含两端","不含首尾"),
    ("天有妥投","天有其他"),("天有妥投","天有妥投失败"),("按班组","按产品"),("揽件后2","出库后2"),
    ("1至3","4至3"),("运单数","运单数，仅限2024年"),
])
def test_unclear_scope_never_guessed(inputs,change):
    assert paired_events.bind(BOTH.replace(*change),*inputs) is None


def test_ungranted_ambiguous_or_orphan_rows_do_not_imply_a_link(inputs):
    visible=inputs[3]["scan"]["columns"]
    visible.pop("state")
    assert paired_events.bind(BOTH,*inputs) is None
    visible["state"]=None
    rows=inputs[1]["scan"].records
    rows[0]["data"]["x"]=998
    assert paired_events.bind(BOTH,*inputs) is None
    rows[0]["data"]["x"]=1
    rows[0]["data"]["n"]="一小时"
    assert paired_events.bind(BOTH,*inputs) is None


def test_dropped_conditions_wrong_values_and_nonfilters_are_rejected(inputs):
    claim=paired_events.bind(BOTH,*inputs)
    def issue(stmt):
        return business_filters.contradiction(stmt,BOTH,[],inputs[-1],required=claim.binding["events"])
    assert issue(PLAN) is None
    assert issue(PLAN.replace("state='入库'","'入库'=state")) is None
    for change in ("state IS NOT NULL", "state='已入库'", "state='入库' OR state='退回'",
                   "'入库'='入库'", "NOT (state='入库')"):
        bad=issue(PLAN.replace("state='入库'",change))
        assert bad==dict(check="paired_events",problem="missing_exact_condition",fields=[["scan","state"]])
    assert issue(PLAN.replace("flag='妥投'", "flag='拒收'"))["fields"]==[["finish","code"]]
    assert "东" not in json.dumps(claim.binding,ensure_ascii=False)
    assert "拒收" not in json.dumps(claim.binding,ensure_ascii=False)


def test_registered_dispatch_offline_and_agent_keep_all_conditions(inputs, tmp_path):
    from nexus.studio.catalog import open_local
    from nexus.studio.metrics import Measure
    from nexus.studio.session import Session
    cfg=inputs[0]
    cfg.sources["orders"].label="运单"
    cfg.sources["scan"].label="扫码流水"
    cfg.sources["finish"].label="派送记录"
    path=tmp_path/"scope.json"
    path.write_text(cfg.model_dump_json(),encoding="utf-8")
    before={p.name:p.read_bytes() for p in tmp_path.iterdir()}
    q="按班组计算运单数量。揽件后1至3小时内有入库的扫码，且揽件后2至4天有妥投的派送记录。均含两端。每个运单仅计一次。"
    for agent in (False,True):
        session=Session(open_local(path,10),agent=agent)
        revision=session.info()["snapshot"]
        one=session.ask(q,revision)
        assert one["status"]=="candidate" and one["rows"]==[["东","1"]]
        assert one["model_calls"]==0 and one["verification"]["verified"]
        assert not one["published"] and not one["source_writes"]
        negative=q.replace("且","但").replace("有妥投","从未妥投")
        two=session.ask(negative,revision)
        assert sorted(two["rows"])==[["南","1"],["西","1"]]
        assert two["paired_events"]["operation"]=="absent"
        with pytest.raises(ValueError,match="paired_question_required"):
            session.ask(q,revision,measurement=Measure(base="orders"))
        for partial in ("只看夜间的记录。"+q, q+"限直达。", q.replace("扫码","派送"),
                        q.replace("含两端","不含两端"),q.replace("且","或者")):
            with pytest.raises(ValueError,match="unsupported_pair_scope"):
                session.ask(partial,revision)
        with pytest.raises(ValueError,match="snapshot_changed"):
            session.ask(q,"1"*64)
    assert before=={p.name:p.read_bytes() for p in tmp_path.iterdir()}


def test_invalid_host_plan_gets_a_bounded_hint_without_private_fields():
    from nexus.studio.mcp import failed
    answer=failed(ValueError("paired_question_required"))
    assert answer["status"]=="review" and not answer["published"] and not answer["source_writes"]
    hint=answer["binding_hint"]
    assert hint["tool"]=="nexus_ask" and hint["optional_arguments"]=={}
    assert hint["keep"]==["question","snapshot"] and hint["omit"]==["check","plan"]
    for reason in ("snapshot_changed","row_table_denied","unsupported_pair_scope","private detail"):
        err=failed(ValueError(reason))
        assert "binding_hint" not in err and "private detail" not in str(err)
