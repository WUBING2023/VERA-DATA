"""Create a local synthetic event-window example for the ordinary workspace. No model calls."""
import argparse
import csv
import gzip
import io
from pathlib import Path
import random

from .stay_plans import config, prepare as stays, store


QUESTION = ("我想看每次转入监护单元后首 24 小时的检验登记情况。没有检验条目的停留也算。"
            "请把所有机构合计成一行，依次列出停留次数、这段时间没有检验条目的停留次数、检验条目总数。")


def workspace():
    from nexus.harness.local import LocalWorkspace
    registration = config().model_dump(mode="json")
    registration["sources"]["tests"]["event_count"]["clock"] = dict(
        offset_minutes="labresultoffset",anchor="转入监护单元",allowed_minutes=[360,1440])
    return LocalWorkspace.model_validate(registration)


def prepare(folder, seed):
    """Generate test-only records, including exact boundaries and an unrelated edit clock."""
    stays(folder,seed)
    f=folder/"lab.csv.gz"
    rng=random.Random(seed ^ 301)
    with gzip.open(f,"rt",encoding="utf8",newline="") as raw:
        data=list(csv.reader(raw))
    out=io.StringIO(newline="")
    writer=csv.writer(out)
    writer.writerow(data[0]+["labresultoffset","labresultrevisedoffset"])
    edge=(-720,-1,0,1,359,360,361,1439,1440,1441)
    for i,row in enumerate(data[1:]):
        tick=edge[i%len(edge)] if i%3==0 else rng.randint(-900,3600)
        writer.writerow(row+[tick,tick+rng.randint(10,1000)])
    f.write_bytes(gzip.compress(out.getvalue().encode(),mtime=0))
    cfg=workspace()
    store(folder/"source.json",cfg.model_dump(mode="json"))
    store(folder/"registry.json",dict(
        default_purpose=cfg.purpose,
        actors={"NEXUS_INTAKE_TOKEN":dict(name="operator",role="requester",purposes=[cfg.purpose])},
        local_workspaces=[dict(id="hours",title="合成示例 · 监护与检验登记",owner="operator",
                               config="source.json",organization=cfg.organization,purpose=cfg.purpose,
                               preview_rows=10)]))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",required=True,type=Path)
    parser.add_argument("--seed",type=int,default=214365987)
    args=parser.parse_args()
    prepare(args.out,args.seed)
    print(QUESTION)
