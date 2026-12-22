"""Separate checker for a completed, synthetic maintenance-workspace exercise."""
import argparse
from contextlib import closing
from collections import Counter
import csv
from decimal import Decimal
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3

STMT=[
    """select label,count(*) from ops o join sw s on s.service=o.site
         join geo g on s.section=g.k group by label""",
    """select label,sum(m.actual) from mov m join sw s on m.unit=s.service
         join geo g on s.section=g.k where m.decision='已复核' group by label""",
    """select count(*),sum(not exists(select 1 from mov m where o.site=m.unit and o.seq=m.slip)),
       (select count(*) from mov) from ops o""",
    """select label,avg(downtime) from ops o join sw s on s.service=o.site
         join geo g on g.k=s.section where downtime>=45 group by label""",
    """select desk,count(*) from mov m join sw s on m.unit=s.service group by desk""",
]
def load(p):
    return json.loads(p.read_text("utf-8-sig"))

def expected(config):
    root=config.parent
    with closing(sqlite3.connect((root/"服务.sqlite").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("PRAGMA trusted_schema=off")
        db.execute("CREATE TEMP TABLE geo(k,label)")
        db.execute("CREATE TEMP TABLE mov(id,unit,slip,actual INTEGER,request INTEGER,decision)")
        db.execute("CREATE TEMP TABLE sw(service,desk,section)")
        with (root/"片区.csv").open(encoding="utf8") as fp:
            data=csv.reader(fp);next(data)
            db.executemany("INSERT INTO geo VALUES (?,?)",data)
        with (root/"发料.csv").open(encoding="utf8") as fp:
            data=csv.reader(fp);next(data)
            db.executemany("INSERT INTO mov VALUES (?,?,?,?,?,?)",(row[:6] for row in data))
        with (root/"维修登记.ndjson").open(encoding="utf8") as fp:
            db.executemany("INSERT INTO sw VALUES (:service,:desk,:section)",map(json.loads,fp))
        shape=dict(orders=db.execute("select count(*) from ops").fetchone()[0],
                   partial_key_collisions=db.execute("select count(*) from (select seq from ops group by seq having count(*)>1)").fetchone()[0],
                   different_district=db.execute("select count(*) from ops join sw on site=service where billed<>section").fetchone()[0],
                   by_seq_matches=db.execute("select count(*) from ops o join mov m on o.seq=m.slip").fetchone()[0],
                   by_complete_key_matches=db.execute("select count(*) from ops o join mov m on o.seq=m.slip and o.site=m.unit").fetchone()[0])
        return [db.execute(q).fetchall() for q in STMT],shape

def check(out):
    cfg=out/"synthetic"/"workspace.json"
    issued=load(out/"manifest.json")
    assert issued["inputs"]=={p.name:sha256(p.read_bytes()).hexdigest() for p in cfg.parent.iterdir()}
    assert [t for t in issued["tools"] if t=="nexus_catalog"]
    records=[load(out/f"q{j}.json") for j in range(1,6)]
    refs,shape=expected(cfg)
    metrics=Counter()
    rows=[]
    for i,(gold,rec) in enumerate(zip(refs,records,strict=True),1):
        for step in rec['steps']:
            r=step.get('receipt',{})
            metrics.update(calls=int(bool(r)),micro_cny=r.get('metering',{}).get('accounted_micro_cny') or 0,
                           tokens=(r.get('usage') or {}).get('total_tokens',0))
        s=rec['steps'][-1]
        got=s.get("reply",{})
        actual=got.get("rows",[])
        matched=False
        if got.get("status")=="candidate":
            metrics["candidates"]+=1
            assert not got["published"] and got["source_writes"]==0 and not got["truncated"]
            assert got["snapshot"]==issued["catalog"]["snapshot"]
            assert "excluded-column" not in str(got)
            if i==3:
                keys=["parents","parents_without_events","events"]
                matched=(len(actual)==1 and len(actual[0])==3 and
                         dict(zip(got["columns"],map(Decimal,actual[0])))==dict(zip(keys,gold[0])))
            elif all(len(row)==2 for row in actual) and len(actual)==len(gold):
                matched=all(str(x[0])==str(y[0]) and
                       (math.isclose(float(x[1]),float(y[1]),rel_tol=1e-12) if i==4 else Decimal(x[1])==y[1])
                       for x,y in zip(sorted(actual),sorted(gold),strict=True))
        if matched:
            metrics["correct"]+=1
            metrics["correct_cells"]+=sum(map(len,gold))
        rows.append(dict(index=i,question=rec['question'],correct=matched,returned=len(actual),
                         expected=len(gold),status=s["status"],method=s.get("name"),reason=got.get("reason"),
                         reference=gold,attempts=len(rec["steps"])))
    report=dict(all=5,metrics=dict(metrics),shape=shape,items=rows,oracle=sha256(Path(__file__).read_bytes()).hexdigest())
    with (out/"checked.json").open("x",encoding="utf8") as fp:json.dump(report,fp,ensure_ascii=False,indent=2)
    print(report["metrics"],shape)
    for i in rows:print(i['index'],i['method'],i['status'],i['reason'],i['correct'])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    check(parser.parse_args().out)
