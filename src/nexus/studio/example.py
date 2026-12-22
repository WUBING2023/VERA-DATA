"""Small, reproducible, non-patient data. No downloads, keys, or existing files."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from random import Random
import csv
import json
import sqlite3

from ..harness.local import LocalWorkspace

TITLE = "门诊运营"
DISCLAIMER = "合成示例"

def create(folder: Path, *, seed: int = 412, size: int = 720) -> Path:
    # Never let example generation overwrite a workspace, even on a second click.
    if size < 1 or size > 3000:
        raise ValueError("sample_size")
    folder.mkdir(parents=True, exist_ok=False)
    random = Random(seed)
    config = {}
    def register(key, label, file, primary, cols, table=None):
        config[key] = dict(label=label, file=file, table=table, primary=[primary],
                           columns={c:s for c,(_,s) in cols.items()},
                           labels={c:t for c,(t,_) in cols.items()})
    def text_file(name, rows):
        with (folder/name).open("x",encoding="utf-8-sig",newline="") as stream:
            csv.writer(stream).writerows(rows)
    sites = [("C01","东院区"),("C02","南院区"),("C03","北院区")]
    units = [(f"D{i:02d}", title) for i,title in enumerate(("内科","眼科","儿科","骨科","口腔科","耳鼻喉科"),1)]
    text_file("院区目录.csv",[("campus_key","site_name"),*sites])
    register("campuses","院区目录","院区目录.csv","campus_key",{
        "campus_key":("院区编码","site"),"site_name":("院区",None)})
    text_file("科室目录.csv",[("unit","department_name"),*units])
    register("departments","科室目录","科室目录.csv","unit",{
        "unit":("科室编码","unit"),"department_name":("科室",None)})
    visits, labs, visits_back = [], [("item","ref","kind","elapsed_min")], []
    for i in range(1,size+1):
        code = f"V{i:06d}"
        dept = random.choices(units,[27,15,22,12,14,10])[0][0]
        campus = random.choices(sites,[41,34,25])[0][0]
        clock = datetime(2026,6,1,8) + timedelta(days=random.randrange(30),minutes=random.randrange(480))
        minutes = random.randint(3, 36) + (int(campus[-1])-1)*4 + int(dept[-1])
        visits.append((code,dept,campus,clock.isoformat(timespec="minutes"),minutes))
        for _ in range(random.choices([0,1,2,3],[38,35,20,7])[0]):
            labs.append((f"L{len(labs):06d}",code,random.choice(["常规","复检","补检"]),random.randint(8,210)))
        if random.random()<.55:
            for _ in range(random.choices([1,2],[85,15])[0]):
                visits_back.append((f"F{len(visits_back)+1:06d}",code,random.choice(["电话","线上"]),
                                    random.choice(["已完成","已完成","已完成","待联系"])))
    connection=sqlite3.connect(folder/"门诊业务.sqlite")
    try:
        with connection:
            connection.execute("CREATE TABLE visits(visit_id TEXT PRIMARY KEY,dept_code TEXT,site_code TEXT,"
                               "admitted_at TEXT,wait_min INTEGER)")
            connection.executemany("INSERT INTO visits VALUES (?,?,?,?,?)",visits)
    finally:
        connection.close()
    register("visits","门诊登记","门诊业务.sqlite","visit_id",{
        "visit_id":("就诊号","visit"),"dept_code":("科室编码","unit"),"site_code":("院区编码","site"),
        "admitted_at":("登记时间",None),"wait_min":("候诊分钟数",None)},table="visits")
    text_file("检验记录.csv",labs)
    register("labs","检验记录","检验记录.csv","item",{
        "item":("检验流水号","lab"),"ref":("就诊号","visit"),"kind":("检验类别",None),"elapsed_min":("处理分钟数",None)})
    with (folder/"随访登记.ndjson").open("x",encoding="utf-8") as stream:
        for key,ref,kind,state in visits_back:
            stream.write(json.dumps(dict(event=key,encounter=ref,channel=kind,status=state),ensure_ascii=False)+"\n")
    register("followups","随访登记","随访登记.ndjson","event",{
        "event":("随访流水号","follow_up"),"encounter":("就诊号","visit"),
        "channel":("随访方式",None),"status":("随访状态",None)})
    spec = LocalWorkspace.model_validate(dict(organization="example",purpose="training",sources=config))
    target=folder/"workspace.json"
    with target.open("x",encoding="utf-8") as stream:
        stream.write(spec.model_dump_json(indent=2,exclude_none=True))
    return target
