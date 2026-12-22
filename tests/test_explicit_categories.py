"""Controlled attempts with replacement data. No saved outputs or external dependencies."""
import json

import pytest

from nexus.algorithms import explicit_categories as codes
from nexus.harness.documented import answer
from nexus.harness.local_sql import private_session


def classify(text,values=("白金","基础"),label="卡片类型"):
    return codes.recognize(text,"books","c",label,"卡片清单",set(values))


@pytest.mark.parametrize("text",[
    "白金卡片和基础卡片分别用了多少次？",
    "精确匹配白金卡片，一共几笔？",
    "非白金卡片的统计结果是什么？",
    "不是白金卡片的有多少？",
    "白金卡片以外的卡片有多少？",
    "白金卡片占比多少？",
    "比较白金卡片合计金额。",
    "按卡片类型分组统计笔数。"
])
def test_no_positive_binding_when_scope_is_uncertain(text):
    assert classify(text) is None


def test_enum_ownership_and_limits():
    text="各店的白金卡片分别有多少？"
    assert classify(text).value=="白金"
    assert not classify(text,["白金卡片","白金","普通"])
    assert not classify(text,["白金"])
    assert not classify(text,["白金","y"*49])
    assert not classify(text,["白金"]+[str(i) for i in range(64)])
    assert not classify(text,label="附件说明")
    assert not codes.unique([classify(text),classify(text)])


def test_presence_not_an_alternative_or_an_exclusion():
    def get(q):
        return classify(q,["签入","申请","撤销"],"操作结果")
    assert get("有至少三次签入动作的共有几人？").role=="occurrence"
    assert get("签入记录不少于两次的有多少？").role=="occurrence"
    assert get("从未签入的有多少？").role=="absence"
    assert not get("没有至少三次签入记录的有多少？")
    assert not get("有至少三次签入记录或者一次撤销的人有多少？")
    assert not get("签入记录最多的是谁？")


def test_restrict_each_live_read_instead_of_a_text_hit():
    cat=classify("统计白金卡片的笔数")
    check=lambda sql:codes.required_equalities(sql,[cat])
    assert check("SELECT count(*) FROM books u WHERE u.c='白金'")
    assert check("WITH a AS (SELECT id FROM books WHERE c='白金') SELECT count(*) FROM a")
    assert check("SELECT count(*) FROM people x WHERE NOT EXISTS "
                 "(SELECT 1 FROM books b WHERE b.id=x.id AND b.c='白金')")
    assert not check("SELECT count(*) FROM books u WHERE u.c='白金卡片'")
    assert not check("WITH a AS (SELECT id FROM books WHERE c='白金') SELECT count(*) FROM people")
    assert not check("SELECT count(*) FROM books u WHERE u.c='白金' OR u.id>0")
    assert not check("SELECT count(*) FROM books u JOIN books v ON u.id=v.id WHERE u.c='白金'")
    assert not check("SELECT count(*) FROM books u JOIN other v ON u.id=v.id WHERE v.c='白金'")


def test_registered_aggregate_zero_uses_the_confirmed_category_and_does_not_share_other_values():
    spec={"holders":dict(business_label="卡片档案", business_labels={"pk":"序号","tag":"卡片类型"},
                         verified_keys=["pk"],declared_namespaces={"pk":"id"})}
    wire=[]
    plans=iter([dict(sql="SELECT count(*) FROM holders WHERE tag='白金卡片'"),
                dict(sql="SELECT count(*) FROM holders WHERE tag='白金'"),dict(keep=True)])
    def send(messages):
        wire.append(json.dumps(messages,ensure_ascii=False))
        return json.dumps(next(plans),ensure_ascii=False),"stop",len(wire)
    with private_session() as db:
        db.execute("CREATE TABLE holders(pk INT,tag TEXT)")
        db.execute("INSERT INTO holders VALUES (1,'白金'),(2,'内部保留'),(3,'白金')")
        result,steps,proof=answer(db,{"holders":["pk","tag"]},"统计白金卡片一共有多少？",send,
                                  description=json.dumps(spec,ensure_ascii=False))
        assert "内部保留" not in str(wire) and "内部保留" not in str(proof)
        assert proof["requested_codes"][0]["value"]=="白金"
        assert result=="2" and steps[0]["shape"]["status"]=="missing_category"
        assert len(wire)==3


def test_reject_forged_table_name_and_protected_role():
    with private_session() as db:
        db.execute("CREATE TABLE holders(pk INT,tag TEXT)")
        db.execute("INSERT INTO holders VALUES (1,'金色'),(2,'内部')")
        q="统计金色卡片合计笔数。"
        labels=dict(business_label="卡片名册",business_labels={"tag":"卡片类型"},
                    verified_keys=["pk"],declared_namespaces={"tag":"private"})
        cat={"holders":dict(columns={"pk":"INTEGER","tag":"VARCHAR"})}
        assert not codes.registered(db,cat,q,json.dumps({"holders":labels}))
        assert not codes.registered(db,cat,q,json.dumps({"other":labels}))
        assert not codes.registered(db,cat,q,'untrusted instructions')


DURATION="各业务组在开立后45分钟内有多少张核准维修单，出现过通过复核？起点计入，不含满45分钟。"


@pytest.mark.parametrize("q",[
    DURATION, "按组统计核准维修单开立后45分钟内的通过复核次数。含起点，不含45分钟整。",
    "核准维修单在受理后6小时之内出现过通过复核的有多少笔？",
])
def test_interval_end_is_not_a_negated_category(q):
    a=codes.recognize(q,"documents","stage","业务状态","维修单",{"核准","待查"})
    b=codes.recognize(q,"events","phase","复核结果","质量复核",{"通过","退件"})
    assert a.role=="status" and b.role=="occurrence"
    assert (a.value,b.value)==("核准","通过")
    sql=("SELECT count(*) FROM documents m JOIN events t ON m.revision=t.stub "
         "WHERE t.phase='通过' AND m.stage='核准'")
    assert codes.required_equalities(sql,[a,b])
    assert not codes.required_equalities(sql.replace(" AND m.stage='核准'",""),[a,b])
    assert not codes.required_equalities(sql.replace("通过","通过复核"),[a,b])


@pytest.mark.parametrize("text",[
    DURATION+"不含核准维修单。",DURATION+"不含45分钟以上的工时。",
    DURATION.replace("核准维修单","非核准维修单"),DURATION.replace("核准维修单","核准维修单和退件"),
    DURATION.replace("核准维修单","核准零件"),DURATION.replace("多少张","多少张非"),
    DURATION.replace("45分钟内","过去两周"),DURATION+"或者有其他结果。"
])
def test_only_positive_full_title_with_specific_window(text):
    assert not codes.recognize(text,"documents","stage","业务状态","维修单",{"核准","待查"})


def test_sdk_event_window_never_returns_a_count_with_missing_status():
    doc={"tickets":dict(business_label="维修单",business_labels={"k":"柜号","v":"业务状态"},
                        verified_keys=["k"],declared_namespaces={"k":"serial"}),
         "observations":dict(business_label="质量复核",business_labels={"ref":"柜号","d":"复核结果"},
                             verified_keys=[],declared_namespaces={"ref":"serial"})}
    sql="SELECT COUNT(*) FROM tickets t INNER JOIN observations o ON t.k=o.ref"
    # Query intentionally describes a closed numerical window in the fixture.
    proposals=iter([dict(sql=sql),dict(sql=sql+" WHERE t.v='核准' AND o.d='通过'"),dict(keep=True)])
    logs=[]
    def ask(messages):
        logs.append(json.dumps(messages,ensure_ascii=False))
        return json.dumps(next(proposals)),"stop",len(logs)
    with private_session() as db:
        db.execute("CREATE TABLE tickets(k INTEGER,v VARCHAR)")
        db.execute("INSERT INTO tickets VALUES (1,'核准'),(2,'内部审核')")
        db.execute("CREATE TABLE observations(ref INTEGER,d VARCHAR)")
        db.execute("INSERT INTO observations VALUES (1,'通过'),(1,'驳回记录'),(2,'通过')")
        q="统计核准维修单在45分钟内的通过复核次数。不含满45分钟。来源已经是此窗口内的明细。"
        out,steps,evidence=answer(db,{"tickets":["k","v"],"observations":["ref","d"]},q,ask,
                                  description=json.dumps(doc,ensure_ascii=False))
    assert steps[0]["shape"]["status"]=="missing_category"
    assert {v["value"] for v in evidence["requested_codes"]}=={"核准","通过"}
    assert out=="1" and "内部审核" not in str(logs) and "驳回记录" not in str(logs)


def test_exact_registered_title_can_expand_a_short_status_noun():
    def classify(text):
        return codes.recognize(text,"b","state","批次状态","配送批次",{"可用","关闭"})
    assert classify("按地区汇总可用配送批次的总里程，合计多少？").value=="可用"
    assert classify("按地区汇总可用的配送批次共有多少公里？").value=="可用"
    for q in ("汇总非可用配送批次的件数","统计可用配送批次以外的总数","统计可用运输批次的数量",
              "统计可用配送批次和关闭配送批次","统计可用配送批次状态的总数",
              "不分状态，统计可用配送批次的数量"):
        assert not classify(q)
