"""Prove the binary identity of a later replay target, never grant it a live score.

The same-version signed-off delivery record and its complete five-repeat study
are prerequisites. This audit checks the target wheel, kit and unpacked SDK.
The paid cohort remains tied to the original version even if all steps replay.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from research.verify_studio_delivery import check_directory, digest, read, require, verify


def identities(old, study, report_hash, target):
    origin=study["release"]["wheel_sha256"]
    require(origin == old["wheel_sha256"] and not old.get("offline_replay_only")
            and old["inspection_sha256"]==report_hash and target!=origin,
            "Requires the original measured release and a separate replay target")
    require(study["kind"]=="five_repeat" and len(study["reads"])==5 and
            len(study["per_question"])==54 and all(q["trials"]==5 for q in study["per_question"]),
            "Incomplete evidence")
    return origin


def audit(kit,wheel,report,home,previous):
    old=read(previous)
    study=read(report)
    report_hash=digest(report)
    target=digest(wheel)
    origin=identities(old,study,report_hash,target)
    app=verify(kit)
    receipt=read(kit.with_suffix(".receipt.json"))
    require(app.items()<=receipt.items() and receipt["wheel_sha256"]==target,"Wrong target kit")
    check_directory(home)
    root=home/"runtime"/"app"
    with ZipFile(kit) as packaged, ZipFile(wheel) as w:
        require(packaged.read("Nexus/runtime/SHA256SUMS")==(home/"runtime/SHA256SUMS").read_bytes(),
                "Unpacked dependency manifest changed")
        cfg=read(home/"runtime/build.json")
        require(cfg["wheel_sha256"]==target and cfg["project_commit"]==receipt["commit"],
                "Changed build identity")
        names={k for k in w.namelist() if k.startswith("nexus/") and
               not k.startswith("nexus/bench/") and not k.endswith("/")}
        shipped={p.relative_to(root).as_posix():digest(p) for p in (root/"nexus").rglob("*") if p.is_file()}
        require(not (root/"nexus/bench").exists() and shipped.keys()==names,"Changed application files")
        for k in names:
            require(sha256(w.read(k)).hexdigest()==shipped[k],"Changed product: "+k)
    before=old["product_files"]
    changes=sorted(k for k in set(shipped)|set(before) if shipped.get(k)!=before.get(k))
    for p in ("nexus/algorithms/","nexus/harness/documented.py"):
        require(any(k.startswith(p) for k in names) and not any(k.startswith(p) for k in changes),
                "Planner changed, a new live experiment is required")
    return dict(offline_replay_only=True,new_scores=0,new_calls=0,
                measured_wheel_sha256=origin,measured_commit=old["commit"],original_audit_sha256=digest(previous),
                inspection_sha256=report_hash,commit=cfg["project_commit"],wheel_sha256=target,
                zip_sha256=app["sha256"],product_files=shipped,changes=changes)


if __name__=="__main__":
    args=argparse.ArgumentParser(description=__doc__)
    for name in ("kit","wheel","report","home","previous","write"):
        args.add_argument("--"+name,type=Path,required=True)
    p=args.parse_args()
    data=audit(p.kit,p.wheel,p.report,p.home,p.previous)
    with p.write.open("x",encoding="utf8") as fd:
        json.dump(data,fd,indent=2,allow_nan=False)
    print("artifact comparison only",data["measured_commit"],data["commit"],data["changes"])
