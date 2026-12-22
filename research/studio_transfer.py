"""New scenario for the MCP desk. Synthetic only. No answers, SQL plans or query IDs in the app."""
import csv
from pathlib import Path
from random import Random
import json
import sqlite3


QUESTIONS=(
    "按接诊中心名称统计预约登记条数，所有状态都算。以实际接诊中心为准，不看开单方。",
    "按接诊中心名称分组，只看预约状态为“已到”的记录。每个中心有多少位不同的登记人？同一个登记人在同一个中心多次预约只算一次。",
    "请包含所有预约，给我预约总数、完全没有签到流水的预约数和签到流水总条数。",
    "请按接诊中心名称算平均候诊分钟数。只看预约状态为“已到”并且候诊分钟数不低于 15 的预约。",
    "按接诊中心名称汇总签到流水的耗时秒数，只把核销状态为“已核销”的流水算进去。",
    "请列出已到的预约次数，按接诊中心名称、时段类型分组。这两列依次放在次数前面。",
    "所有预约状态为“已到”的记录里，一次候诊最长是多少分钟？请按接诊中心名称分别列出。",
    "按时段类型，分别算核销状态为“已核销”的签到流水明细有多少条。只输出时段类型和条数。"
)


def build(root:Path,seed:int):
    """Different aliases, file types and paths from the development scenario.

    Four operational sources. Timeslots repeat at every centre. Referrer
    codes look exactly like service centre codes and have perfect coverage.
    """
    root.mkdir(parents=True,exist_ok=False)
    rnd=Random(seed)
    locations=[("Z07","临河"),("Z11","双塔"),("Z15","桂林路"),("Z22","园区北")]
    sessions=[]
    sign=[]
    appointments=[]
    for code,_ in locations:
        for j in range(12):
            clock=f"{j:04}"
            sessions.append((code,clock,["上午","下午"][j%2]))
            for _ in range(rnd.randint(22,44)):
                person=str(9007199254740992+rnd.randrange(1,143))
                proc=f"T{len(appointments):06}"
                state=rnd.choice(["已到"]*6+["改期","取消","未到"])
                refer=rnd.choice(locations)[0]
                appointments.append((proc,code,clock,person,state,rnd.randint(0,85) if state=="已到" else None,refer,
                                     "excluded-column"))
                for _ in range(rnd.choice([0,1,1,2,3]) if state=="已到" else 0):
                    sign.append((len(sign)+1,proc,rnd.randint(11,116),rnd.randint(100,200),
                                 rnd.choice(["已核销","已核销","作废"])))
    rnd.shuffle(sessions)
    rnd.shuffle(appointments)
    rnd.shuffle(sign)
    with (root/"网点.ndjson").open("x",encoding="utf8") as out:
        for code,title in locations:
            out.write(json.dumps(dict(uid=code,name=title),ensure_ascii=False)+"\n")
    for path,labels,items,sep in [
        ("排班.tsv",["loc","tno","daypart"],sessions,"\t"),
        ("签到.csv",["rid","src","length_s","est_s","state"],sign,",")]:
        with (root/path).open("x",encoding="utf8",newline="") as fh:
            w=csv.writer(fh,delimiter=sep)
            w.writerow(labels)
            w.writerows(items)
    db=sqlite3.connect(root/"排队.sqlite")
    try:
        db.execute("CREATE TABLE visits(ref TEXT PRIMARY KEY,org TEXT,period TEXT,receiver TEXT,status TEXT,wait INTEGER,origin TEXT,private_note TEXT)")
        db.executemany("INSERT INTO visits VALUES (?,?,?,?,?,?,?,?)",appointments)
        db.commit()
    finally:db.close()
    def src(label,file,primary,columns,**kwargs):
        return dict(label=label,file=file,primary=primary,columns={k:v for k,(_,v) in columns.items()},
                    labels={k:h for k,(h,_) in columns.items()},**kwargs)
    sources={
        "point":src("接诊中心目录","网点.ndjson",["uid"],dict(uid=("接诊中心代号","destination"),name=("接诊中心名称",None))),
        "schedule":src("接诊排班","排班.tsv",["loc","tno"],dict(
            loc=("接诊网点","destination"),tno=("点内时段编号","slot"),daypart=("时段类型",None))),
        "booking":src("预约登记","排队.sqlite",["ref"],dict(
            ref=("预约流水","booking"),org=("实际接诊中心代号","destination"),period=("本中心时段","slot"),
            receiver=("登记人代号","person"),status=("预约状态",None),wait=("候诊分钟数",None),
            origin=("开单方代号","referrer")),table="visits"),
        "receipts":src("签到流水","签到.csv",["rid"],dict(
            rid=("签到明细号","entry"),src=("对应预约","booking"),length_s=("耗时秒数",None),
            est_s=("预计耗时秒数",None),state=("核销状态",None)))}
    cfg=root/"workspace.json"
    cfg.write_text(json.dumps(dict(organization="synthetic",purpose="queue_audit",sources=sources),
                               ensure_ascii=False,indent=2),encoding="utf8")
    return cfg
