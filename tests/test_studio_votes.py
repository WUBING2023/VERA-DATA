"""The local host must validate row ownership, abstentions and conflicts."""
from copy import deepcopy
import json

import pytest
from nexus.algorithms.fusion import scoped_fusion
from nexus.harness.ordinary import Task
from nexus.studio.catalog import open_local,read_snapshot
from nexus.studio.session import Session
from nexus.studio.votes import evidence


def load(tmp_path):
    raw=dict(
        desk=[["A","07","P"],["B","07","P"],["C","07","T"],["A","08","Q"]],
        store=[["A","07","Q"],["B","07","S"],["C","07","T"],["C","07","S"]],
        depot=[["A","07","P"],["A","08","Q"]]
    )
    sources={}
    for t,entries in raw.items():
        (tmp_path/f"{t}.csv").write_text("area,num,result\n"+"".join(",".join(x)+"\n" for x in entries),"utf8")
        sources[t]=dict(file=t+".csv",columns=dict(area="branch",num="line",result=None))
    path=tmp_path/"w.json"
    path.write_text(json.dumps(dict(sources=sources)),"utf8")
    slot=open_local(path,preview=8)
    tables,_,snapshot=read_snapshot(slot)
    task=Task(action="fuse",sources=list(raw),bindings={k:["area","num"] for k in raw},
              measures=dict(status=["result"]*3))
    return slot,tables,snapshot,task


def test_voter_provenance(tmp_path):
    slot,_,snapshot,task=load(tmp_path)
    req="请按各部门提供的完整编号融合 desk、store、depot，status 取有值方的严格多数。"
    result=Session(slot,agent=True).ask(req,snapshot,task=task)
    assert result["status"]=="candidate"
    proof=result["vote_check"]
    assert proof["collision_groups"]==1 and proof["entities"]==6 and proof["source_rows"]==10
    assert proof["unresolved"]==1 and proof["conflicts"]==2
    records=result["lineage"]
    assert len(records)==len(result["rows"])==6
    assert sum(r["state"]=="collision" for r in records)==3
    for item,(_,v) in zip(records,result["rows"],strict=True):
        if item["key"]==dict(branch="A",line="07"):
            assert item["state"]=="combined" and v=="P"
            votes=item["measures"]["status"]
            assert votes["support"]==["depot","desk"] and votes["dissent"]==["store"]
        if item["key"]==dict(branch="B",line="07"):
            assert v=="—" and not item["measures"]["status"]["decided"]
        if item["key"]["branch"]=="C":
            assert item["state"]=="collision" and len(item["sources"])==1
    limited=Session(open_local(slot.file,preview=1),agent=True)
    other=limited.ask(req,limited.info()["snapshot"],task=task)
    assert other["truncated"] and len(other["rows"])==len(other["lineage"])==1
    assert other["vote_check"]==proof
    bad=task.model_copy(update=dict(bindings={t:["area","num","result"] for t in task.sources}))
    with pytest.raises(ValueError,match="separate_identity_from_values"):
        Session(slot,agent=True).ask(req,snapshot,task=bad)


def test_voter_wrong_result_and_lineage(tmp_path):
    _,tables,_,task=load(tmp_path)
    pairing={"status":[(s,"result") for s in task.sources]}
    value=scoped_fusion(tables,task.bindings,pairing)
    plan=dict(vote_identity=task.bindings,vote_measures=pairing)
    checked,redacted=evidence(tables,plan,value,0)
    assert checked["entities"]==6 and redacted==[]
    wrong=deepcopy(value)
    wrong["entities"][0]["fields"]["status"]["value"]="unverified"
    with pytest.raises(ValueError):
        evidence(tables,plan,wrong,3)
    wrong=deepcopy(value)
    wrong["entities"][0]["fields"]["status"]["evidence"][0]["sources"][0][1]=42
    with pytest.raises(ValueError,match="wrong_evidence"):
        evidence(tables,plan,wrong,3)
    missing=deepcopy(value)
    missing["entities"].pop()
    with pytest.raises(ValueError,match="uncovered_rows"):
        evidence(tables,plan,missing,5)
    other=deepcopy(value)
    other["entities"].append(other["entities"][0])
    with pytest.raises(ValueError,match="repeated_vote"):
        evidence(tables,plan,other,3)
