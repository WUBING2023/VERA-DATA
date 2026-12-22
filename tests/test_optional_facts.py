"""Optional details, repeated numbers, and weight of observations. No paid calls."""
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace
from nexus.harness.local_sql import execute


def workshop(path, *, unknown=False, orphan=False):
    with closing(sqlite3.connect(path/"plant.db")) as db:
        db.executescript("""
        CREATE TABLE batches(unit TEXT, tag TEXT, PRIMARY KEY(unit,tag));
        INSERT INTO batches VALUES ('hidden-A','1'),('hidden-B','1'),('hidden-B','2'),('hidden-A','3');
        CREATE TABLE readings(station TEXT, batch TEXT, seq INTEGER, weight INTEGER, ok INTEGER,
                              comment TEXT, PRIMARY KEY(station,batch,seq));
        INSERT INTO readings VALUES
          ('hidden-A','1',1,10,1,'internal-a'),('hidden-A','1',2,20,1,'internal-b'),
          ('hidden-B','1',1,60,1,'internal-c'),('hidden-B','2',1,40,0,'internal-d');
        """)
        if orphan:
            db.execute("INSERT INTO readings VALUES ('hidden-A','2',2,200,1,'private')")
            db.commit()
    p=dict(file="plant.db",table="batches",columns={"unit":None,"tag":None},
           primary=["unit","tag"],labels={"unit":"站号","tag":"批号"})
    d=dict(file="plant.db",table="readings",columns=dict.fromkeys("station batch seq weight ok".split()),
           primary=["station","batch","seq"],labels={"station":"站号","batch":"批号" if not unknown else "任务"})
    ws=LocalWorkspace.model_validate(dict(sources=dict(batches=p,readings=d)))
    return ws,load_tables(ws,path)


REQUEST="按站点算批次数和合格称量记录的平均重量，没有合格称量的批次也算。"
SQL="""SELECT p.unit, COUNT(DISTINCT (p.unit,p.tag)) AS lots, COUNT(d.station) AS n, AVG(d.weight) AS weight
       FROM batches AS p LEFT JOIN readings AS d ON p.unit=d.station AND p.tag=d.batch AND d.ok=1
       GROUP BY p.unit ORDER BY p.unit"""


def check(tmp_path, sql=SQL, question=REQUEST, **kwargs):
    w,t=workshop(tmp_path,**kwargs)
    task=SimpleNamespace(action="investigate",sources=list(w.sources))
    calls=[]
    def reply(messages):
        calls.append(json.loads(messages[1]["content"]))
        return json.dumps({"sql":sql}),"stop",len(calls)
    result,proof=execute(w,t,[],question,task,reply,attempts=1)
    assert len(calls)==1
    text=json.dumps(calls,ensure_ascii=False)
    assert "hidden-A" not in text and "internal-" not in text and "comment" not in text
    return result,proof,calls[0]["documentation"]


def test_grain_is_measured_before_a_mixed_count_and_mean(tmp_path):
    out,proof,doc=check(tmp_path)
    assert 'locally tested' in doc
    assert 'count_parents' in doc and 'count_details' in doc
    facts=proof["optional_grain_check"]
    assert (facts["parents"],facts["details"],facts["joined"],facts["unmatched_parents"])==(4,4,5,1)
    assert [list(r) for r in out["rows"]]==[["hidden-A",2,2,15],["hidden-B",2,1,60]]
    assert sorted(out["lineage"]["source_tables"])==["batches","readings"]


@pytest.mark.parametrize("opts",[{"unknown":True},{"orphan":True},{"question":"按站点计算合格记录的平均重量"}])
def test_no_planning_shortcut_if_uncertain_or_not_asked(tmp_path,opts):
    _,proof,doc=check(tmp_path,**opts)
    assert "optional_grain_check" not in proof and "locally tested" not in doc


@pytest.mark.parametrize("stmt",[
    SQL.replace("LEFT JOIN","INNER JOIN"),
    SQL.replace(" AND d.ok=1", " WHERE d.ok=1"),
    SQL.replace("p.unit=d.station AND ",""),
    SQL.replace("d.weight","d.comment"),
])
def test_scaffold_does_not_discharge_final_checks(tmp_path,stmt):
    result,proof,_=check(tmp_path,stmt)
    assert proof["optional_grain_check"]["parents"]==4
    assert result is None and proof["attempts"][0]["shape"]["status"]!="ok"


@pytest.mark.parametrize("wrapped",[False,True])
def test_full_detail_tuple_does_not_count_left_join_placeholders(tmp_path,wrapped):
    cols="d.station,d.batch,d.seq"
    if wrapped:
        stmt="""WITH j AS (
            SELECT p.unit AS location, p.tag, d.station AS base, d.batch AS label, d.seq AS marker
            FROM batches p LEFT JOIN readings d ON p.unit=d.station AND p.tag=d.batch AND d.ok=1)
            SELECT location,COUNT(DISTINCT (location,tag)) AS lots,
                   COUNT(DISTINCT (base,label,marker)) AS details
            FROM j GROUP BY location ORDER BY location"""
    else:
        stmt=SQL.replace("COUNT(d.station)",f"COUNT(DISTINCT ({cols}))")
    result,proof,_=check(tmp_path,stmt)
    # A's third batch has no reading. B has one reading, but it is not eligible.
    assert [list(r[:3]) for r in result["rows"]]==[["hidden-A",2,2],["hidden-B",2,1]]
    record=result["checks"]["optional_identity"]
    assert record["changed_groups"]==2 and record["column"]==result["columns"][2]
    assert record["prior_sql_sha256"]!=result["lineage"]["sql_sha256"]
    assert result["sql"].count("FILTER(")==1


@pytest.mark.parametrize("expr",[
    "COUNT(DISTINCT (p.unit,p.tag))",
    "COUNT(DISTINCT (d.station,d.batch))",
    "COUNT(DISTINCT (d.station,p.tag,d.seq))",
    "COUNT(DISTINCT (d.station,d.batch,coalesce(d.seq,0)))",
    "COUNT(DISTINCT (d.station,d.batch,d.seq)) FILTER (WHERE d.ok=1)",
    "COUNT(DISTINCT d.station)",
])
def test_only_a_bare_count_of_the_entire_optional_primary_key_is_eligible(expr):
    from nexus.harness.optional_facts import counted_detail
    assert counted_detail(SQL.replace("COUNT(d.station)",expr),"readings",["batch","station","seq"]) is None


def test_allow_only_one_phantom_group_and_do_not_change_other_measures():
    from nexus.harness.optional_facts import verify_delta
    before=[("x",4,12),("y",2,45)]
    assert verify_delta(before,[("y",2,45),("x",3,12)],1)==1
    for changed in [(2,12),(5,12),(3,10)]:
        with pytest.raises(ValueError,match="identity_scope"):
            verify_delta(before,[("x",*changed),before[1]],1)
