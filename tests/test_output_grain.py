"""Contract tests from structurally different examples. No live service needed."""
from types import SimpleNamespace
import json

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace, _local_scope
from nexus.harness.ordinary import run
from nexus.harness.output_grain import inspect
from nexus.harness.repair_context import RepairContext, coverage


class Ask:
    model = SimpleNamespace(model="test")
    def __init__(self, *steps):
        self.receipts, self.prompts = [], []
        self.steps = iter(steps)
    def __call__(self, prompt):
        self.prompts.append(list(prompt))
        self.receipts.append({})
        return json.dumps(next(self.steps), ensure_ascii=False), "stop", len(self.receipts)


def sample(root):
    (root/"s.csv").write_text(
        "branch,district\nA,SENSITIVE_NORTH\nB,SENSITIVE_NORTH\nC,SENSITIVE_SOUTH\n",encoding="utf8")
    (root/"r.csv").write_text(
        "serial,owner,units\n1,A,17\n2,A,11\n3,B,43\n4,C,18\n5,C,12\n",encoding="utf8")
    cfg=LocalWorkspace.model_validate(dict(max_steps=6, sources={
        "sites":dict(file="s.csv",primary=["branch"],columns={"branch":"office","district":None},
                     labels={"district":"配送片区","branch":"网点代码"}),
        "jobs":dict(file="r.csv",primary=["serial"],columns={"serial":"delivery","owner":"office","units":None},
                    labels={"units":"包裹数","serial":"派单号","owner":"网点代码"})}))
    return cfg,load_tables(cfg,root)


ROUTE=dict(action="investigate",sources=["jobs","sites"])
Q="按配送片区统计包裹总数。只列配送片区、总数。"
BAD=('WITH g AS (SELECT owner,SUM(CAST(units AS BIGINT)) AS subtotal FROM jobs GROUP BY owner) '
     'SELECT s.district AS "配送片区",g.subtotal AS "总数" FROM sites s JOIN g ON s.branch=g.owner')
GOOD=('SELECT s.district AS "配送片区",SUM(CAST(j.units AS BIGINT)) AS "总数" FROM jobs j '
      'JOIN sites s ON s.branch=j.owner GROUP BY s.district')


def test_projecting_names_after_finer_grain_aggregation_is_not_a_group_by(tmp_path):
    cfg,tables=sample(tmp_path)
    ask=Ask(ROUTE,dict(sql=BAD),dict(sql=BAD),dict(sql=GOOD),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),Q,ask)
    assert result.status=="candidate" and dict(result.value["rows"])=={"SENSITIVE_NORTH":71,"SENSITIVE_SOUTH":30}
    assert len(ask.receipts)==5
    proof=result.planning["execution"]
    assert proof["measurement_conflicts"]==[dict(check="output_group",dimension="配送片区",rows=3,groups=2,repeated=1)]
    assert result.value["checks"]["output_group"]["repeated"]==0
    assert json.loads(ask.prompts[2][-1]["content"])["measurement"]["rows"]==3
    assert len(ask.prompts[3])==3 and "subtotal" not in str(ask.prompts[3])
    assert "SENSITIVE_" not in str(ask.prompts)


def test_unfixed_duplicate_group_has_no_candidate(tmp_path):
    cfg,tables=sample(tmp_path)
    ask=Ask(ROUTE,*([dict(sql=BAD)]*4))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),Q,ask)
    assert result.status!="candidate" and not result.value and len(ask.receipts)==5
    assert [q["shape"]["status"] for q in result.planning["execution"]["attempts"]]==[
        "measurement_conflict","duplicate_invalid","duplicate_invalid","duplicate_invalid"]


def test_incomplete_coverage_identifies_missing_allowed_input_and_resets_only_on_repeat(tmp_path):
    cfg,tables=sample(tmp_path)
    attempt=dict(sql="SELECT owner, SUM(CAST(units AS BIGINT)) AS amount FROM jobs GROUP BY owner")
    ask=Ask(ROUTE,attempt,attempt,dict(sql=GOOD),dict(keep=True))
    result=run(cfg,tmp_path,tables,_local_scope(cfg),Q,ask)
    assert result.status=="candidate" and dict(result.value["rows"])["SENSITIVE_NORTH"]==71
    witness=dict(missing=["sites"],outside=[],used=["jobs"],minimum=2)
    assert result.planning["execution"]["source_conflicts"]==[witness]
    assert len(ask.prompts[2])==4 and len(ask.prompts[3])==3
    assert ask.prompts[3][:2]==ask.prompts[1][:2]
    for i in (2,3):
        assert json.loads(ask.prompts[i][-1]["content"])["source_check"]==witness
    assert "SENSITIVE_" not in str(ask.prompts)
    assert coverage({"a":"allowed"},["a"],{"a","off_projection"},minimum=1,exclusive=True)["missing"]==[]


def test_repeat_facts_are_bound_to_the_same_action():
    calls=[]
    restart=RepairContext(calls.append)
    start=[dict(role="system",content="policy"),dict(role="user",content="catalog")]
    def step(name,**feedback):
        start.extend([dict(role="assistant",content=name),dict(role="user",content="problem")])
        restart(start,feedback)
    step("A",status="identity_scope",identity_check={"required_input_columns":[["t","key"]]},resolution="scope A")
    step("B",status="identity_scope",identity_check={"required_input_columns":[["t","other"]]},resolution="scope B")
    step("A",status="duplicate_invalid",repeated_problem="identity_scope",remaining_calls=1,resolution="scope B")
    fresh=calls[-1]
    assert fresh[:2]==start[:2] and len(fresh)==3
    assert "scope A" in str(fresh) and "scope B" not in str(fresh)
    assert json.loads(fresh[-1]["content"])["remaining_calls"]==1


SQL="SELECT territory AS label, COUNT(*) AS total FROM x GROUP BY territory,station"
LABELS={"x":{"columns":{"territory":"Region","station":"Unit"}}}
ROWS=[("west",1),("west",2)]


@pytest.mark.parametrize("question",[
    "Total by region and unit","Total by region, unit","List the top 5 unit counts by region",
    "Monthly count per region","List counts for the region names","Count by other",
])
def test_do_not_guess_multidimensional_or_detail_contracts(question):
    assert inspect(question,LABELS,SQL,["label","total"],ROWS) is None


def test_group_witness_uses_an_approved_dimension_and_handles_null():
    q="Total count for each region"
    result=inspect(q,LABELS,SQL,["label","total"],ROWS+[(None,3),(None,4)])
    assert result==dict(check="output_group",dimension="region",rows=4,groups=2,repeated=2)
    assert inspect(q,{},SQL,["Region","total"],ROWS) is None
    assert inspect("Total by region, return only two fields",LABELS,SQL,["label","total"],ROWS)["groups"]==1
    assert inspect("按部门、月份统计总数",{"x":{"columns":{"territory":"部门"}}},SQL,["部门","总数"],ROWS) is None
    assert inspect(q,LABELS,"select territory,station from x",["label","total"],ROWS) is None
    assert inspect(q,LABELS,"select territory, sum(x) over () from t",["label","total"],ROWS) is None
    assert inspect(q,LABELS,SQL,["label","unit","total"],ROWS) is None
