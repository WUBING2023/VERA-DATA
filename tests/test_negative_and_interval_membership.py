"""Assurance checks using unrelated local schemas. No trial data or provider calls."""
import json
from types import SimpleNamespace

import pytest

from nexus.harness import population_filter, validity_window
from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.ordinary import run


class Plans:
    model=SimpleNamespace(model="test")
    def __init__(self,sources,queries):
        self.steps=iter([dict(action="investigate",sources=list(sources)),
                         *(dict(sql=q) for q in queries),dict(keep=True)])
        self.receipts=[]
        self.prompts=[]

    def __call__(self,messages):
        self.prompts.append(json.dumps(messages,ensure_ascii=False))
        self.receipts.append({})
        return json.dumps(next(self.steps,dict(abstain=True))),"stop",len(self.receipts)


def create(tmp_path,definitions):
    cfg={}
    for table,(name,primary,cols,data) in definitions.items():
        filename=table+".csv"
        (tmp_path/filename).write_text(",".join(cols)+"\n"+data,encoding="utf8")
        cfg[table]=dict(file=filename,primary=primary,label=name,
                        columns={c:k for c,(k,_) in cols.items()},
                        labels={c:l for c,(_,l) in cols.items()})
    system=LocalWorkspace.model_validate(dict(purpose="test",sources=cfg,allow_row_tables=True))
    return system,load_tables(system,tmp_path)


@pytest.fixture()
def sales(tmp_path):
    return create(tmp_path,dict(
        outlets=("门店名册",["place"],{"place":("place","门店编码"),"zone":(None,"结算区")},
                 "N,W\nS,W\nE,Z\n"),
        docs=("处置记录",["unit","id"],{"unit":("place","门店编码"),"id":("doc","流水号"),
              "stage":(None,"记录状态"),"bill":(None,"费用元")},
              "N,1,生效,30\nN,2,生效,20\nS,1,生效,20\nS,2,生效,25\nE,1,生效,42\nE,2,撤销,750\n"),
        logs=("复核日志",["n"],{"n":("n","事件编号"),"site":("place","门店编码"),
              "refid":("doc","流水号"),"decision":(None,"复核结果")},
              "A,N,1,同意\nB,N,1,同意\nC,N,1,退回\nD,S,1,退回\nE,S,2,同意\n")))


NEGATIVE="按结算区汇总从未同意过的生效记录的费用合计，单位元。没有任何复核的也要算。只返回结算区和费用总额。"
DENIED="""WITH active AS (
 SELECT d.unit AS unit1,d.id AS id1,d.bill AS amt,o.zone AS zone1
 FROM docs d JOIN outlets o ON o.place=d.unit WHERE d.stage='生效'),
matched AS (
 SELECT DISTINCT site,refid FROM logs WHERE decision='同意')
SELECT a.zone1, SUM(CAST(a.amt AS BIGINT)) AS n FROM active a
LEFT JOIN matched m ON a.unit1=m.site AND a.id1=m.refid
WHERE m.refid IS NULL GROUP BY a.zone1"""


@pytest.mark.parametrize("bad",[
    DENIED.replace("'同意'","'退回'"),
    DENIED.replace("a.unit1=m.site AND ",""),
    DENIED.replace("SUM(","2*SUM("),
    DENIED.replace("SUM(CAST","SUM(DISTINCT CAST"),
    DENIED.replace(" WHERE d.stage='生效'",""),
    DENIED.replace("LEFT JOIN matched","INNER JOIN matched"),
    DENIED.replace("a.id1=m.refid","a.unit1=m.refid"),
])
def test_survival_and_amounts_are_both_checked(tmp_path,sales,bad):
    cfg,t=sales
    engine=Plans(t,[bad,DENIED])
    out=run(cfg,tmp_path,t,_local_scope(cfg),NEGATIVE,engine)
    assert out.status=="candidate",out.reason
    assert sorted(out.value["rows"])==[("W",40),("Z",42)]
    assert out.value["checks"]["negative_membership"]["verified"]
    assert out.planning["execution"]["attempts"][0]["shape"]["status"]!="ok"
    assert all("750" not in p and '"retained"' not in p for p in engine.prompts)


@pytest.mark.parametrize("label",["操作类型", "变更事件类型", "审批动作类型"])
def test_excluding_event_type_preserves_unseen_and_rejected_parents(tmp_path,sales,label):
    cfg,t = sales
    cfg.sources["logs"].labels["decision"] = label
    out=run(cfg,tmp_path,t,_local_scope(cfg),NEGATIVE,Plans(t,[DENIED]))
    assert out.status=="candidate",out.reason
    assert sorted(out.value["rows"])==[("W",40),("Z",42)]
    assert out.value["checks"]["negative_membership"]["verified"]


def test_location_word_in_number_scope_is_not_a_repeated_eligibility_filter(sales):
    from nexus.harness.negative_membership import bind
    cfg,t = sales
    for tbl, col in [("docs","unit"),("logs","site"),("outlets","place")]:
        cfg.sources[tbl].labels[col] = "校区编码"
    cfg.sources["logs"].labels["decision"] = "操作类型"
    for record in t["docs"].records:
        if record["data"]["stage"] == "生效":
            record["data"]["stage"] = "在校"
    scoped = "流水号在校区之间可能重复。" + NEGATIVE.replace("生效","在校")
    guard = bind(scoped,cfg,t,{k:k for k in t})
    assert guard and guard.removed==2 and len(guard.retained)==3
    # No promotion of a location phrase alone to an implicit filter.
    assert not bind(scoped.replace("在校记录","记录"),cfg,t,{k:k for k in t})
    assert not bind(scoped.replace("在校记录","不在校记录"),cfg,t,{k:k for k in t})
    assert not bind(scoped.replace("在校记录","在校记录，在校优先"),cfg,t,{k:k for k in t})


def test_anti_join_impossible_without_positive_business_qualifier(sales):
    from nexus.harness.negative_membership import bind
    cfg,t=sales
    aliases={x:x for x in t}
    assert bind(NEGATIVE,cfg,t,aliases)
    for word in ["不是生效","未生效","生效或撤销","不包括生效","所有"]:
        assert not bind(NEGATIVE.replace("生效",word),cfg,t,aliases)
    assert not bind(NEGATIVE.replace("从未","已经"),cfg,t,aliases)


@pytest.fixture()
def shipments(tmp_path):
    return create(tmp_path,dict(
        moves=("装运清单",["a"],{"a":("shipment","运单号"),"b":("dock","码头编号"),
            "d":(None,"装运日"),"state":(None,"装运状态"),"tons":(None,"重量")},
            "T1,x,2024-02-01,发运,14\nT2,x,2024-02-03,发运,22\nT3,x,2024-02-05,发运,51\n"
            "T4,y,2024-02-03,发运,12\nT5,z,2024-02-05,发运,19\nT6,y,2024-02-03,撤销,900\n"),
        schedule=("码头排班",["k"],{"k":("plan","排班号"),"ky":("dock","码头编号"),
                  "from_d":(None,"开始日"),"until_d":(None,"结束日")},
                  "10,x,2024-02-01,2024-02-03\n11,x,2024-02-02,2024-02-04\n"
                  "12,y,2024-02-01,2024-02-03\n")))


COMMON="仅统计已发运的装运清单。看装运日是否落在该码头任一排班内，开始日和结束日都算。"
VALID=COMMON+"有排班覆盖的总重量是多少？"
SELECTED="""WITH base AS (SELECT DISTINCT s.a,s.tons FROM moves s
    INNER JOIN schedule r ON s.b=r.ky AND s.d BETWEEN r.from_d AND r.until_d
    WHERE s.state='发运') SELECT SUM(CAST(tons AS BIGINT)) AS total FROM base"""


@pytest.mark.parametrize("bad",[
    SELECTED.replace("DISTINCT ",""),
    SELECTED.replace("'发运'","'已发运'"),
    SELECTED.replace("BETWEEN r.from_d AND r.until_d","> r.from_d AND s.d <= r.until_d"),
    SELECTED.replace("SUM(","3*SUM("),
])
def test_union_of_multiple_allowed_windows(tmp_path,shipments,bad):
    cfg,t=shipments
    engine=Plans(t,[bad,SELECTED])
    out=run(cfg,tmp_path,t,_local_scope(cfg),VALID,engine)
    assert out.status=="candidate",out.reason
    assert out.value["rows"]==[(48,)]
    assert out.value["checks"]["validity_absence"]["method"]=="measured_event_membership"
    assert out.planning["execution"]["attempts"][0]["shape"]["status"]!="ok"


def test_conflicting_or_unidentified_interval_has_no_assumed_bounds(shipments):
    cfg,t=shipments
    aliases={n:n for n in t}
    observed={n:{"columns":list(tab.fields)} for n,tab in t.items()}
    inputs=(t,cfg,aliases,observed)
    assert validity_window.locate(VALID,*inputs)
    assert not validity_window.locate(VALID.replace("码头","港区"),*inputs)
    assert not validity_window.locate(VALID+"但不算开始日。",*inputs)
    assert not validity_window.locate(VALID.replace("都算","是否都算"),*inputs)
    assert not validity_window.locate(VALID.replace("都算","都算吗"),*inputs)
    assert population_filter.locate(VALID,cfg,t)["value"]=="发运"
    assert not population_filter.locate(VALID.replace("是否落在","是否已发运"),cfg,t)


@pytest.mark.parametrize("ambiguous",[True,False])
def test_match_requested_category_with_owner_noun_only(tmp_path,ambiguous):
    cfg,t=create(tmp_path,dict(
        items=("工装清册",["id"],{"id":("part","编号"),"g":(None,"品类")},
            "T,绝缘\nR,防火\n"+("E,绝缘工装\n" if ambiguous else ""))))
    request="2019 年和 2020 年分别用了多少件绝缘工装？"
    bound=population_filter.locate(request,cfg,t)
    assert bound is None if ambiguous else bound["value"]=="绝缘"
    for other in ["不包括绝缘工装","绝缘工装或者防火工装","字面为绝缘工装","未绝缘工装"]:
        assert not population_filter.locate(request.replace("绝缘工装",other),cfg,t)

@pytest.mark.parametrize("phrase",["没有排班保障", "缺少保障", "有保障"])
def test_scope_inclusion_is_conditional_on_source_label_and_not_on_any_coverage_word(shipments, phrase):
    from nexus.harness import validity_absence
    cfg,tables=shipments
    aliases={n:n for n in tables}
    observed={n:{"columns":list(tab.fields)} for n,tab in tables.items()}
    text=("只看已发运的装运清单。按装运日判断该码头是否有排班提供保障，开始日与结束日均计入。"
          +phrase+"的装运合计重量是多少？")
    def resolve(system):
        valid=validity_window.locate(text,tables,system,aliases,observed)
        qualifiers=population_filter.conditions(population_filter.locate(text,system,tables))
        assert len(qualifiers)==1 and qualifiers[0]["value"]=="发运"
        return validity_absence.prepare(text,valid,qualifiers,system,tables,aliases)
    # Do not relabel ordinary schedules as insurance.
    assert resolve(cfg) is None
    evidence=cfg.sources["schedule"].model_copy(update={"label":"码头保障期限"})
    registered=cfg.model_copy(update={"sources":{**cfg.sources,"schedule":evidence}})
    check=resolve(registered)
    expected=48 if phrase=="有保障" else 70
    assert check.matches([(expected,)])
    assert not check.matches([(0,)])
    assert not check.matches([(expected+22,)])


# A grouping task may arrive with an explicit output contract from a builder.
# Every surviving document and the final amount still have to agree.
NEGATIVE_CHAIN="""WITH active AS (
 SELECT d.unit AS loc,d.id AS ticket,d.bill AS amt FROM docs d WHERE d.stage='生效'),
seen AS (SELECT DISTINCT l.site,l.refid,l.decision FROM logs l),
remaining AS (
 SELECT x.loc,x.ticket,x.amt FROM active x LEFT JOIN seen s
 ON s.site=x.loc AND s.refid=x.ticket AND s.decision='同意' WHERE s.site IS NULL),
per_site AS (SELECT loc,SUM(CAST(amt AS BIGINT)) AS due FROM remaining GROUP BY loc)
SELECT o.zone AS region,SUM(COALESCE(v.due,0)) AS amount
FROM outlets o LEFT JOIN per_site v ON o.place=v.loc GROUP BY o.zone"""


class BuildPlans(Plans):
    def __init__(self,tables,queries):
        super().__init__(tables,queries)
        self.steps=iter([dict(action="build",sources=list(tables),
                              bindings={k:list(t.fields) for k,t in tables.items()},
                              columns=["region","amount"],grain=["region"],required=["amount"]),
                         *(dict(sql=q) for q in queries),dict(keep=True)])


@pytest.mark.parametrize("join",["LEFT JOIN","INNER JOIN"])
def test_contracted_negative_sum_proves_membership_and_grain(tmp_path,sales,join):
    cfg,t=sales
    q=NEGATIVE_CHAIN.replace("LEFT JOIN per_site",join+" per_site")
    engine=BuildPlans(t,[q])
    out=run(cfg,tmp_path,t,_local_scope(cfg),NEGATIVE,engine)
    assert out.status=="candidate",out.reason
    assert sorted(out.value["rows"])==[("W",40),("Z",42)]
    checks=out.value["checks"]
    assert checks["negative_membership"]["verified"]
    assert checks["grain"]["repeated"]==0 and not checks["audit"]["violations"]
    if join=="LEFT JOIN":
        assert checks["population_equivalence"]["unmatched"]==0
    assert all('"retained"' not in p and "750" not in p for p in engine.prompts)


@pytest.mark.parametrize("bad",[
    NEGATIVE_CHAIN.replace("'同意'","'退回'"),
    NEGATIVE_CHAIN.replace("s.site=x.loc AND ",""),
    NEGATIVE_CHAIN.replace("SUM(COALESCE","2*SUM(COALESCE"),
    NEGATIVE_CHAIN.replace("d.stage='生效'","d.stage='撤销'"),
    NEGATIVE_CHAIN.replace("LEFT JOIN seen","INNER JOIN seen"),
    NEGATIVE_CHAIN.replace("GROUP BY o.zone","GROUP BY o.zone,o.place"),
    NEGATIVE_CHAIN.replace(" AS amount"," AS wrong_name"),
])
def test_contracted_rollup_keeps_existing_vetoes(tmp_path,sales,bad):
    cfg,t=sales
    out=run(cfg,tmp_path,t,_local_scope(cfg),NEGATIVE,BuildPlans(t,[bad]))
    assert out.status!="candidate"


def test_incomplete_group_coverage_never_changes_optional_join_to_required(tmp_path,sales):
    cfg,t=sales
    with (tmp_path/"outlets.csv").open("a",encoding="utf8") as handle:
        handle.write("V,W\n")
    t=load_tables(cfg,tmp_path)
    out=run(cfg,tmp_path,t,_local_scope(cfg),NEGATIVE,BuildPlans(t,[NEGATIVE_CHAIN]))
    assert out.status!="candidate"
    assert out.planning["execution"]["measurement_conflicts"][0]["optional_groups_outside_scope"]


@pytest.mark.parametrize("accept",[True,False])
def test_negative_replanning_keeps_model_review_and_revalidates_members(tmp_path,sales,accept):
    cfg,t=sales
    bad=NEGATIVE_CHAIN.replace("d.stage='生效'","d.stage='撤销'")
    class ReviewPlan(BuildPlans):
        def __call__(self,messages):
            last=json.loads(messages[-1]["content"]) if messages[-1]["content"].startswith("{") else {}
            if "unexecuted_candidate" not in last:
                return super().__call__(messages)
            self.prompts.append(json.dumps(messages,ensure_ascii=False))
            self.receipts.append({})
            self.repair=last["unexecuted_candidate"]
            assert len(messages)==3 and messages[0]["role"]=="system" and messages[1]["role"]=="user"
            assert all(m["role"]!="assistant" for m in messages)
            assert "撤销" not in messages[-1]["content"]
            return json.dumps(dict(sql=self.repair) if accept else dict(abstain=True)),"stop",len(self.receipts)
    engine=ReviewPlan(t,[bad])
    out=run(cfg,tmp_path,t,_local_scope(cfg),NEGATIVE,engine)
    assert len(out.planning["execution"]["exclusion_replanning"])==1
    assert "750" not in engine.repair and "retained" not in engine.repair
    assert "SUM(CAST" in engine.repair and "LEFT JOIN" in engine.repair
    assert ("candidate"==out.status)==accept
    if accept:
        assert sorted(out.value["rows"])==[("W",40),("Z",42)]
        assert out.value["checks"]["negative_membership"]["verified"]
    else:
        assert not out.value


def test_negative_suggestion_never_serializes_balance_or_identifier_values(sales):
    from nexus.harness.negative_membership import bind
    cfg,t=sales
    negative=bind(NEGATIVE,cfg,t,{k:k for k in t})
    plan=negative.plan
    for q in [NEGATIVE+"按月汇总。",NEGATIVE+"最近五天。",NEGATIVE+"降序。"]:
        assert not plan.suggestion(["区域","金额"],q)
    assert not plan.suggestion(["x","a; SELECT 1"],NEGATIVE)
    assert not plan.suggestion(["x","y","z"],NEGATIVE)


def test_scoped_qualifiers_belong_to_different_sources(tmp_path):
    cfg,t=create(tmp_path,dict(
        notes=("复印单",["n"],{"n":("ref","单号"),"s":(None,"票据状态")},"1,已付\n2,签收\n"),
        tests=("设备检测",["eid"],{"eid":("event","事件号"),"ref":("ref","单号"),
                             "op":(None,"检测结果")},"A,1,成功\nB,2,故障\n")))
    q="按网点统计已付复印单在60秒内的成功检测次数，含起点，不含60秒。"
    active=population_filter.conditions(population_filter.locate(q,cfg,t))
    assert {(c["source"],c["value"]) for c in active}=={("notes","已付"),("tests","成功")}
    assert not population_filter.locate(q+"不含成功检测。",cfg,t)
