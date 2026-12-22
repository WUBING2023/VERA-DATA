"""Replay the deployed planner using *only* its sealed model exchanges.

This is a portability check, never a new solve or grade. Rebuild each
question and all evidence from the authorized source in a private session.
An exchange is released only after an exact match of the outgoing payload
to that particular trial and run. The prediction is opened only afterwards.
"""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import argparse
import platform
import sys
import time


def support():
    spec=spec_from_file_location("_mount",Path(__file__).with_name("verify_embedded_queries.py"))
    check=module_from_spec(spec)
    spec.loader.exec_module(check)
    return check


verify=support()
expect=verify.expect
checked_json=verify.checked_json
digest=verify.digest


def same(obj,other):
    def canonical(x):
        return json.dumps(x,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(",",":"))
    return canonical(obj)==canonical(other)


class EvidenceChanged(ValueError):
    pass


class RecordedError(RuntimeError):
    pass


class Exchanges:
    """No credentials, network client, optimizer, task search or alternative exchange."""

    def __init__(self,folder,seals,indices,task):
        self.root=folder
        self.seals=seals
        self.steps=indices
        self.task=task
        self.entries=[]
        self.attempts=0

    def read(self,index,part):
        name=f"{index:03d}-{part}.json"
        return checked_json(self.root/name,self.seals[name])

    def request(self,messages,*,task,tokens=1600,structured=False):
        # Verify the original wire encoding without importing a research client.
        def wire_hash(body):
            return sha256(json.dumps(body,sort_keys=True,ensure_ascii=False,
                                      separators=(",",":"),allow_nan=False).encode()).hexdigest()
        self.attempts+=1
        if task!=self.task or len(self.entries)>=len(self.steps):
            raise EvidenceChanged("unrecorded_request")
        index=self.steps[len(self.entries)]
        entry=self.read(index,"receipt")
        expect(entry["task"]==task,"Exchange task mismatch")
        payload=dict(model="deepseek-flash",messages=messages,temperature=0,thinking={"type":"disabled"},
                     max_tokens=tokens,stream=False)
        if structured:
            payload["response_format"]={"type":"json_object"}
        saved=self.read(index,"request")
        expect(wire_hash(saved)==entry["payload_sha256"],"Exchange seal mismatch")
        if not same(payload,saved):
            raise EvidenceChanged("payload_changed")
        self.entries.append(entry)
        if entry["state"]!="ok":
            if entry.get("http_status") in (400,502,503,504):
                if "nexus.bench.model" in sys.modules:
                    raise sys.modules["nexus.bench.model"].ModelIssue("Reproducing a recorded transport error")
                raise RecordedError("Reproducing a recorded transport error")
            raise EvidenceChanged("unverified_response")
        raw=self.read(index,"response")
        expect(raw["finish"]==entry["finish"],"Finish state mismatch")
        return raw["answer"],raw["finish"]


def index_calls(folder,seal):
    seq=defaultdict(list)
    n=seal["result"]["calls"]
    hashes=seal["calls_sha256"]
    for index in range(1,n+1):
        name=f"{index:03d}-receipt.json"
        info=checked_json(folder/name,hashes[name])
        seq[info["task"]].append(index)
    return seq


def reroute(exchanges,token):
    """Change only the caller's routing label, never the receipt or its payload.

    The sealed transport is still locked to a single original trial and task.
    An identifier used by the solver to construct a message changes the payload
    and causes verification to fail before a response can be supplied.
    """
    expect(token!=exchanges.task,"Unchanged route")

    class Envelope:
        @property
        def entries(self):
            # Only the fields needed for failure recovery and request tracing.
            return [{k:v for k,v in rec.items() if k in ("id","http_status","transport_interrupted")}
                    for rec in exchanges.entries]

        def request(self,messages,*,task,tokens=1600,structured=False):
            if task!=token:
                raise EvidenceChanged("route_changed")
            return exchanges.request(messages,task=exchanges.task,tokens=tokens,structured=structured)

    return Envelope()


def export_context(args, receipt):
    """Run separately. Only public questions, metadata and source pointers cross over."""
    from nexus.bench import Job, investigate as iv, dab_native as dn
    from nexus.algorithms import lookup
    spec = lookup("investigate")
    job = Job(spec, (args.assets/spec.project).resolve(strict=True), args.out.parent, None, "evidence", False, 0)
    tasks = iv.cases(job.case)
    assets = dn.supplies(job, dict.fromkeys(d for d, q in tasks))
    entries = [[d, q, *iv.inputs(job, d, q)] for d, q in tasks]
    return dict(tasks=entries, inputs=assets, loader=dn.READER, dumps=dn.DUMPS,
                extension=dn.EXTENSION, project=spec.project,
                wheel=receipt["wheel_sha256"], checker=digest(Path(__file__)))


def archive_guard(event, args):
    import os
    if event == "open" and isinstance(args[0], (str, bytes)):
        name = os.fsdecode(args[0]).replace("\\", "/").casefold()
        if any(s in name for s in ("/scoring/", "/validate.py", "/gold/", "/ground_truth", "/other_trials/")):
            raise PermissionError("Scoring data unavailable")
    if event == "import" and str(args[0]).startswith("nexus.bench"):
        raise PermissionError("Research adapter unavailable in direct mode")


def load_context(index, root, receipt):
    """Allow the pinned physical format reader only. No benchmark package imports."""
    expect(index["wheel"] == receipt["wheel_sha256"] and index["checker"] == digest(Path(__file__)),
           "Context belongs to a different checker or product")
    project = (root/index["project"]).resolve(strict=True)
    expect(project.parent == root.resolve(strict=True), "Unexpected project path")
    reader = project/"deliverables/nexus-e22-rule-audit-20261203/strict_dab_sources.py"
    helper = project.parents[3]/"research/dab_snapshot_preparation.py"
    extension = project/"envs/duckdb-1.5.0-official/sqlite_scanner.duckdb_extension"
    expect((digest(reader), digest(helper), digest(extension)) ==
           (index["loader"], index["dumps"], index["extension"]), "Input reader changed")
    for path, name in ((helper,"dab_snapshot_preparation"),(reader,"strict_dab_sources")):
        spec = spec_from_file_location(name, path)
        module = module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    expect(module.EXTENSION.resolve() == extension.resolve(), "Different SQLite scanner")
    assets=index["inputs"]
    for group in assets.values():
        signatures = []
        for info in group["native_files"]:
            path = Path(info["local_path"]).resolve(strict=True)
            expect(path.is_relative_to(project.parents[2]) and path.stat().st_size == info["bytes"],
                   "Unexpected source")
            signatures.append(digest(path))
        expect(signatures == group["snapshot"], "Physical source changed")
    released = {(d, n): (q, hints) for d, n, q, hints in index["tasks"]}
    expect(len(released) == len(index["tasks"]) == 54, "Invalid released tasks")
    return assets, released


@contextmanager
def projected_snapshot(directory, asset):
    """Mount physical sources only. No question, routing, scoring or policy decisions."""
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    import duckdb
    from strict_dab_sources import Sources, EXTENSION, literal, identifier, ROW_CAP, CHAR_CAP
    with TemporaryDirectory(dir=directory, prefix="registered-") as temporary, closing(duckdb.connect(
        ":memory:", config={"allow_unsigned_extensions":"false", "allow_community_extensions":"false",
        "autoinstall_known_extensions":"false", "autoload_known_extensions":"false",
        "python_enable_replacements":"false", "threads":"2", "memory_limit":"650MB",
        "temp_directory":temporary, "max_temp_directory_size":"96MB"})) as db:
        db.execute(f"LOAD {literal(EXTENSION)}")
        bindings = []
        host = SimpleNamespace(db=db)
        for idx, item in enumerate(asset["native_files"]):
            Sources.bind_source(host, idx, item, bindings)
        count = Counter(name.casefold() for name, *_ in bindings)
        relations, notes = {}, {}
        for name, label, relation, fields, partitioned in bindings:
            public = name if count[name.casefold()] == 1 else f"{Path(label).stem}_{name}"
            expect(public.casefold() not in {x.casefold() for x in relations}, "Ambiguous input relation")
            db.execute(f"CREATE TEMP VIEW {identifier(public)} AS SELECT * FROM {relation}")
            relations[public] = list(fields)
            if partitioned:
                notes[public] = "__source_table is the original shard name. All original rows are retained."
        db.create_function("chi_square_tail", Sources.chi_square_tail, ["DOUBLE","BIGINT"],"DOUBLE")
        db.execute("CREATE MACRO link_key(value) AS ltrim(trim(cast(value AS VARCHAR)), '#')")
        db.execute("SET enable_external_access=false")
        db.execute("SET lock_configuration=true")
        expect(db.execute("SELECT current_setting('enable_external_access'), "
                           "current_setting('python_enable_replacements'), "
                           "current_setting('lock_configuration')").fetchone() == (False,False,True),
                "Unprotected native connection")
        yield SimpleNamespace(db=db, relations=relations, notes=notes,
                              max_rows=ROW_CAP, max_chars=CHAR_CAP)


def direct_replay(out, asset, question, hints, transport, token, budget, *, interface=None):
    """Replay precisely the public interface used by the recorded generation."""
    from tempfile import TemporaryDirectory
    from strict_dab_sources import Sources
    from nexus.algorithms.inquiry import analyze

    def callback(messages):
        try:
            raw, finish = transport.request(messages, task=token, tokens=2400, structured=True)
        except RecordedError:
            raw, finish = "", ("temporary_failure" if transport.entries[-1].get("transport_interrupted")
                               else "unavailable")
        return raw, finish, transport.entries[-1]["id"]

    if interface == "nexus.harness.documented.answer":
        from nexus.harness.documented import answer
        with projected_snapshot(out, asset) as host:
            return answer(host.db, host.relations, question, callback, notes=host.notes,
                          description=hints["db_description"], guidance=hints["db_description_withhint"],
                          attempts=budget, seconds=38, max_rows=host.max_rows, max_chars=host.max_chars)
    expect(interface is None, "Unknown request interface")
    with TemporaryDirectory(dir=out, prefix="portable-") as scratch:
        with closing(Sources(asset["native_files"], scratch)) as reader:
            return analyze(reader, question, callback, description=hints["db_description"],
                           guidance=hints["db_description_withhint"], attempts=budget)


def replay(job,asset,base,seal,seq,domain,num,*,opaque=False,released=None):
    if released is None:
        from nexus.bench import investigate as iv,dab_native as dn
    task=f"{domain}:{num}"
    log=Exchanges(base/"calls",seal["calls_sha256"],seq[task],task)
    budget=seal["result"]["max_per_query"]
    expect(1<=len(log.steps)<=budget==4,"Missing requests or different budget")
    question,hints=iv.inputs(job,domain,num) if released is None else released[domain,num]
    interface=seal["result"].get("execution_interface")
    row=dict(dataset=domain,query=num,requests=len(log.steps),identical=False,interface=interface)
    token=sha256((base.name+"/"+str(seq[task][0])).encode()).hexdigest()[:24] if opaque else task
    transport=reroute(log,token) if opaque else log
    try:
        if released is not None:
            answer,steps,prep=direct_replay(job,asset,question,hints,transport,token,budget,interface=interface)
        else:
            mount=getattr(dn,"registered_source",dn.source)
            with mount(job,asset) as reader:
                answer,steps,prep=iv.evidence_trial(None if opaque else job,reader,transport,token,
                    None if opaque else domain,question,hints,budget)
    except EvidenceChanged as error:
        return dict(row,diagnosis=str(error),matched=len(log.entries))
    name=f"{domain}-{num}.json"
    archived=checked_json(base/"predictions"/name,seal["predictions"][name])
    expect(archived["snapshot"]==asset["snapshot"],"Source seal mismatch")
    checks=dict(all_payloads=len(log.steps)==len(log.entries)==log.attempts,
                steps=same(steps,archived["steps"]),answer=answer==archived["answer"],
                preparation=same(prep,archived["source_preparation"]))
    return dict(row,matched=len(log.entries),identical=all(checks.values()),checks=checks,
                computed_sha256=sha256(answer.encode()).hexdigest())


def verify_kit(args):
    sys.addaudithook(verify.offline)
    direct = args.context is not None
    root,external,receipt=verify.mount(args,adapters=not direct)
    sys.modules.setdefault("numexpr",None)
    sys.modules.setdefault("bottleneck",None)
    if args.export_context:
        expect(not direct,"Separate context and replay processes")
        return export_context(args,receipt)
    product=args.trial.parent.resolve(strict=True)
    study=checked_json(args.integrity,receipt["inspection_sha256"])
    expect(len(study["reads"])==5 and study["kind"]=="five_repeat","Incomplete input")
    measured=study["release"]["wheel_sha256"]
    if receipt.get("offline_replay_only"):
        expect(direct and args.opaque_routing and measured == receipt["measured_wheel_sha256"]
               and measured != receipt["wheel_sha256"], "Prior release required in sealed offline mode")
        product=args.integrity.resolve(strict=True).parent.parent
    else:
        expect(measured == receipt["wheel_sha256"], "Run must belong to this release")
    released=None
    if direct:
        expect(args.opaque_routing and args.context_sha256, "Source seal and opaque mode required")
        sys.addaudithook(archive_guard)
        assets,released=load_context(checked_json(args.context,args.context_sha256),args.assets,receipt)
        tasks=list(released)
        job=args.out.parent
    else:
        from nexus.bench import Job,investigate as iv,dab_native as dn
        from nexus.algorithms import lookup
        spec=lookup("investigate")
        job=Job(spec,(args.assets/spec.project).resolve(strict=True),args.out.parent,None,"evidence",False,0)
        tasks=iv.cases(job.case)
        expect(len(set(tasks))==len(tasks)==54,"Changed task roster")
        domains=dict.fromkeys(d for d,q in tasks)
        assets=dn.supplies(job,domains)
    started=time.monotonic()
    reports=[]
    counts=Counter()
    for snapshot in study["reads"]:
        base=(product/snapshot["folder"]).resolve(strict=True)
        expect(base.parent==product,"Unexpected record path")
        seal=checked_json(base/"seal.json",snapshot["seal_sha256"])
        expect(seal["case"]=="evidence" and seal["live"] and seal["max_calls"]==216
               and seal["result"]["model_requested"]==study["model"]=="deepseek-flash",
               "Changed profile")
        seq=index_calls(base/"calls",seal)
        expect(set(seq)=={f"{d}:{q}" for d,q in tasks},"Different request roster")
        for ds,num in (reversed(tasks) if args.opaque_routing else tasks):
            before=time.monotonic()
            row=replay(job,assets[ds],base,seal,seq,ds,num,opaque=args.opaque_routing,released=released)
            reports.append(dict(row,trial=base.name,seconds=round(time.monotonic()-before,3)))
            counts.update(questions=1,identical=int(row["identical"]),expected=row["requests"],matched=row["matched"])
            if counts["questions"]%18==0 or not row["identical"]:
                print(base.name,ds,num,counts["questions"],counts["identical"],row.get("diagnosis",""),flush=True)
    if direct:
        expect(not any(m.startswith("nexus.bench") for m in sys.modules), "Study code imported in solver")
    for module in ("inquiry","inquiry_sql","analyst","fact_catalog","answer_grain","editorial",
                   "work_evidence","periodic_investment"):
        src=sys.modules.get("nexus.algorithms."+module)
        expect(src and Path(src.__file__).resolve().is_relative_to(root),"Planner not loaded from product: "+module)
    hosts=Counter(e["interface"] or "legacy" for e in reports)
    expect(len(hosts)==1, "Mixed execution interfaces")
    if direct and "nexus.harness.documented.answer" in hosts:
        mod=sys.modules.get("nexus.harness.documented")
        expect(mod and Path(mod.__file__).resolve().is_relative_to(root), "SDK not loaded from product")
    expect(counts["questions"]==270 and counts["expected"]==sum(item["calls"] for item in study["reads"]),
           "Incomplete exchanges")
    return dict(offline=True,new_api_calls=0,new_scores=0,submitted=False,
        purpose="Portable runtime check of sealed exchanges, not new generations",
        opaque_routing=args.opaque_routing,reverse_order=args.opaque_routing,
        measured_wheel_sha256=measured,replay_on_newer_release=receipt.get("offline_replay_only",False),
        interfaces=dict(hosts),
        context_sha256=args.context_sha256,bench_imported=any(m.startswith("nexus.bench") for m in sys.modules),
        unchanged_inputs=["authorized physical data and schema","public question","official hints"],
        python=platform.python_version(),all_equal=counts["identical"]==270,
        seconds=round(time.monotonic()-started,3),totals=dict(counts),details=reports,
        wheel_sha256=receipt["wheel_sha256"],commit=receipt["commit"],
        inspection_sha256=digest(args.integrity),zip_sha256=receipt["zip_sha256"],
        checker_sha256=digest(Path(__file__)),mount_sha256=digest(Path(verify.__file__)),
        dependency_lock=digest(args.deps.parent/"packages-lock.json"))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-context", action="store_true", help="Write only released source metadata.")
    parser.add_argument("--context", type=Path, help="Use isolated, adapter-free planner in a fresh process.")
    parser.add_argument("--context-sha256")
    parser.add_argument("--opaque-routing",action="store_true",
                        help="Reverse task order and withhold job, dataset label and task ID from the planner.")
    for key in ("wheel","trial","assets","verification","integrity","deps","out"):
        parser.add_argument("--"+key,type=Path,required=True)
    p=parser.parse_args()
    if p.out.exists():
        raise FileExistsError(p.out)
    report=verify_kit(p)
    with p.out.open("x",encoding="utf-8") as f:
        json.dump(report,f,ensure_ascii=False,indent=2,allow_nan=False)
    if p.export_context:
        print("source_context",digest(p.out),flush=True)
        raise SystemExit(0)
    print(report["totals"],report["seconds"],flush=True)
    if not report["all_equal"]:
        raise SystemExit(1)
