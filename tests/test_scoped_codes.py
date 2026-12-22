"""Versioned classifications must retain the code namespace at the chosen population."""
import json
from types import SimpleNamespace
import pytest

from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.ordinary import run
from nexus.harness.databases import load_tables
from nexus.harness.category_roles import binding


def input_data(directory):
    (directory/"records.csv").write_text(
        "event,shift,ref_system,ref_version,ref_code,ref_display,form_version\n"
        "e1,A,north,1,001,验收,F3\ne2,A,north,1,001,验收,F4\ne3,A,south,1,001,退货,F4\n"
        "e4,B,north,2,001,发运,F4\ne5,B,north,1,001,验收,F5\ne6,C,south,,001,退货,F3\n"
        "e7,D,north,1,001,验收,F4\ne8,D,north,1,017,发运,F5\n",encoding="utf8")
    cfg=LocalWorkspace(sources={"entry":dict(file="records.csv",primary=["event"],
        columns=dict.fromkeys("event shift ref_system ref_version ref_code ref_display form_version".split()),
        labels=dict(ref_display="工序显示名称",ref_code="工序登记编码",form_version="表单版本"))})
    return cfg,load_tables(cfg,directory)


class Ask:
    model=SimpleNamespace(model="test")
    def __init__(self,sql):
        self.steps=iter([{"action":"query","sources":["entry"]},{"sql":sql}])
        self.receipts=[]
        self.raw=[]
    def __call__(self,messages):
        self.receipts.append({})
        self.raw.append(str(messages))
        step=next(self.steps,{"keep":True} if len(self.receipts)==3 else {"abstain":True})
        return json.dumps(step),"stop",len(self.receipts)


SHORT="按工序登记编码汇总记录数。"
DETAIL="按工序编码体系、版本和登记编码分别统计记录数。"


def test_exact_stem_with_two_sources_of_names_but_no_unrelated_versions(tmp_path):
    cfg,data=input_data(tmp_path)
    choice=binding(cfg,data,DETAIL,["grant"])
    assert choice["scope"]==["ref_system","ref_version"] and choice["by_scope"]
    assert "by_scope" not in binding(cfg,data,SHORT,["grant"])
    cfg.sources["entry"].labels={}
    direct=binding(cfg,data,"Group by ref system, version and code",[])
    assert direct["by_scope"] and direct["requested"]=="code"
    assert binding(cfg,data,"Group by ref code",[])["scope"]==choice["scope"]
    cfg=SimpleNamespace(sources={"x":SimpleNamespace(primary=(),headers={
        "s":"catalog.system","v":"catalog.version","a":"catalog.code","b":"catalog.display"},
        labels={"a":"事由登记编码","b":"事由显示名称"})})
    fields={"x":SimpleNamespace(fields=["a","b","s","v","service_version"])}
    assert binding(cfg,fields,"按事由汇总",[])["scope"]==["s","v"]
    assert binding(cfg,{"x":SimpleNamespace(fields=["a","b"])}, "按事由汇总",[])["scope"]==[]


@pytest.mark.parametrize("shift",["A","B","C","D"])
def test_bare_code_cannot_collapse_versions_or_dictionaries(tmp_path,shift):
    cfg,tables=input_data(tmp_path)
    stmt=f"SELECT ref_code,COUNT(*) AS n FROM entry WHERE shift='{shift}' GROUP BY ref_code ORDER BY 1"
    result=run(cfg,tmp_path,tables,_local_scope(cfg),f"只统计班次 {shift}。"+SHORT,Ask(stmt))
    if shift=="D":
        assert result.value["rows"]==[("001",1),("017",1)]
    else:
        assert result.value is None and result.reason=="category_code_incomplete"


@pytest.mark.parametrize("key",["ref_system,ref_version,ref_code","1,2,3","s,v,c"])
def test_separately_requested_dictionaries_require_real_grouping_columns(tmp_path,key):
    cfg,tables=input_data(tmp_path)
    stmt=(f"WITH i AS (SELECT ref_system,ref_version,ref_code,ref_display FROM entry WHERE shift IN ('A','B')) "
          f"SELECT ref_system AS s,ref_version AS v,ref_code AS c,COUNT(*) AS n FROM i GROUP BY {key} ORDER BY 1,2,3")
    result=run(cfg,tmp_path,tables,_local_scope(cfg),"只统计班次 A 和 B。"+DETAIL,Ask(stmt))
    assert result.status=="candidate"
    assert result.value["rows"]==[("north","1","001",3),("north","2","001",1),("south","1","001",1)]
    assert result.value["checks"]["category"]["grouped_with_scope"]==["ref_system","ref_version"]
    assert result.value["lineage"]["grouping"]["by_scope"] is True


@pytest.mark.parametrize("projection,by,rows",[
    ("ref_code","ref_code","'A'"),
    ("ref_system,form_version,ref_code","1,2,3","'A'"),
    ("ref_system,ref_code","ref_system,ref_version,ref_code","'A'"),
    ("ref_system,ref_version,ref_code","1,2,3","'C'"),
    ("ref_system,COALESCE(ref_version,'1'),ref_code","1,2,3","'C'")])
def test_missing_scope_and_phantom_scope_cannot_be_published(tmp_path,projection,by,rows):
    cfg,tables=input_data(tmp_path)
    stmt=f"SELECT {projection}, COUNT(*) AS n FROM entry WHERE shift IN ({rows}) GROUP BY {by}"
    result=run(cfg,tmp_path,tables,_local_scope(cfg),DETAIL,Ask(stmt))
    assert result.value is None and result.status=="review"
    assert not result.planning["published"] and not result.planning["source_writes"]


@pytest.mark.parametrize("predicate",["ref_version IS NOT NULL","ref_system='north'","ref_version='2'"])
def test_cannot_silently_remove_a_dictionary_or_missing_version(tmp_path,predicate):
    cfg,tables=input_data(tmp_path)
    stmt=(f"SELECT ref_system,ref_version,ref_code,COUNT(*) AS n FROM entry WHERE {predicate} "
          "GROUP BY ref_system,ref_version,ref_code")
    result=run(cfg,tmp_path,tables,_local_scope(cfg),DETAIL,Ask(stmt))
    assert result.value is None and result.status=="review"


def test_explicit_exact_dictionary_and_version_can_be_restricted(tmp_path):
    cfg,tables=input_data(tmp_path)
    stmt=("SELECT ref_code,COUNT(*) AS n FROM entry WHERE ref_system='north' AND ref_version='1' "
          "GROUP BY ref_code ORDER BY 1")
    result=run(cfg,tmp_path,tables,_local_scope(cfg),"只看编码体系 north，版本为 1。"+SHORT,Ask(stmt))
    assert result.status=="candidate" and result.value["rows"]==[("001",4),("017",1)]
