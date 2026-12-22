"""Pre-join event counts must fail closed without disclosing hidden columns."""
import gzip
import json
from types import SimpleNamespace

import pytest

from nexus.contracts import SourceLimits
from nexus.harness.databases import load_tables
from nexus.harness.event_counts import project_csv
from nexus.harness.local import LocalSource, LocalWorkspace, _local_scope
from nexus.harness.ordinary import run


def spec(**changes):
    source = dict(file="logs.csv.gz", primary=["stay"], columns={"stay":"unit","events":None},
                  headers={"stay":"local stay"}, event_count={"event_id":"private identifier","output":"events"})
    return {**source, **changes}


HEADER = "local stay,private identifier,remarks\n"
DATA = '001,hidden1,"a,\nphrase"\n001,hidden2,unshared\n1,hidden3,confidential\n'


def zipped(path, text):
    path.write_bytes(gzip.compress(text.encode(),mtime=0))


def test_counts_link_without_exposing_events_or_namespaces_to_other_sources(tmp_path):
    path = tmp_path / "logs.csv.gz"
    zipped(path, HEADER + DATA)
    zipped(tmp_path / "directory.tsv.gz","ward\tstay\textra\nB\t1\tXYZ\nA\t001\tZXY\nA\t009\tZYX\n")
    cfg = LocalWorkspace(sources={"stays":dict(file="directory.tsv.gz",primary=["stay"],
                              columns={"ward":None,"stay":"unit"}), "facts":spec()}, max_steps=4)
    tables = load_tables(cfg,tmp_path)
    facts = tables["facts"]
    assert list(facts.fields) == ["stay","events"]
    assert [r["data"]["events"] for r in facts.records] == [2,1]
    assert [r["data"]["stay"] for r in facts.records] == ["001","1"]
    assert facts.fields["events"].type=="integer" and facts.fields["stay"].type=="text"
    class Ask:
        model=SimpleNamespace(model="offline")
        def __init__(self):
            self.receipts, self.calls = [], []
        def __call__(self,messages):
            self.calls.append(json.dumps(messages))
            self.receipts.append({})
            plan = dict(action="investigate",sources=["stays","facts"])
            query = ("SELECT s.ward,COUNT(*) AS n,COALESCE(SUM(f.events),0) AS total "
                     "FROM stays s LEFT JOIN facts f ON s.stay=f.stay GROUP BY s.ward ORDER BY s.ward")
            return json.dumps([plan,dict(sql=query),dict(keep=True)][len(self.calls)-1]),"stop",len(self.calls)
    ask=Ask()
    result=run(cfg,tmp_path,tables,_local_scope(cfg),"各病区共几次停留和几条事件记录？包括没有事件的停留。",ask)
    assert result.status=="candidate" and result.value["rows"]==[("A",2,2),("B",1,1)]
    proof=result.planning["event_counts"]["facts"]
    assert (proof["events"],proof["groups"],proof["fingerprint"]) == (3,2,facts.resource)
    for v in ["private identifier","hidden1","remarks","confidential","unshared","XYZ","logs.csv"]:
        assert v not in str(ask.calls) + str(result.planning) + str(result.value) + str(tables)
    zipped(path, HEADER + DATA.replace("hidden3","hidden0"))
    new=load_tables(cfg,tmp_path)["facts"]
    assert new.records == facts.records and new.resource != facts.resource
    assert cfg.model_dump(mode="json")["sources"]["facts"]["event_count"]["output"]=="events"
    assert "event_count" not in cfg.model_dump(mode="json")["sources"]["stays"]


@pytest.mark.parametrize("data,problem", [
    (HEADER+DATA+"002,hidden1,a\n","unique"),
    (HEADER+"001,,x\n","id"),
    (HEADER+",AB,x\n","id"),
    (HEADER+"001,AB ,x\n","id"),
    (HEADER+"001,AB\n","Ragged"),
    (HEADER.replace("remarks","PRIVATE IDENTIFIER")+DATA,"ambiguous"),
    (HEADER.replace("remarks","events")+DATA,"shadow"),
    (HEADER.replace("local stay","alternative")+DATA,"Missing"),
    (HEADER,"Empty"),
    (HEADER+'001,"unterminated','syntax'),
])
def test_reject_source_contradictions(tmp_path,data,problem):
    zipped(tmp_path/"logs.csv.gz",data)
    with pytest.raises(ValueError,match=problem):
        load_tables(LocalWorkspace(sources={"log":spec()}),tmp_path)


def test_projection_caps_and_plain_csv(tmp_path,monkeypatch):
    cfg=LocalSource(**spec(file="logs.csv"))
    path=tmp_path/cfg.file
    path.write_text(HEADER+DATA,encoding="utf8")
    assert len(project_csv(path,"log",cfg).records)==2
    with pytest.raises(ValueError,match="group limit"):
        project_csv(path,"log",cfg,limits=SourceLimits(max_records=1))
    monkeypatch.setattr("nexus.harness.event_counts.MAX_EVENTS",2)
    with pytest.raises(ValueError,match="Event limit"):
        project_csv(path,"log",cfg)
    compressed=tmp_path/"nodes.csv.gz"
    zipped(compressed,"k\n"+"A"*300+"\n")
    src=LocalSource(file=compressed.name,columns={"k":None})
    with pytest.raises(ValueError,match="byte"):
        project_csv(compressed,"log",src,limits=SourceLimits(max_file_bytes=100))
    compressed.write_bytes(compressed.read_bytes()[:-2])
    with pytest.raises(ValueError,match="compression"):
        project_csv(compressed,"log",src)
    zipped(compressed,"k\na\nb\n")
    with pytest.raises(ValueError,match="row limit"):
        project_csv(compressed,"log",src,limits=SourceLimits(max_records=1))


def test_grants_do_not_silently_enable_projection_detail_or_writes(tmp_path):
    for changes in [dict(file="x.sqlite",table="x"),dict(primary=[]),
                    dict(columns={"stay":None,"events":None,"id":None}),dict(primary=["events"]),
                    dict(columns={"stay":None,"events":"not_a_key"}),dict(headers={"events":"source"})]:
        with pytest.raises(ValueError):
            LocalSource(**spec(**changes))
    with pytest.raises(ValueError,match="read-only"):
        LocalWorkspace(sources={"log":spec()},writable={"log":["events"]})
    zipped(tmp_path/"logs.csv.gz",HEADER+DATA)
    limited = tmp_path / "permitted"
    limited.mkdir()
    with pytest.raises(ValueError,match="Outside workspace"):
        load_tables(LocalWorkspace(sources={"log":spec(file="../logs.csv.gz")}),limited)
