"""Re-execute sealed analytical plans with the *shipped* interpreter and application.

Usage: Nexus/runtime/python.exe -I -B verify_embedded_queries.py --help
The exact same trial wheel supplies the external research reader only. Data
adapters have additional isolated dependencies not needed by a normal user.
This is an offline portability check, never another attempt at the benchmark.
"""
import argparse
from hashlib import sha256
import importlib.metadata
from importlib.util import spec_from_file_location,module_from_spec
import json
from pathlib import Path
import platform
import sys
import time
from zipfile import ZipFile


def expect(cond,message):
    if not cond:
        raise ValueError(message)


def digest(p):
    with p.open("rb") as f:
        return __import__("hashlib").file_digest(f,"sha256").hexdigest()


def read(p):
    return json.loads(p.read_bytes())


def checked_json(p,h):
    expect(digest(p)==h,"Changed input: "+p.name)
    return read(p)


def offline(event,args):
    if event in ("socket.connect","socket.bind","subprocess.Popen","os.system"):
        raise PermissionError("This check is local and offline")


def mount(args, *, adapters=True):
    import nexus
    runtime=Path(sys.executable).resolve().parent
    cfg=read(runtime/"build.json")
    root=(runtime/"app").resolve(strict=True)
    expect(sys.flags.isolated and sys.dont_write_bytecode and Path(nexus.__file__).resolve()==root/"nexus/__init__.py",
           "Use the isolated embedded runtime with -I -B")
    receipt=read(args.verification)
    expect(digest(args.wheel)==receipt["wheel_sha256"]==cfg["wheel_sha256"] and
           receipt["commit"]==cfg["project_commit"],"Crossed versions")
    expected=receipt["product_files"]
    app={p.relative_to(root).as_posix():digest(p) for p in (root/"nexus").rglob("*") if p.is_file()}
    expect(expected==app and not (root/"nexus/bench").exists(),"Local product mismatch")
    external=args.trial.resolve(strict=True)/"nexus/bench"
    with ZipFile(args.wheel) as w:
        bindings={n[len("nexus/bench/"):]:sha256(w.read(n)).hexdigest() for n in w.namelist()
                  if n.startswith("nexus/bench/") and not n.endswith("/")}
        expect(all(sha256(w.read(p)).hexdigest()==sig for p,sig in app.items()),"Wrong source tree")
    actual={p.relative_to(external).as_posix():digest(p) for p in external.rglob("*") if p.is_file()}
    expect(bindings==actual and "__init__.py" in bindings,"Reader differs from measured wheel")
    # Deliberately do not append the trial package to the import path.
    # Only the research adapter is mounted by name. Every algorithm resolves
    # normally to the embed install's own immutable application directory.
    sys.path.append(str(args.deps.resolve(strict=True)))
    if not adapters:
        expect(not any(m.startswith("nexus.bench") for m in sys.modules), "Research adapter already loaded")
        return root,external,receipt
    spec=spec_from_file_location("nexus.bench",external/"__init__.py",submodule_search_locations=[str(external)])
    module=module_from_spec(spec)
    sys.modules[spec.name]=module
    spec.loader.exec_module(module)
    module.protect_solver("/scoring/","/validate.py","/gold/","/ground_truth","/other_trials/")
    return root,external,receipt


def bind_trials(traces, integrity):
    """Bind every selection and every non-answer to its own independent run.

    An abstention has no SQL output to replay. Do not manufacture a result
    digest for it, and never drop it from the original attempt count.
    """
    expected={(item["dataset"],str(item["query"]),str(i)):row
              for item in integrity["per_question"] for i,row in enumerate(item["runs"])}
    empty=0
    for t in traces:
        prior=expected.pop((t["dataset"],t["query"],t["run"]),None)
        expect(prior is not None, "Repeated or unmatched trial")
        digest=sha256(t["answer"].encode()).hexdigest()
        selected=t["selected_index"]
        expect(prior["answer"]==digest and prior["selected"]==selected
               and prior["statuses"]==[s["shape"]["status"] for s in t["steps"]],
               "Trial and inspection differ")
        indexes=[i for i,s in enumerate(t["steps"]) if s.get("selected")]
        if t["answer"]:
            # Exported traces store the choice once as selected_index.
            # An optional full trace with per-step flags must agree with it.
            expect(type(selected) is int and 0 <= selected < len(t["steps"])
                   and prior["statuses"][selected]=="ok"
                   and (not any("selected" in s for s in t["steps"]) or indexes==[selected])
                   and t.get("verified_answer_sha256")==digest, "Selected result lacks proof")
        else:
            expect(selected is None and not indexes and not prior["passed"]
                   and "verified_answer_sha256" not in t, "Unexpected result for empty trial")
            empty+=1
    # The inspector emits a sparse Counter. A missing key is zero only
    # when every independent trial above actually has a selected result.
    recorded = integrity["total"]["totals"].get("empty", 0)
    expect(not expected and type(recorded) is int and empty == recorded,
           "Incomplete no-answer audit")


def verify(args):
    sys.addaudithook(offline)
    root,external,receipt=mount(args)
    from nexus.bench.dab_verify import confirm
    expect(not receipt.get("offline_replay_only"), "Use the measured release for bundle validation")
    manifest=read(args.bundle/"manifest.json")
    expect(manifest["algorithm"]=="Nexus Investigate" and not manifest["submitted"],"Wrong study")
    integrity=checked_json(args.integrity,receipt["inspection_sha256"])
    expect(set(manifest["receipts"])=={r["score_sha256"] for r in integrity["reads"]},
           "Bundle and inspection differ")
    traces=checked_json(args.bundle/"traces.json",manifest["files"]["traces.json"])
    expect(len(traces)==270 and len(set((t["dataset"],t["query"],t["run"]) for t in traces))==270,
           "Incomplete trials")
    bind_trials(traces,integrity)
    groups=sorted({t["dataset"] for t in traces})
    expect(len(groups)==12,"Changed domain roster")
    start=time.monotonic()
    results={}
    for group in groups:
        rows=[t for t in traces if t["dataset"]==group]
        chosen=[t for t in rows if t["answer"]]
        prior=[t.pop("verified_answer_sha256") for t in chosen]
        begin=time.monotonic()
        counts=confirm(rows,args.assets,args.out.parent)
        expect(counts=={group:len(chosen)} and [t["verified_answer_sha256"] for t in chosen]==prior,
               "Changed sealed answer in "+group)
        results[group]=dict(attempts=len(rows),verified=len(chosen),
                            empty=len(rows)-len(chosen),seconds=round(time.monotonic()-begin,3))
        print(group,results[group],flush=True)
    local=set()
    for name,module in list(sys.modules.items()):
        if name!="nexus" and not name.startswith("nexus."):
            continue
        filename=getattr(module,"__file__",None)
        if not filename:
            continue
        if name=="nexus.bench" or name.startswith("nexus.bench."):
            expect(Path(filename).resolve().is_relative_to(external),"Unidentified adapter")
        else:
            expect(Path(filename).resolve().is_relative_to(root),"Non-product code: "+name)
            local.add(name)
    expect("nexus.algorithms.fact_catalog" in local,"Product facts not loaded")
    versions={n:importlib.metadata.version(n) for n in
              ("duckdb","sqlglot","numpy","scipy","scikit-learn","pyarrow","pandas","pymongo","dnspython")}
    return dict(offline=True,requests=0,submitted=False,kind="re-execute selected SQL, no replanning",
        python=platform.python_version(),versions=versions,shipped_modules=sorted(local),
        attempts=len(traces),no_selected_answer=sum(v["empty"] for v in results.values()),
        answer_text_and_shapes_equal=sum(v["verified"] for v in results.values()),domains=results,
        seconds=round(time.monotonic()-start,3),commit=receipt["commit"],wheel_sha256=receipt["wheel_sha256"],
        portable_zip_sha256=receipt["zip_sha256"],manifest_sha256=digest(args.bundle/"manifest.json"),
        checker_sha256=digest(Path(__file__)),adapters_sha256=digest(args.deps.parent/"packages-lock.json"))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("wheel","trial","bundle","assets","verification","integrity","deps","out"):
        parser.add_argument("--"+key,type=Path,required=True)
    p=parser.parse_args()
    if p.out.exists():
        raise FileExistsError(p.out)
    report=verify(p)
    with p.out.open("x",encoding="utf-8") as f:
        json.dump(report,f,ensure_ascii=False,allow_nan=False,indent=2)
    print(report["answer_text_and_shapes_equal"],report["seconds"])
