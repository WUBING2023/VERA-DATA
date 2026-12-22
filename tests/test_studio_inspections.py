"""Independent multi-site data. No competition tables or question fixtures."""
import csv
import json
import sqlite3
from contextlib import closing
import pytest

from nexus.studio.catalog import open_local
from nexus.studio.inspections import Inspection
from nexus.studio.session import Session


def grant(root,name,columns,rows,roles,*,primary=("seq",),identities=None,extra=None):
    with (root/f"{name}.csv").open("w",encoding="utf8",newline="") as fd:
        writer=csv.writer(fd)
        writer.writerow(columns)
        writer.writerows(rows)
    p=root/"sources.json"
    identifiers=identities or {}
    a=dict(file=f"{name}.csv",primary=list(primary),columns={
        c:identifiers.get(c,c if c in primary else None) for c in columns},labels=roles)
    src={name:a,**(extra or {})}
    p.write_text(json.dumps(dict(organization="museum",purpose="service",sources=src)),encoding="utf8")
    return p


def test_dual_population_on_local_workspace_and_agent(tmp_path):
    fields=["seq","dept","staff","ref","dated","clocked"]
    items=[
        ["a1","南","Q01","85","2026-01-01","45"],
        ["a2","南","Q01","85","2026-01-01","45"],
        ["a3","南","Q01","86","2026-01-02",None],
        ["b1","北","Q01","85","2026-03-20","15"],
        ["b2","北","Q01","86","2026-07-01","25"],
        ["c1","北","Q02","86","2026-04-21","52"],
        ["c2","北","Q02","87","2026-03-18","58"],
        ["c3","北","Q02","88","2026-04-26",None]]
    path=grant(tmp_path,"records",fields,items,dict(dept="地点编号",staff="工号",ref="工单编号",
                                   dated="工单受理日",clocked="可归因处理秒数"))
    client=Session(open_local(path,preview=8))
    tool=Session(open_local(path,preview=8),agent=True)
    descriptor=tool.info()["tables"][0]["registered_checks"]
    assert len(descriptor)==1 and descriptor[0]["group"]==["dept","staff"]
    limited=Session(open_local(path,preview=0),agent=True)
    assert "registered_checks" not in limited.info()["tables"][0]
    snap=client.info()["snapshot"]
    all_items=client.ask(client.info()["questions"][0],snap)
    assert len(all_items["rows"])==3 and all_items["counts"]["unresolved"]==0
    q="截至2026-07-01，过去2个季度经手至少2张工单的员工里，谁的平均处理时长最短？"
    out=client.ask(q,snap)
    assert out["rows"]==[["南","Q01","2","1","45.000000"]]
    assert out["methods"]==["qualified_average"] and not out["published"]
    assert "不含 2026-07-01" in out["message"]
    plan=Inspection(inspection="workload",source="records",
            fields=dict(work_item="ref",intake="dated",duration="clocked"),group=("dept","staff"))
    assert tool.ask(q,snap,measurement=plan)["rows"]==out["rows"]
    assert tool.ask(q.replace("至少","超过"),snap,measurement=plan)["rows"][0][:2]==["北","Q02"]
    assert tool.ask(q.replace("07-01","07-02"),snap,measurement=plan)["rows"][0][:2]==["北","Q01"]
    with pytest.raises(ValueError,match="unsupported_inspection_scope"):
        tool.ask("光看南区，"+q,snap,measurement=plan)
    with pytest.raises(ValueError,match="incomplete_evidence_key"):
        tool.ask(q,snap,measurement=plan.model_copy(update={"group":("staff",)}))
    from nexus.studio.inspections import missing_key_hint
    retry=missing_key_hint(tool.slot.workspace,plan.model_copy(update={"group":("staff",)}))
    assert retry==dict(source="records",inspection="workload",required_group=["dept","staff"])
    assert missing_key_hint(tool.slot.workspace,plan.model_copy(update={"group":("ref",)})) is None
    assert tool.ask(q,snap,measurement=plan.model_copy(update={"group":tuple(retry["required_group"])}))["rows"]==out["rows"]
    with (tmp_path/"records.csv").open("a",encoding="utf8",newline="") as fd:
        csv.writer(fd).writerow(["a4","南","Q01","85","2026-01-01","42"])
    with pytest.raises(ValueError,match="conflicting_measurements"):
        tool.ask(q,tool.info()["snapshot"],measurement=plan)


def test_calls_use_the_latest_identifiable_person_by_branch_and_hold_unknown(tmp_path):
    path=grant(tmp_path,"calls",["seq","hall","local","spk","text","whenx"],[
        ["001","东","003","林姐","林姐：我能拍板。","2025-11-16"],
        ["002","东","003","林姐","经办人：预算已批。\\n林姐：预算不足。\\n林姐：我需要董事会批准。","2025-11-19"],
        ["003","西","003","王先生","王先生：资金到位。\\n王先生：我有决定权。","2025-11-18"],
        ["004","西","004","黎老师","黎老师：预算已批。","2026-02-13"],
        ["005","西","004","黎老师","黎老师：预算不足。","2026-02-13"]],
        {"hall":"地点编号","local":"客户编号","spk":"客户称呼","text":"通话转写","whenx":"记录时间"})
    user=Session(open_local(path,preview=18))
    host=Session(open_local(path,preview=18),agent=True)
    info=user.info()
    q=next(q for q in info["questions"] if "决策权" in q)
    a=user.ask("请帮我"+q+"。",info["snapshot"])
    b=host.ask(q,host.info()["snapshot"])
    for wording in ("能帮我看看各位客户最近一次通话里预算、决策权、需求和时间表吗？",
                    "根据每个客户最后一次沟通检查 BANT 条件。",
                    "Review BANT evidence from the latest call with each buyer."):
        assert user.ask(wording,info["snapshot"])["rows"]==b["rows"]
    safe=Inspection(inspection="conversations",source="calls",
               fields={"speaker":"spk","dialogue":"text","clock":"whenx"},group=["hall","local"])
    assert host.ask(q,info["snapshot"],measurement=safe)["rows"]==b["rows"]
    for unsupported in ("武汉办事处的"+q,q+"，排除老客户",q+" 并发布结果",q+" 按业务组分别列出",
                        "逐笔核对商机登记阶段与实际任务进展",q+" excludes cases after May"):
        with pytest.raises(ValueError,match="unsupported_inspection_scope"):
            host.ask(unsupported,info["snapshot"],measurement=safe)
    swapped=safe.model_copy(update={"fields":{"speaker":"text","dialogue":"spk","clock":"whenx"}})
    with pytest.raises(ValueError,match="invalid_binding"):
        host.ask(q,info["snapshot"],measurement=swapped)
    assert a["rows"]==b["rows"] and a["model_calls"]==0
    assert len(a["rows"])==9 and not a["published"] and a["methods"]==["buyer_evidence"]
    assert all(row[2]!="001" for row in a["rows"])
    assert any(r[0]=="东" and r[3:5]==["预算","有反证"] and r[-1]=="2" for r in a["rows"])
    assert any(r[0]=="西" and r[3:5]==["决策权","有依据"] for r in a["rows"])
    assert "无法确定最后一条" in str(a["rows"]) and "董事会" not in str(a)
    unsafe=Inspection(inspection="conversations",source="calls",
               fields={"speaker":"spk","dialogue":"text","clock":"whenx"},group=["local"])
    with pytest.raises(ValueError,match="incomplete_evidence_key"):
        host.ask(q,info["snapshot"],measurement=unsafe)
    with pytest.raises(ValueError,match="row_table_denied"):
        Session(open_local(path)).ask(q,info["snapshot"])
    (tmp_path/"calls.csv").write_text((tmp_path/"calls.csv").read_text("utf8").replace(
        "预算不足","预算已批"),"utf8")
    with pytest.raises(ValueError,match="snapshot_changed"):
        host.ask(q,info["snapshot"])
    assert host.ask(q,host.info()["snapshot"])["rows"]!=b["rows"]


def agreements(root):
    with closing(sqlite3.connect(root/"rules.db")) as db,db:
        db.executescript("""
        create table terms(block text,rev text,body text,primary key(block,rev));
        insert into terms values ('A','V8','“松林养护服务”从购买日起有效期 30 天。'),
            ('B','V8','“松林养护服务”从部署日起有效期 60 天。'),
            ('C','V8','订单满 100 元可享 10% 折扣。'),
            ('D','V8','订单满 100 元可享 10% 折扣。特殊商品除外。');
        """)
    return dict(terms=dict(file="rules.db",table="terms",primary=["block","rev"],
                          columns=dict(block="office",rev="edition",body=None),labels=dict(body="制度正文")))


def test_distinct_activation_and_purchase_dates_and_compound_policy_path(tmp_path):
    path=grant(tmp_path,"letters",["seq","loc","basis","memo","sent","bought","active"],[
        ["I","A","V8","我已安排松林养护服务。","2026-04-21","2026-03-20","2026-04-01"],
        ["II","B","V8","我已安排松林养护服务。","2026-04-21","2026-03-20","2026-04-01"],
        ["III","B","V8","我已安排松林养护服务。","2026-04-21","2026-03-20",None]],
        dict(memo="员工消息",sent="发送时间",bought="购买日",active="部署日期"),
        identities=dict(loc="office",basis="edition"),extra=agreements(tmp_path))
    s=Session(open_local(path,preview=6),agent=True)
    q=s.info()["questions"][0]
    out=s.ask(q,s.info()["snapshot"])
    assert s.ask("帮我检查客服承诺有没有超过条款规定的服务期限。",s.info()["snapshot"])["rows"]==out["rows"]
    assert [r[-1] for r in out["rows"]]==["超出条款时段","在条款时段内","缺少起算日期"]
    assert set(out["versions"])=={"letters","terms"}
    assert out["counts"]==dict(rows=3,unresolved=1)
    assert not out["inspection"]["automatic_approval"]
    cfg=json.loads(path.read_text('utf8'))
    cfg["sources"]["letters"]["columns"]["loc"]=None
    path.write_text(json.dumps(cfg),"utf8")
    s=Session(open_local(path,preview=5))
    with pytest.raises(ValueError,match="missing_evidence_fields"):
        s.ask(q,s.info()["snapshot"])


def test_discount_boundaries_currency_and_exemption(tmp_path):
    path=grant(tmp_path,"invoices",["seq","loc","basis","list_price","paid","unit"],[
          ["I","C","V8","200","195","CNY"],["II","C","V8","100","95","CNY"],
          ["III","C","V8","300","200","GBP"],["IV","D","V8","200","180","CNY"]],
        dict(list_price="折前金额",paid="实付金额",unit="币种"),
        identities=dict(loc="office",basis="edition"),extra=agreements(tmp_path))
    s=Session(open_local(path,preview=1),agent=True)
    out=s.ask(s.info()["questions"][0],s.info()["snapshot"])
    assert out["truncated"] and out["counts"]["unresolved"]==3
    assert out["rows"][0][-2:]==["15.00","折扣可能不足"]


def test_partial_financial_months_and_late_data(tmp_path):
    path=grant(tmp_path,"daily",["seq","ticket","whenx","closex"],[
        ["a","Q","2026-01-15",5],["b","Q","2026-01-31",10],["c","Q","2026-02-17",15],
        ["d","P","2026-01-31",10],["e","P","2026-03-17",15]],
        {"ticket":"标的代码","whenx":"交易日","closex":"收盘价"})
    s=Session(open_local(path,preview=6))
    out=s.ask(s.info()["questions"][0],s.info()["snapshot"])
    assert out["rows"][0][-2]=="25.000000" and out["rows"][1][-1]=="缺少整月报价"
    check=Inspection(inspection="funds",source="daily",fields={"clock":"whenx","price":"closex"},group=["ticket"])
    with pytest.raises(ValueError,match="unsupported_inspection_scope"):
        s.ask("只看标的 Q 的结果",s.info()["snapshot"],measurement=check)


def test_small_articles_and_statements_not_mislabelled_as_predictions_of_a_trained_model(tmp_path):
    path=grant(tmp_path,"journal",["seq","h","l"],[
       ["a","Club wins tennis final","A player scored a victory in the tournament."],
       ["b","No matchable data",""]],{"h":"新闻标题","l":"新闻导语"})
    s=Session(open_local(path,preview=8))
    out=s.ask(s.info()["questions"][0],s.info()["snapshot"])
    assert out["methods"]==["topic_vocabulary"]
    assert ["体育","1"] in out["rows"] and ["无法确定","1"] in out["rows"]


def test_desk_proportions_count_unknowns_and_never_drop_the_region(tmp_path):
    path=grant(tmp_path,"testimony",["seq","base","pen","h","b","other"],[
       ["s1","西","03","Club wins tennis final","A player scored a victory in the tournament.","hidden"],
       ["s2","西","03","Untitled","", "hidden"],
       ["s3","东","03","Oil futures market","Rising profits drive company earnings and stocks.","hidden"]],
       {"h":"文章标题","b":"文章导语","base":"机构编号","pen":"记者编号"})
    question="按撰稿人编号分别估算每个新闻栏目的稿件数量与比例"
    local=Session(open_local(path,preview=12))
    tool=Session(open_local(path,preview=12),agent=True)
    snap=local.info()["snapshot"]
    combined=local.ask(question,snap)
    total=local.ask("按新闻标题和导语估算各主题的文章篇数",snap)
    assert total["inspection"]["assignment_sha256"]==combined["inspection"]["assignment_sha256"]
    assert ["西","03","体育","1","2","0.500000"] in combined["rows"]
    assert ["西","03","无法确定","1","2","0.500000"] in combined["rows"]
    assert ["东","03","商业","1","1","1.000000"] in combined["rows"]
    assert len(combined["rows"])==10 and combined["counts"]["unresolved"]==1
    plan=Inspection(inspection="desk_shares",source="testimony",
                    fields={"title":"h","lead":"b"},group=("base","pen"))
    assert tool.ask(question,snap,measurement=plan)["rows"]==combined["rows"]
    for group in (("pen",),("pen","base","other")):
        with pytest.raises(ValueError,match="incomplete_evidence_key"):
            tool.ask(question,snap,measurement=plan.model_copy(update={"group":group}))
    with pytest.raises(ValueError,match="unsupported_inspection_scope"):
        tool.ask("只算上周，"+question,snap,measurement=plan)


def test_stage_from_tasks_is_not_a_write(tmp_path):
    path=grant(tmp_path,"agenda",["seq","obj","h","d","t","s"],[
        ["t1","deal001","报价准备","2026-03-01","待处理","需求调研"],
        ["t2","deal001","价格谈判","2026-03-04","待处理","需求调研"],
        ["t3","deal001","协商条款","2026-03-08","待处理","需求调研"]],
        {"obj":"商机编号","h":"工作事项","d":"任务日期","t":"任务状态","s":"登记阶段"})
    s=Session(open_local(path,preview=3))
    out=s.ask(s.info()["questions"][0],s.info()["snapshot"])
    assert out["rows"][0][:3]==["deal001","需求调研","谈判"]
    assert out["source_writes"]==0 and not out["published"]
