"""Independent SQL reference for the synthetic queue scenario. Run after all tool responses."""
from pathlib import Path
from collections import Counter
import argparse
import csv
from decimal import Decimal
from hashlib import sha256
import json
import math
from contextlib import closing
import sqlite3

SQL=(
    "SELECT name,count(*) FROM visits JOIN p ON org=uid GROUP BY name",
    "SELECT name,count(distinct receiver) FROM visits JOIN p ON org=uid WHERE status='已到' GROUP BY name",
    "SELECT count(*),sum(not exists(select 1 from e where src=ref)),(select count(*) from e) FROM visits",
    "SELECT name,avg(wait) FROM visits JOIN p ON org=uid WHERE status='已到' AND wait>=15 GROUP BY name",
    "SELECT name,sum(length_s) FROM visits JOIN p ON org=uid JOIN e ON ref=src WHERE state='已核销' GROUP BY name",
    "SELECT name,daypart,count(*) FROM visits JOIN p ON org=uid JOIN s ON org=loc AND period=tno WHERE status='已到' GROUP BY name,daypart",
    "SELECT name,max(wait) FROM visits JOIN p ON org=uid WHERE status='已到' GROUP BY name",
    "SELECT daypart,count(*) FROM visits JOIN s ON org=loc AND period=tno JOIN e ON ref=src WHERE state='已核销' GROUP BY daypart"
)


def reference(path):
    with closing(sqlite3.connect((path/"排队.sqlite").resolve().as_uri()+"?mode=ro",uri=True)) as c:
        c.execute("PRAGMA trusted_schema=off")
        c.execute("CREATE TEMP TABLE p(uid,name)")
        c.execute("CREATE TEMP TABLE s(loc,tno,daypart)")
        c.execute("CREATE TEMP TABLE e(rid,src,length_s INTEGER,est_s INTEGER,state)")
        with (path/"网点.ndjson").open(encoding="utf8") as fp:
            c.executemany("INSERT INTO p VALUES (:uid,:name)",map(json.loads,fp))
        with (path/"排班.tsv").open(encoding="utf8") as fp:
            rows=csv.reader(fp,delimiter="\t")
            next(rows)
            c.executemany("INSERT INTO s VALUES (?,?,?)",rows)
        with (path/"签到.csv").open(encoding="utf8") as fp:
            rows=csv.reader(fp)
            next(rows)
            c.executemany("INSERT INTO e VALUES (?,?,?,?,?)",rows)
        shape=dict(zip(["bookings","distinct_visitors","referred_to_other_centre","using_referrer",
                        "using_slot_only","using_complete_key","events"],c.execute(
            """SELECT count(*),count(distinct receiver),sum(org<>origin),
               (SELECT count(*) FROM visits JOIN p ON origin=uid),
               (SELECT count(*) FROM visits JOIN s ON period=tno),
               (SELECT count(*) FROM visits JOIN s ON period=tno AND org=loc),
               (SELECT count(*) FROM e) FROM visits""").fetchone()))
        return [c.execute(q).fetchall() for q in SQL],shape


def matches(index,got,gold):
    actual=got.get("rows",[])
    if got.get("status")!="candidate" or got.get("truncated") or len(actual)!=len(gold):return False
    if index==3:
        return (got.get('columns')==['parents','parents_without_events','events'] and
                actual==[[str(v) for v in gold[0]]])
    try:
        return all(list(x[:-1])==list(y[:-1]) and (math.isclose(float(x[-1]),y[-1],abs_tol=1e-12,rel_tol=1e-12)
                    if index==4 else Decimal(x[-1])==Decimal(y[-1])) for x,y in zip(sorted(actual),sorted(gold),strict=True))
    except (ValueError,ArithmeticError,KeyError,IndexError,TypeError):
        return False


def check(out):
    inputs=out/"synthetic"
    read=lambda p:json.loads(p.read_bytes())
    public=read(out/"manifest.json")
    items=[read(out/f"q{i}.json") for i in range(1,len(SQL)+1)]
    assert public["inputs"]=={p.name:sha256(p.read_bytes()).hexdigest() for p in inputs.iterdir()}
    assert public["scenario"]=="queue" and len(items)==8
    refs,shape=reference(inputs)
    report=[]
    metrics=Counter()
    for i,(record,gold) in enumerate(zip(items,refs,strict=True),1):
        for step in record['steps']:
            r=step.get('receipt',{})
            metrics.update(calls=int(bool(r)),micro_cny=r.get("metering",{}).get("accounted_micro_cny") or 0,
                           tokens=(r.get('usage') or {}).get('total_tokens',0))
        last=record["steps"][-1]
        resp=last.get("reply",{})
        if resp.get("status")=="candidate":
            assert resp["snapshot"]==public["catalog"]["snapshot"] and not resp["published"] and resp["source_writes"]==0
            assert "excluded-column" not in str(resp)
            metrics["candidates"]+=1
        correct=matches(i,resp,gold)
        if correct:
            metrics["correct"]+=1
            metrics["correct_cells"]+=sum(map(len,gold))
        metrics["cells"]+=sum(map(len,gold))
        report.append(dict(index=i,question=record["question"],status=last["status"],method=last.get("name"),
                       correct=correct,reference=gold,reason=resp.get("reason"),attempts=len(record["steps"])))
    with (out/"checked.json").open("x",encoding="utf8") as fp:
        json.dump(dict(all=len(items),metrics=dict(metrics),shape=shape,items=report,
                       oracle=sha256(Path(__file__).read_bytes()).hexdigest()),fp,ensure_ascii=False,indent=2)
    print(dict(metrics),shape)
    for item in report:print(item["index"],item["status"],item["method"],item["reason"],item["correct"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    check(parser.parse_args().out)
