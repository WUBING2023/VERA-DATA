"""Two child collections with aliases and a multi-column scope."""
from copy import deepcopy
from pathlib import Path
import json
import pytest

from nexus.studio.catalog import open_local,read_snapshot
from nexus.studio.coverage import Coverage,BoundCoverage
from nexus.studio.cohorts import Cohort
from nexus.studio.metrics import Measure
from nexus.studio.session import Session


Q="按库区统计提货单。有称重记录、有派车记录、两者都有、两者都没有的各有多少？给出总单数和各自总条数。"


def depot(root:Path):
    records={
        "docs":("提货单",["place","seq"],["place","seq","zone"],
                ["branch","ticket",None],
                ["A,01,高架","B,01,高架","A,03,平库","A,04,高架","B,04,平库"]),
        "mass":("称重记录",["ticket"],["ticket","site","paper"],
                ["mass","branch","ticket"],["a,A,01","b,A,01","c,B,01","d,A,04"]),
        "cars":("派车记录",["tracking"],["tracking","ref","location"],
                ["car","ticket","branch"],["01,01,A","02,01,A","03,04,B","04,01,A","05,04,B"])
    }
    specs={}
    for name,(title,primary,fields,roles,lines) in records.items():
        (root/(name+".csv")).write_text("\n".join([",".join(fields),*lines]),"utf8")
        specs[name]=dict(label=title,file=name+".csv",columns=dict(zip(fields,roles)),primary=primary)
    specs["docs"]["labels"]={"zone":"库区"}
    fn=root/"w.json"
    fn.write_text(json.dumps(dict(sources=specs)),"utf8")
    return open_local(fn,preview=6)


def test_preaggregate_both_streams(tmp_path):
    slot=depot(tmp_path)
    s=Session(slot,agent=True)
    tables,_,rev=read_snapshot(slot)
    expected=Coverage(parent="docs",first="mass",second="cars",by="docs.zone")
    actual=s.ask(Q,rev,measurement=expected)
    assert actual["status"]=="candidate" and actual["model_calls"]==0
    assert actual["rows"]==[["平库","2","0","1","0","1","0","2"],["高架","3","3","1","1","0","4","3"]]
    assert actual["verification"]["detail_rows"]==[4,5]
    assert actual["rows"]==s.ask(Q,rev)["rows"]
    assert actual["rows"]==s.ask("想看各库区的提货单。"+Q.replace("各自总","各自的总")+"请按这个顺序返回。",rev)["rows"]
    other=s.ask("提货单里，派车记录和称重记录两者都有、两者都没有分别多少？",rev)
    assert other["rows"]==[["5","2","3","1","1","5","4"]]
    broken=deepcopy(actual);broken["rows"][1][4]="4"
    with pytest.raises(ValueError,match="mismatched_metric"):
        BoundCoverage(slot.workspace,tables,Q,expected).verify(broken)
    for partial in [Measure(base="docs"),Cohort(parent="docs",detail="mass")]:
        with pytest.raises(ValueError,match="coverage_pair_needed"):
            s.ask(Q,rev,measurement=partial)
    for plan in (expected.model_copy(update={"by":None}),Coverage(parent="docs",first="cars",second="mass",by="docs.zone")):
        with pytest.raises(ValueError,match="coverage_roles"):
            s.ask(Q,rev,measurement=plan)
    for prefix in ["只看已完成的提货单，","仅限临时调拨，","仅统计有效单据，","上个月","按其他部门"]:
        with pytest.raises(ValueError):
            s.ask(prefix+Q,rev)
    with pytest.raises(ValueError,match="unverified_dimension"):
        s.ask(Q.replace("按库区","按库区和月份"),rev)


def test_new_orphan_is_not_a_missing_event(tmp_path):
    slot=depot(tmp_path)
    s=Session(slot)
    rev=s.info()["snapshot"]
    with (tmp_path/"cars.csv").open("a",encoding="utf8") as stream:
        stream.write("\n06,99,Q\n")
    with pytest.raises(ValueError,match="snapshot_changed"):
        s.ask(Q,rev)
    with pytest.raises(ValueError):
        s.ask(Q,s.info()["snapshot"])


def test_scope_stays_with_both_details_and_a_typed_plan(tmp_path):
    slot=depot(tmp_path)
    s=Session(slot,agent=True)
    tables,_,rev=read_snapshot(slot)
    q=Q.replace("按库区统计","")
    plan=Coverage(parent="docs",first="mass",second="cars")
    assert s.ask(q,rev)["rows"][0][0]=="5"
    for prefix in ["高架库区的","只计高架库区。","库区为高架的","仅高架库区。","只统计高架库区的"]:
        reply=s.ask(prefix+q,rev,measurement=plan)
        assert reply["rows"]==[["3","3","1","1","0","4","3"]]
        assert reply["verification"]["population_filter"]==dict(
            source="docs",field="zone",label="库区",operator="eq",value="高架")
        assert reply["verification"]["accepted"]==3
        assert reply["verification"]["input_rows"]==5
        assert reply["verification"]["detail_rows"]==[4,3]
    assert s.ask("平库的"+q,rev)["rows"]==[["2","0","1","0","1","0","2"]]
    with pytest.raises(ValueError,match="mismatched_metric"):
        BoundCoverage(slot.workspace,tables,"高架库区的"+q,plan).verify(s.ask(q,rev))
    for bad in ["不含平库的"+q,"库区不是平库的"+q,"低架库区的"+q,"高架库区和平库的"+q,
                "库区为高架并且只含晚班的"+q,q+" 只计高架库区。",q+" 库区为平库。",
                "高架库区的"+q+" 仅当库区为平库。"]:
        with pytest.raises(ValueError,match="unbound_population"):
            s.ask(bad,rev,measurement=plan)
    assert s.ask(q,rev)["rows"][0][0]=="5"
    counted=s.ask("请统计高架库区的提货单条数。",rev,measurement=Measure(base="docs"))
    assert counted["rows"]==[["3"]] and counted["verification"]["filter_fields"]==["docs.zone"]
    with pytest.raises(ValueError,match="unbound_population"):
        s.ask("我想知道高架库区的提货单到底有几张。",rev,measurement=Measure(base="docs"))
    assert s.ask("高架库区的提货单中有多少条没有派车记录？",rev)["rows"]==[["3","2","3"]]


def test_scope_can_follow_an_independent_dictionary(tmp_path):
    from nexus.studio.example import create
    slot=open_local(create(tmp_path/"sample"),preview=10)
    s=Session(slot)
    rev=s.info()["snapshot"]
    q="门诊登记中，检验记录和随访登记两者都有、两者都没有的各有多少？"
    result=s.ask("按科室统计东院区的"+q,rev)
    assert set(result["inputs"])=={"labs","followups","visits","departments","campuses"}
    assert result["verification"]["accepted"]==282
    assert len(result["rows"])==6
    assert [sum(int(v) for v in col) for col in list(zip(*result["rows"]))[1:]]==[282,176,147,91,50,258,176]
    assert s.ask("院区为东院区的"+q,rev)["rows"]==[["282","176","147","91","50","258","176"]]
    assert s.ask("北院区的门诊登记中有多少条没有检验记录？",rev)["rows"]==[["193","73","180"]]
    for txt in [q.replace("检验记录","复检的检验记录"),q.replace("随访登记","电话随访登记"),
                q+"只计算南院区。","西院区的"+q,"院区为东院区或南院区的"+q,q+" 院区为东院区。"]:
        with pytest.raises(ValueError,match="unbound_population"):
            s.ask(txt,rev)


def test_scope_does_not_pick_between_two_identical_labels(tmp_path):
    slot=depot(tmp_path)
    config=json.loads(slot.file.read_text("utf8"))
    src=config["sources"]["docs"]
    src["columns"]["box"]=None
    src["labels"]["box"]="库区"
    path=tmp_path/"docs.csv"
    path.write_text("\n".join(l+(","+"box" if i==0 else ",高架") for i,l in enumerate(
                    path.read_text("utf8").splitlines())),"utf8")
    slot.file.write_text(json.dumps(config),"utf8")
    s=Session(open_local(slot.file,preview=5))
    with pytest.raises(ValueError,match="unbound_population"):
        s.ask(Q.replace("按库区统计","高架库区的"),s.info()["snapshot"])


def test_one_stream_with_three_measures_keeps_exact_scope(tmp_path):
    slot=depot(tmp_path)
    rev=Session(slot).info()["snapshot"]
    query="高架库区的提货单中有多少张没有派车记录？同时给出总提货单数和派车记录总条数。"
    result=Session(slot).ask(query,rev)
    assert result["rows"]==[["3","2","3"]]
    assert result["verification"]["population_filter"]["value"]=="高架"
    called=[]
    def planner(_):
        called.append(True)
        raise AssertionError("an exact local aggregate does not need a model")
    assert Session(slot,planner=planner).ask(query,rev)["rows"]==result["rows"]
    assert not called
    agent=Session(slot,agent=True)
    wrong=Coverage(parent="docs",first="cars",second="mass")
    fixed=agent.ask(query,rev,measurement=wrong)
    assert fixed["rows"]==result["rows"] and set(fixed["inputs"])=={"docs","cars"}
    assert fixed["adjustments"]==[dict(operation="single_detail_only",parent="docs",detail="cars",excluded="mass")]
    for contrary in [wrong.model_copy(update={"by":"docs.zone"}),Measure(base="docs"),
                     Cohort(parent="docs",detail="mass")]:
        with pytest.raises(ValueError):
            agent.ask(query,rev,measurement=contrary)
    for prefix in ["其他库区的","不含高架库区的","高架库区或者平库的"]:
        with pytest.raises(ValueError):
            agent.ask(query.replace("高架库区的",prefix),rev,measurement=wrong)
    for suffix in ["还要按部门统计。","再算一遍上周的称重记录。","仅限通过。"]:
        with pytest.raises(ValueError):
            Session(slot).ask(query+suffix,rev)


def test_missing_details_and_entity_totals_uses_transferred_names(tmp_path):
    from nexus.studio.example import create
    slot=open_local(create(tmp_path/"demo"),preview=5)
    s=Session(slot,agent=True)
    q="东院区的门诊登记里一共有多少次没有检验记录？再列出门诊登记总数与检验记录条数。"
    reply=s.ask(q,s.info()["snapshot"])
    assert reply["rows"]==[["282","106","258"]]
    assert reply["verification"]["accepted"]==282
    assert reply["model_calls"]==0 and set(reply["inputs"])=={"labs","campuses","visits"}
