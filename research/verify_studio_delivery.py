"""Verify every shipped Nexus file against the wheel used for a full cohort.

Reads no trial text, question, answer or provider data. The research reader and
the scorer are intentionally NOT included in the Windows product.
"""
from collections import Counter
from hashlib import sha256
import json
import argparse
from pathlib import Path
from zipfile import ZipFile

from research.package_studio import verify,check_directory,digest,require


def read(p):
    return json.loads(p.read_text("utf-8-sig"))


def audit(kit,wheel,report,home):
    details=read(report)
    identity=details["release"]
    actual=verify(kit)
    require(details["kind"]=="five_repeat" and len(details["per_question"])==54 and
            all(t["trials"]==5 for t in details["per_question"]),"incomplete cohort")
    require(digest(wheel)==identity["wheel_sha256"] and wheel.name==identity["wheel"],"wrong wheel")
    receipt=read(kit.with_suffix(".receipt.json"))
    require(actual.items()<=receipt.items() and receipt["wheel_sha256"]==digest(wheel),"ZIP receipt mismatch")
    check_directory(home)
    with ZipFile(kit) as app,ZipFile(wheel) as release:
        config=json.loads(app.read("Nexus/runtime/build.json"))
        require(config["wheel_sha256"]==identity["wheel_sha256"] and config["project_commit"]==receipt["commit"],
                "build identity changed")
        all_files={n for n in release.namelist() if n.startswith("nexus/") and not n.endswith("/")}
        expected={k for k in all_files if not k.startswith("nexus/bench/")}
        prefix="Nexus/runtime/app/"
        shipped={k[len(prefix):] for k in app.namelist() if k.startswith(prefix+"nexus/")}
        require(shipped==expected and len(all_files)==identity["files"],"unexpected product files")
        root=home/"runtime/app"
        local={p.relative_to(root).as_posix() for p in (root/"nexus").rglob("*") if p.is_file()}
        require(local==expected,"unaccounted local files")
        require(not any("/nexus/bench/" in p for p in app.namelist()),"embedded benchmark")
        matching={}
        for name in sorted(expected):
            h=sha256(release.read(name)).hexdigest()
            require(h==sha256(app.read(prefix+name)).hexdigest()==digest(root/name),
                    "portable, installed and trial module mismatch: "+name)
            matching[name]=h
        require(identity["exercise_sha256"]==matching["nexus/algorithms/fictional_desks.json"],"changed training data")
        require(matching["nexus/studio/skills/nexus-data/SKILL.md"]==digest(home/"skills/nexus-data/SKILL.md"),
                "different agent scheme")
        common={k:v for k,v in matching.items() if k.startswith(("nexus/algorithms/","nexus/harness/"))}
        return dict(commit=config["project_commit"],wheel_sha256=digest(wheel),zip_sha256=actual["sha256"],
                    inspection_sha256=digest(report),wheel_files=len(all_files),
                    same_product_files=len(matching),omitted_research_files=len(all_files-expected),
                    matched_python_by_folder=dict(Counter(k.split("/")[1] for k in common if k.endswith(".py"))),
                    same_training_inputs=True,same_skill=True,benchmark_code_in_product=False,
                    portable_python=config["python"],product_files=matching)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("kit","wheel","report","home","write"):
        p.add_argument("--"+name,type=Path,required=True)
    args=p.parse_args()
    data=audit(args.kit,args.wheel,args.report,args.home)
    with args.write.open("x",encoding="utf8") as f:
        json.dump(data,f,indent=2,ensure_ascii=False,allow_nan=False)
    print({k:v for k,v in data.items() if k!="product_files"})
