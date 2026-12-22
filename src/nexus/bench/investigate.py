"""DataAgentBench. SQL and data stay in a new in-memory session per question."""
from contextlib import closing
import json
from pathlib import Path
import re
import sys
from threading import Timer

from . import pinned, protect_solver, read, require, sha, write
from .dab_sources import COMMIT, EXTRA, ROSTER, hints, install_views, original, prepare_views
from .model import Metered, ModelIssue
from .query_engine import checked_select, quote

DOMAINS = {
    "PANCANCER_ATLAS": "c5a369df9eee814faeb813f4f20c53b593943b3b9c4d990f634da349e868945b",
    "agnews": "34783562be2eb7ac14ab7c84125b962bebbbf579bcf46c4b10cf979e71eb0840",
    "yelp": "02f7fd33998bb8d4e8714faf9ee772fd0691da0b85c13211daf4876a894196f9",
    "crmarenapro": "0260b67e7ad7633bb298c61344c0b63937781be3739b5612632d9edb0aa2b0b3",
}
LOCKS = {
    "agnews": "1a72c98e7d8fdb6298261a4037d7a165fba9badd243c7b7214f24aec58ca3593",
    "metadata": "e05d07f58af5fd0c74bb87c7222234d93ebd6cc5025a37a77e65e5c00d8624a1",
}


def manifest(job, dataset):
    require(dataset in ROSTER, "Unknown DAB domain")
    if dataset in EXTRA:
        location, digest = EXTRA[dataset]
        base = job.project.parents[2]/location
    else:
        tag = dataset if dataset == "agnews" else "metadata"
        base = job.project/"data/local-official-batch-f13e2708"/("dab-f13e2708-" + tag)
        digest = LOCKS[tag]
    lock = read(pinned(base/"manifest.json", digest))
    require(lock["commit"] == COMMIT, "Unexpected DAB commit")
    return base, {f["file"]: f["sha256"] for f in lock["files"]}


def cases(case):
    if case in {"native", "governed", "evidence"}:
        case = "all"
    elif case.startswith(("native@", "governed@", "evidence@")):
        case = case.split("@", 1)[1]
    if case == "all":
        return [(d, i) for d, count in ROSTER.items() for i in range(1, count+1)]
    items = ["agnews:1"] if case == "default" else case.split(",")
    require(len(set(items)) == len(items), "Cannot reuse trial state")
    for key in items:
        require(re.fullmatch(r"[A-Za-z0-9_]+:[1-9][0-9]?", key)
                and int(key.split(":")[1]) <= ROSTER.get(key.split(":")[0], 0),
                "Choose a supported dataset:query number")
    return [(item.split(":")[0], int(item.split(":")[1])) for item in items]


def inputs(job, dataset, number):
    root, hashes = manifest(job, dataset)
    def allowed(name):
        relative = f"solving/query_{dataset}/{name}"
        require(relative in hashes, "No public task at this commit")
        return pinned(root/relative, hashes[relative])
    question = read(allowed(f"query{number}/query.json"))
    hint_text = hints(job, dataset)
    if dataset not in EXTRA:
        require(hint_text == allowed("db_description_withhint.txt").read_text(encoding="utf-8"),
                "Unexpected hint revision")
    require(isinstance(question, str), "Expected the released DAB question")
    return question, dict(db_description=allowed("db_description.txt").read_text(encoding="utf-8"),
                          db_description_withhint=hint_text)


def materials(job, dataset):
    if dataset not in DOMAINS:
        return prepare_views(job, dataset)
    folder = job.project/"data/full-official-native-f13e2708-v1"/dataset
    spec = read(pinned(folder/"manifest.json", DOMAINS[dataset]))
    require(spec["official_commit"] == COMMIT and spec["dataset"] == dataset, "Different DAB snapshot")
    raw = job.project/"data/local-official-batch-f13e2708/raw"/("query_"+dataset)/"query_dataset"
    if dataset == "PANCANCER_ATLAS":
        raw = original(job, dataset)
    files = {}
    for name, digest in spec["source_sha256"].items():
        path, = raw.rglob(name)
        files[name] = pinned(path, digest)
    for name, details in spec["material"].items():
        pinned(folder/name, details["sha256"])
    return dict(native=(folder, spec, files), snapshot=[DOMAINS[dataset]])


def columns(fields, crm):
    parts = []
    for col, kind in fields.items():
        q = quote(col)
        if crm and kind in {"VARCHAR", "TEXT"}:
            expr = f"ltrim(trim({q}), '#')" if col.casefold().endswith("id") else f"trim({q})"
            parts.append(expr + " AS " + q)
        else:
            parts.append(q)
    return ",".join(parts)


def install(db, bundle):
    """Reproduce LocalFacts.install without importing other trial runners."""
    if "native" not in bundle:
        return install_views(db, bundle)
    folder, spec, files = bundle["native"]
    import pyarrow.feather as feather
    crm = spec["dataset"] == "crmarenapro"
    for i, (name, tables) in enumerate(spec["raw_attached"].items()):
        path = str(files[name]).replace("'", "''")
        db.execute(f"ATTACH '{path}' AS source_{i} (READ_ONLY)")
        for table, fields in tables.items():
            q = quote(table)
            db.execute(f"CREATE TEMP VIEW {q} AS SELECT {columns(fields, crm)} FROM source_{i}.main.{q}")
    for name in spec["material"]:
        table = Path(name).stem
        data = feather.read_table(folder/name)
        if crm:
            db.register("raw_export", data)
            fields = spec["catalog"][table]["columns"]
            db.execute(f"CREATE TEMP TABLE {quote(table)} AS SELECT {columns(fields, crm)} FROM raw_export")
            db.unregister("raw_export")
        else:
            db.register(table, data)
    if spec["dataset"] == "yelp":
        for key in ("review", "tip"):
            db.execute(f"CREATE TEMP VIEW {key}_keys AS SELECT *, CASE WHEN starts_with(business_ref,'businessref_')"
                       f" THEN substr(business_ref,13) END AS business_key FROM {key}")
    db.execute("SET enable_external_access=false")
    db.execute("SET lock_configuration=true")
    for table, item in spec["catalog"].items():
        names = [x[0] for x in db.execute("SELECT * FROM "+quote(table)+" LIMIT 0").description]
        require(set(names) == set(item["columns"]), "DAB projection schema mismatch")
    return spec["catalog"]


def database():
    import duckdb
    return duckdb.connect(":memory:", config={"memory_limit": "320MB", "threads": "2",
                         "max_temp_directory_size": "0B",
                         "autoload_known_extensions": "false", "autoinstall_known_extensions": "false"})


class Local:
    def __init__(self, db, names):
        self.db, self.names = db, names

    def select(self, sql):
        tables = checked_select(sql, "duckdb", self.names)
        timer = Timer(10.0, self.db.interrupt)
        timer.start()
        try:
            result = self.db.execute(sql)
            cols = len(result.description)
            rows = result.fetchmany(201)
        finally:
            timer.cancel()
            timer.join()
        text = "\n".join(", ".join("" if v is None else str(v) for v in row) for row in rows)
        status = "empty" if not text.strip() else "ok"
        if len(rows) > 200 or len(text.encode()) > 16000:
            status = "oversize"
        shape = dict(status=status, rows=len(rows), column_count=cols)
        return text if status == "ok" else "", dict(shape=shape, sql=sql, tables=tables)


def trial(session, client, key, question, hints, schema, budget, *, native=False):
    import duckdb
    from sqlglot.errors import SqlglotError
    from adaptive_dab_session import INSTRUCTIONS, parse_call
    messages = [
        {"role": "system", "content": INSTRUCTIONS + '\nReturn exactly one JSON action per turn. '
         'Formats {"mode":"answer","sql":"SELECT ..."}, {"mode":"probe","sql":"SELECT ..."}, '
         '{"mode":"submit","handle":"evidence_1"} or {"mode":"abstain"}. '
         'The live schema probe below lists the only DuckDB tables and columns currently available. '
         'Some views project a subset of the original stores. Use their actual column names and units. '
         'Do not invent missing fields or constants. Return only the requested values, no explanations. '
         'If output formatting is specified, implement it in SQL. Multiple rows render one line per row, '
         'with comma-space separators. Never read files, grader materials or other sessions.'},
        {"role": "user", "content": json.dumps(dict(question=question, official_hints=hints,
         local_projections=schema, remaining_calls=budget), ensure_ascii=False, separators=(",", ":"))}]
    if native:
        from .dab_native import prompt, shape_issue
        messages = prompt(question, hints, schema, budget)
    steps = []
    answer = ""
    for step in range(budget):
        try:
            raw, finish = client.request(messages, task=key, tokens=1350 if native else 1050, structured=True)
        except ModelIssue:
            record = client.entries[-1]
            if record.get("http_status") not in {502, 503, 504}:
                raise
            steps.append(dict(action={}, finish="unavailable", shape={"status": "gateway_failure"},
                              proof={}, request_id=record["id"]))
            break
        action, proof = {}, {}
        try:
            require(finish == "stop", "Incomplete response")
            action, _ = parse_call({"choices": [{"message": {"tool_calls": [
                {"id": "local", "function": {"name": "data_step", "arguments": raw}}]}}]})
            answer, shape, proof = session.run(action, last_call=step == budget-1)
            if answer and native:
                problem = shape_issue(question, proof["sql"])
                if problem:
                    answer = ""
                    shape = dict(shape, status=problem)
        except (ValueError, KeyError, TypeError, SqlglotError, duckdb.Error, RecursionError) as exc:
            shape = {"status": type(exc).__name__}
        steps.append(dict(action=action, finish=finish, shape=shape, proof=proof,
                          request_id=client.entries[-1]["id"]))
        if answer or action.get("mode") == "abstain":
            break
        # No rows, headers from computed relations or error text may leave the local session.
        feedback = {k: shape[k] for k in ("status", "rows", "column_count", "handle") if k in shape}
        feedback.update(remaining_calls=budget-step-1, finish="answer or submit")
        if native and step+2 == budget:
            feedback["last_turn"] = "Use answer or submit. A probe on the last turn cannot deliver a result."
        messages.extend([{"role": "assistant", "content": raw[:2800]},
                         {"role": "user", "content": json.dumps(feedback)}])
    return answer, steps


def evidence_catalog(db, hints):
    from ..algorithms.inquiry import prepare
    return prepare(db, hints["db_description"], hints["db_description_withhint"])


def evidence_trial(job, db, client, key, dataset, question, hints, budget):
    from ..harness.documented import answer

    def request(messages):
        try:
            raw, finish = client.request(messages, task=key, tokens=2400, structured=True)
        except ModelIssue:
            # A malformed upstream request fails the affected question. Never
            # drop the whole trial after seeing which predictions it contains.
            if not client.entries or client.entries[-1].get("http_status") not in {400,502,503,504}:
                raise
            raw, finish = "", ("temporary_failure" if client.entries[-1].get("transport_interrupted")
                               else "unavailable")
        return raw, finish, client.entries[-1]["id"]

    return answer(db.db, db.relations, question, request, notes=db.notes,
                  description=hints["db_description"], guidance=hints["db_description_withhint"],
                  attempts=budget, seconds=38, max_rows=db.max_rows, max_chars=db.max_chars)


def solve(job):
    protect_solver("/scoring/", "/validate.py", "/ground_truth", "/other_trials/", "/gold/")
    directory = job.delivery/"nexus-dab-adaptive-20261203"
    pin = pinned(directory/"adaptive_dab_session.py",
                 "6a323a444791213d719f6c8132eb4cbe8f3fbbf45fb45f1b4fe2775584db3524")
    sys.path.insert(0, str(directory))
    from adaptive_dab_session import Session
    batch = cases(job.case)
    problems = [inputs(job, d, i) for d, i in batch]
    governed = job.case == "governed" or job.case.startswith("governed@")
    evidence = job.case == "evidence" or job.case.startswith("evidence@")
    native = evidence or governed or job.case == "native" or job.case.startswith("native@")
    domains = dict.fromkeys(x for x, _ in batch)
    budget = min(4 if evidence else 3 if native else 2, job.max_calls//len(batch))
    require(budget, "Reserve at least one call per query")
    if native:
        from . import dab_native
        assets = dab_native.supplies(job, domains)
    else:
        assets = {d: materials(job, d) for d in domains}
    client = Metered(job)
    outputs = []
    consecutive_errors = 0
    for (dataset, number), (question, hints) in zip(batch, problems):
        key = f"{dataset}:{number}"
        preparation = None
        if native:
            mount = dab_native.registered_source if evidence else dab_native.source
            with mount(job, assets[dataset]) as db:
                if evidence:
                    answer, steps, preparation = evidence_trial(job, db, client, key, dataset, question, hints, budget)
                else:
                    if governed:
                        from .dab_evidence import setup
                        preparation = setup(job, db, dataset, hints)
                    schema = dab_native.schema_of(db)
                    answer, steps = trial(Session(dab_native.Read(db)), client, key, question, hints, schema,
                                          budget, native=True)
        else:
            with closing(database()) as db:
                schema = install(db, assets[dataset])
                require(db.execute("SELECT current_setting('enable_external_access')").fetchone() == (False,),
                        "External access must be disabled")
                answer, steps = trial(Session(Local(db, schema)), client, key, question, hints, schema, budget)
        trace = job.pred/f"{dataset}-{number}.json"
        write(trace, dict(dataset=dataset, query=number, run=0, commit=COMMIT, hints=True, tuned=True,
                          snapshot=assets[dataset]["snapshot"], native=native, answer=answer, steps=steps,
                          source_preparation=preparation))
        outputs.append(dict(dataset=dataset, query=number, run=0, answer=answer, trace_sha256=sha(trace)))
        print(key, steps[-1]["shape"]["status"], flush=True)
        consecutive_errors = consecutive_errors+1 if steps[-1]["shape"]["status"] == "gateway_failure" else 0
        require(consecutive_errors < 3, "Three consecutive gateway errors. Partial traces retained.")
    with (job.pred/"answers.jsonl").open("x", encoding="utf-8") as stream:
        for row in outputs:
            stream.write(json.dumps(row, ensure_ascii=False)+"\n")
    return dict(**client.summary(), queries=len(batch), answers=sum(bool(x["answer"]) for x in outputs),
                session_sha256=sha(pin), max_per_query=budget, hints=True, tuned=True, commit=COMMIT,
                source_kind="native" if native else "projected",
                source_preparation="evidence" if evidence else "measured" if governed else "none",
                execution_interface="nexus.harness.documented.answer" if evidence else "legacy",
                inventory_sha256=dab_native.INVENTORY if native else None,
                protocol="one independent trial per query; separate locked sessions; no cell egress")


def grade(job, seal):
    pinned(job.delivery/"score_attached_dab.py",
           "f689959346c44bfcb2319e4dee8aec7369984b326834a69d49a0d0af1c380f78")
    sys.path.insert(0, str(job.delivery))
    from score_attached_dab import grade_in_root
    common, _ = manifest(job, "agnews")
    batch = cases(job.case)
    answers = [json.loads(row) for row in (job.pred/"answers.jsonl").read_text(encoding="utf-8").splitlines()]
    require([(r["dataset"], r["query"]) for r in answers] == batch, "Unexpected question roster")
    domains = {}
    rows = []
    for (d, i), answer in zip(batch, answers):
        trace = read(pinned(job.pred/f"{d}-{i}.json", answer["trace_sha256"]))
        require(trace["answer"] == answer["answer"] and trace["steps"], "Untraced answer")
        root, hashes = manifest(job, d)
        rel = f"scoring/query_{d}/query{i}/validate.py"
        pinned(root/rel, hashes[rel])
        data = dict(answer, commit=COMMIT, grader_path=str(root/rel), grader_sha256=hashes[rel])
        row = grade_in_root(data, root, root if d in EXTRA else common)
        rows.append(row)
        domains.setdefault(d, []).append(int(row["pass"]))
    write(job.score/"verdicts.json", rows)
    return dict(queries=len(rows), passes=sum(x["pass"] for x in rows),
                domains={d: dict(correct=sum(v), queries=len(v)) for d, v in domains.items()},
                stratified_pass_at_1=sum(sum(v)/len(v) for v in domains.values())/len(domains),
                trials_per_query=1, full_leaderboard_run=False)
