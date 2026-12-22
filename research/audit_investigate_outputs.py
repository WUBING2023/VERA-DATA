"""Offline display drift diagnostic for an already sealed five-trial cohort.

Never grades or chooses a response. Column inclusion does not mean optional
columns were asked for, row order can matter, and rounding can change a rank.
Keep these as review signals alongside, not in place of, the official scores.
"""
from collections import Counter
from decimal import Decimal, InvalidOperation
import argparse
import csv
from hashlib import sha256
from itertools import combinations
from pathlib import Path
import re

from nexus.bench import read, require, sha, write

NAMES=("字面一致","仅行序不同","小数显示差异","有答卷另列字段","值或结构需复查","有空答")


def _shown(a,b):
    """Only decimal quantities with an observable precision, never identifier prefixes."""
    if a==b:
        return True
    if not all(re.fullmatch(r"-?(?:0|[1-9]\d{0,15})\.\d{1,18}",cell) for cell in (a,b)):
        return False
    try:
        x,y=Decimal(a),Decimal(b)
        coarser=max(x.as_tuple().exponent,y.as_tuple().exponent)
        return abs(x-y)<=Decimal(5).scaleb(coarser-1)
    except InvalidOperation:
        return False


def _table(value):
    rows=tuple(tuple(cell.strip() for cell in line.split(" | ")) for line in value.splitlines())
    if not rows or len({len(row) for row in rows})!=1:
        return ()
    return rows


def _similar(left,right):
    return len(left)==len(right) and all(
        len(a)==len(b) and all(_shown(x,y) for x,y in zip(a,b,strict=True))
        for a,b in zip(left,right,strict=True))


def _relation(a,b):
    if a==b:
        return 0
    original=_table(a)
    other=_table(b)
    if not original or not other or len(original)!=len(other):
        return 4
    if Counter(original)==Counter(other):
        return 1
    if _similar(original,other):
        return 2
    if len(original[0])==len(other[0]):
        return 4
    short,long=sorted((original,other),key=lambda t:len(t[0]))
    if len(long[0])>8 or len(long)>2500:
        return 4
    for keep in combinations(range(len(long[0])),len(short[0])):
        projected=tuple(tuple(row[k] for k in keep) for row in long)
        if _similar(short,projected) or Counter(projected)==Counter(short):
            return 3
    return 4


def review(values):
    if not all(v.strip() for v in values):
        return NAMES[-1]
    # Pairwise checks prevent two incompatible answers being linked by a third.
    return NAMES[max((_relation(a,b) for a,b in combinations(set(values),2)), default=0)]


def audit(manifest,roots):
    data=read(manifest)
    require(data["kind"]=="five_repeat" and len(roots)==len(data["reads"])==5,"Five scored trials required")
    for folder,info in zip(roots,data["reads"],strict=True):
        require(sha(folder/"seal.json")==info["seal_sha256"] and sha(folder/"score.json")==info["score_sha256"],
                "Scoring order or seal changed")
    detail=[]
    seen=set()
    for item in data["per_question"]:
        key=item["dataset"],item["query"]
        require(key not in seen and re.fullmatch(r"[A-Za-z0-9_]+",key[0])
                and type(key[1]) is int and key[1]>=1,"Invalid run identity")
        seen.add(key)
        values=[]
        for folder,record in zip(roots,item["runs"],strict=True):
            value=read(folder/"predictions"/f"{key[0]}-{key[1]}.json")["answer"]
            require(sha256(value.encode()).hexdigest()==record["answer"],"Changed answer after scoring")
            values.append(value)
        detail.append(dict(dataset=key[0],query=key[1],passes=item["passed"],distinct=len(set(values)),
                           review=review(values)))
    require(len(seen)==54,"Expected all 54 questions")
    return dict(inspection_sha256=sha(manifest),counts=dict(Counter(d["review"] for d in detail)),
                questions=detail,scope="Display triage only. Does not establish semantic correctness.")


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs",nargs=5,type=Path,required=True)
    ap.add_argument("--manifest",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    args=ap.parse_args()
    result=audit(args.manifest,args.runs)
    require(not any(args.out.resolve().is_relative_to(folder.resolve()) for folder in args.runs),
            "Write outside scored runs")
    args.out.mkdir(parents=True,exist_ok=False)
    write(args.out/"summary.json",result)
    with (args.out/"输出差异.csv").open("x",encoding="utf-8-sig",newline="") as file:
        writer=csv.writer(file)
        writer.writerow(["来源","题号","原判通过次数","5 次中的不同原文数","需要关注的差异"])
        for row in result["questions"]:
            writer.writerow([row[k] for k in ("dataset","query","passes","distinct","review")])
    print(result["counts"])


if __name__=="__main__":
    main()
