"""Generate an unfamiliar, synthetic service network from scratch.

The cases and solver use business labels/grants, never answers. The checking
SQL is isolated in a separate script and not imported by this module.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from random import Random
import sqlite3

QUESTIONS=(
    "每个运行片区的工单各有多少条？请按运行片区名称分组，统计工单行数。",
    "请把已复核的物料领用按运行片区名称汇总，列出各片区实发件数的合计。复核结果为“已复核”才算。",
    "帮我查一下所有工单里，有多少工单从来没有过物料领用记录？还想知道这批工单总数，以及领用明细行数。",
    "仅针对停机分钟数不少于 45 的工单，按运行片区名称算平均停机分钟数。",
    "如果把领用放在每个维修站下看，每个维修站的实际领用明细行数有多少？请用站点名称分组。",
)


def build(root:Path,seed:int):
    root.mkdir(exist_ok=False,parents=True)
    rnd=Random(seed)
    registered={}
    def spec(label,file,primary,cols,**kwargs):
        return dict(label=label,file=file,columns={k:scope for k,(_,scope) in cols.items()},
                    labels={k:hint for k,(hint,_) in cols.items()},primary=primary,**kwargs)
    def csvfile(filename,columns,rows):
        with (root/filename).open("x",encoding="utf-8",newline="") as fp:
            w=csv.writer(fp)
            w.writerow(columns)
            w.writerows(rows)
    regions=[("D01","西部"),("D02","中部"),("D03","东部"),("D04","北部")]
    sites=[(f"W{i:02}",f"维修站{i:02}",regions[(i+1)%len(regions)][0]) for i in range(1,9)]
    csvfile("片区.csv",["k","label"],regions)
    registered["district"]=spec("运行片区目录","片区.csv",["k"],dict(
        k=("运行片区编号","area"),label=("运行片区名称",None)))
    with (root/"维修登记.ndjson").open("x",encoding="utf8") as fp:
        for code,title,area in sites:
            fp.write(json.dumps(dict(service=code,desk=title,section=area),ensure_ascii=False)+"\n")
    registered["team"]=spec("维修站目录","维修登记.ndjson",["service"],dict(
        service=("站码","station"),desk=("站点名称",None),section=("所属片区编号","area")))
    tasks=[]
    items=[]
    for code,_,district in sites:
        for order in range(rnd.randint(54,105)):
            no=f"{order:05}"
            tasks.append((code,no,rnd.randrange(0,160),rnd.choice(regions)[0],rnd.randrange(1,4)))
            for _ in range(rnd.choice([0,0,0,1,1,2,3,4])):
                ordered=rnd.randint(1,85)
                items.append((f"R{len(items):06}",code,no,ordered-rnd.randint(0,ordered),ordered,
                              rnd.choice(["已复核","未复核","已复核","已撤销"]),"excluded-column"))
    rnd.shuffle(tasks)
    rnd.shuffle(items)
    db=sqlite3.connect(root/"服务.sqlite")
    try:
        db.execute("CREATE TABLE ops(site TEXT,seq TEXT,downtime INTEGER,billed TEXT,zone INTEGER,PRIMARY KEY(site,seq))")
        db.executemany("INSERT INTO ops VALUES (?,?,?,?,?)",tasks)
        db.commit()
    finally:
        db.close()
    registered["tickets"]=spec("工单","服务.sqlite",["site","seq"],dict(
        site=("执行站点编号","station"),seq=("站内流水号","order"),
        downtime=("停机分钟数",None),billed=("费用归属片区编号","settlement"),
        zone=("优先级",None)),table="ops")
    csvfile("发料.csv",["id","unit","slip","actual","request","decision","private_note"],items)
    registered["dispatch"]=spec("物料领用明细","发料.csv",["id"],dict(
        id=("领用明细号","dispatch"),unit=("工单所属站码","station"),slip=("站内工单流水号","order"),
        actual=("实发件数",None),request=("申请件数",None),decision=("复核结果",None)))
    # The two keyed sources have the SAME station component. This creates
    # two distinct but provably equivalent ways of reaching the station.
    path=root/"workspace.json"
    path.write_text(json.dumps(dict(organization="synthetic",purpose="acceptance",
                                   sources=registered),ensure_ascii=False,indent=2),encoding="utf-8")
    return path
