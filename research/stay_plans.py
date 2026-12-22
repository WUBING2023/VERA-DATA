"""Generate plans only on synthetic data. No parameter for a real source or a judge."""
import csv
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import sys
from time import monotonic

from nexus.harness.agent import LocalPlanner
from nexus.harness.local import LocalWorkspace, plan_files
from nexus.model import ChatModel
from nexus.store import digest


QUESTIONS = {
    "sites": "每家机构一行，统计去重人数、住院次数、监护停留次数、没有检验条目的停留次数和检验条目总数。"
             "保留没有检验的停留。输出机构 site、人数 people、住院次数 admissions、停留次数 stays、"
             "无检验停留数 absent、检验条目数 entries。按机构原编号的文本升序。",
    "network": "全网合在一起只输出一行。统计跨机构去重的人数 people、住院次数 admissions、监护停留次数 stays、"
               "未关联到检验条目的停留次数 absent、检验条目总数 entries。把无检验的停留也算进去。",
    "repeat": "只看同一次住院中至少发生两次监护停留的住院。按机构统计这些住院的去重人数 people、住院次数 admissions、"
              "监护停留次数 stays 和全部检验条目数 entries，无检验也计入停留。只列有符合条件住院的机构。"
              "输出 site、people、admissions、stays、entries，按机构原编号的文本升序。",
    "overlap": "跨机构核对。对于出现在两家或更多不同机构的人，统计去重人数 people、这些人在各机构分别去重后的"
               "人数之和 memberships、前者相对后者少的人数 extra。只输出一行 people、memberships、extra。",
    "none": "找出整个住院期间所有监护停留都没有任何检验条目的住院。全网合计一行，给出这些住院涉及的"
            "跨机构去重人数 people、住院次数 admissions、监护停留次数 stays。"
}


def config():
    return LocalWorkspace.model_validate(dict(
        organization="research", purpose="verification", max_steps=7,
        sources={
            "visits":dict(file="patient.csv.gz", primary=["unit_key"], label="监护停留登记",
                          columns={"unit_key":"stay", "admit_key":"admission","person_key":"person","site_key":"facility"},
                          labels=dict(unit_key="监护停留编号",admit_key="住院编号",person_key="患者全局编号",site_key="机构编号"),
                          headers=dict(unit_key="patientunitstayid",admit_key="patienthealthsystemstayid",
                                       person_key="uniquepid",site_key="hospitalid")),
            "tests":dict(file="lab.csv.gz",primary=["unit_ref"],label="检验登记",
                         columns={"unit_ref":"stay","volume":None},
                         labels=dict(unit_ref="监护停留编号",volume="该停留的检验条目数"),
                         headers=dict(unit_ref="patientunitstayid"),
                         event_count=dict(event_id="labid",output="volume"))
        }))


def binary(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def store(path, value):
    with path.open("x",encoding="utf8") as f:
        json.dump(value, f, ensure_ascii=False, indent=1, allow_nan=False)


def prepare(path, seed):
    path.mkdir(exist_ok=False)
    r = random.Random(seed)
    units, events = [], []
    for p in range(280):
        sites = r.sample(range(1,10),r.choices([1,2,3],weights=[70,25,5])[0])
        for site in sites:
            for a in range(r.choice([1,1,1,2,3])):
                for _ in range(r.choice([1,1,1,1,2,3])):
                    unit = f"{len(units)+1:06d}"
                    units.append([unit,f"{site:02d}{p:04d}{a:02d}",f"{p:05d}",f"{site:02d}","not granted"])
                    for _ in range(r.choice([0,0,1,2,13,27,70])):
                        events.append([f"mock-{len(events)+1}",unit,"not granted"])
    for name, header, data in [
        ("patient","patientunitstayid patienthealthsystemstayid uniquepid hospitalid other",units),
        ("lab","labid patientunitstayid other",events)]:
        r.shuffle(data)
        s=io.StringIO(newline="")
        w=csv.writer(s)
        w.writerow(header.split())
        w.writerows(data)
        (path/(name+".csv.gz")).write_bytes(gzip.compress(s.getvalue().encode(),mtime=0))


def run(path, seed):
    url=os.environ.get("OPENAI_BASE_URL","")
    if not (url==os.environ.get("OPENAI_API_BASE") and re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}/v1",url)
            and os.environ.get("NEXUS_RESEARCH_MODEL")=="deepseek-flash" and os.environ.get("OPENAI_API_KEY")):
        raise ValueError("Use the approved synthetic metered relay.")
    path.mkdir(exist_ok=False)
    root=path/"synthetic"
    prepare(root,seed)
    files={f.name:binary(f) for f in root.iterdir()}
    workspace=config()
    store(path/"scope.json",dict(seed=seed, synthetic=True, config=workspace.model_dump(mode="json"),
                                 files=files, questions=QUESTIONS, source_code=binary(Path(__file__))))
    for case, text in QUESTIONS.items():
        replies={}
        planner=LocalPlanner(ChatModel(url,"deepseek-flash",os.environ["OPENAI_API_KEY"]))
        def capture(resp):
            if resp.is_success:
                choice=resp.json()["choices"][0]
                raw=choice["message"]["content"]
                if isinstance(raw,str):
                    replies[digest(raw)] = raw
        planner.capture=capture
        start=monotonic()
        result=plan_files(workspace,root,text,planner)
        plan=result.planning or {}
        if any(binary(root/k)!=v for k,v in files.items()):
            raise ValueError("Changed inputs.")
        record=dict(tag=case, request=text, status=result.status, reason=result.reason, planning=plan,
                    replies=replies, seconds=round(monotonic()-start,3), candidate=result.value)
        store(path/(case+".json"),record)
        print(case,result.status,result.reason,len(plan.get("llm",[])),record["seconds"],flush=True)
    store(path/"freeze.json",{p.name:binary(p) for p in sorted(path.glob("*.json"))})


if __name__=="__main__":
    run(Path(sys.argv[1]).resolve(),int(sys.argv[2]))
