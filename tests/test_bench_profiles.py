"""Protocol and isolation tests use invented fixtures. No published scores or network."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from nexus.algorithms import ALGORITHMS, lookup
from nexus.bench import Job, file_map, read, sha, write
from nexus.bench.__main__ import PROFILES, engine, main, run_job, run_mode, worker_env
from nexus.bench import query, investigate
from nexus.bench.bird_candidates import merge
from nexus.bench.bundle import _bird, _dab, _roster, prepare
from nexus.bench.dab_native import COUNTS, INVENTORY, shape_issue
from nexus.bench.duckdb_repair import quote_aliases
from nexus.bench.elt_sources import load_spec
from nexus.bench.model import wire_hash
from nexus.bench.receipts import verify


def test_list_and_sources(capsys):
    assert set(PROFILES) == {x.key for x in ALGORITHMS}
    assert len({engine(x) for x in ALGORITHMS}) == 8
    assert main(["list"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 8


def test_default_investigation_uses_the_native_source_without_preparing_a_submission(tmp_path, monkeypatch):
    import nexus.bench.__main__ as cli

    observed = []
    monkeypatch.setattr(cli, "run_job", lambda job, stage: observed.append((stage, job.case, job.live)))
    base = ["solve", "investigate", "--assets", str(tmp_path/"assets"), "--out", str(tmp_path/"trial")]
    assert main(base) == 0
    assert main(base + ["--case", "governed@agnews:1"]) == 0
    assert main(base + ["--case", "all"]) == 0
    assert observed == [("solve", "native@agnews:1", False), ("solve", "governed@agnews:1", False),
                        ("solve", "all", False)]
    assert not (tmp_path/"trial").exists()


@pytest.mark.parametrize(("profile", "case", "mode"), [
    ("query", "r47", "frozen_candidates"), ("query", "default", "metered"),
    ("build", "rest", "rest_source_only"), ("build", "rest-stock", "rest_source_only"),
    ("build", "all", "metered"), ("link", "ontology", "ontology_only"),
    ("link", "ontology-upstream", "ontology_only"), ("link", "default", "frozen_predicate_map"),
])
def test_effective_run_mode(tmp_path, profile, case, mode):
    spec = lookup(profile)
    project = tmp_path/"projects"/spec.project
    project.mkdir(parents=True)
    job = Job(spec, project, tmp_path/"run", None, case, mode != "metered", 2)
    assert run_mode(job) == mode
    with pytest.raises(ValueError, match="--live"):
        run_job(job, "solve")
    assert not job.out.exists()


@pytest.mark.parametrize(("left", "right", "documented", "accepted"), [
    (["A_01", "A_1"], ["B_01", "B_1", "B_1"], True, True),
    (["A_1", "C_2"], ["B_1", "B_2"], True, False),
    (["A_1", "A_2"], ["B_1", "B_2"], False, False),
    (["A_1", "A_2"], ["B_1", "B_3"], True, False),
    (["A_1", "A_2"], ["A_1", "A_2"], True, False),
    (["A_1", "A_2", "A_2"], ["B_1", "B_2", "B_2"], True, False),
    (["A_1", "A_2"], ["B_1", "B_2", "B_2 "], True, False),
])
def test_measured_identifier_projection(left, right, documented, accepted):
    import duckdb
    from nexus.bench.dab_evidence import setup
    with duckdb.connect(":memory:") as db:
        catalog = {}
        for table, column, vals in (("store", "local_id", left), ("dest", "other_ref", right)):
            db.execute(f"CREATE TABLE {table} ({column} VARCHAR)")
            db.executemany(f"INSERT INTO {table} VALUES (?)", [(v,) for v in vals])
            catalog[table] = dict(columns={column: "VARCHAR"}, source="local")
        reader = SimpleNamespace(db=db, catalog=catalog, names=set(catalog))
        hints = dict(db_description_withhint="local_id other_ref" if documented else "no link declared")
        with pytest.raises(ValueError, match="locked"):
            setup(None, reader, "new", hints)
        db.execute("SET enable_external_access=false")
        db.execute("SET lock_configuration=true")
        proof = setup(None, reader, "new", hints)
        assert bool(proof["edges"]) is accepted
        if accepted:
            assert proof["edges"][0]["matched"] == 2 and proof["edges"][0]["raw_overlap"] == 0
            assert db.execute("SELECT token_local_id FROM typed_store ORDER BY local_id").fetchall() == [
                ("01",), ("1",)]
            assert "A_01" not in json.dumps(proof) and "B_1" not in json.dumps(proof)
        else:
            assert set(reader.catalog) == {"store", "dest"}
        assert db.execute("SELECT local_id FROM store").fetchall() == [(v,) for v in left]


def test_text_projections_require_a_unique_fact():
    import duckdb
    from nexus.bench.dab_evidence import _text
    with duckdb.connect(":memory:") as db:
        expr = _text({"details", "book_id"})["publication_year"]
        result = db.execute(f"SELECT {expr} FROM (VALUES ('published in 2015'), "
                            "('published in 2015, released in 2016'), ('unknown')) t(details)").fetchall()
        assert result == [(2015,), (None,), (None,)]


def test_governed_track_uses_the_same_roster():
    assert investigate.cases("governed") == investigate.cases("native") == investigate.cases("all")
    assert investigate.cases("governed@agnews:1") == [("agnews", 1)]


def test_worker_credentials(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setenv("NEXUS_MODEL_API_KEY", "unrelated")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    assert "OPENAI_API_KEY" not in worker_env()
    assert "NEXUS_MODEL_API_KEY" not in worker_env(True)
    assert worker_env(True)["OPENAI_API_KEY"] == "dummy"
    assert worker_env(True)["LANGSMITH_TRACING"] == "false"


def test_restricted_entry(tmp_path):
    project = tmp_path/"archive"/"07-dab"
    project.mkdir(parents=True)
    job = Job(lookup("investigate"), project, tmp_path/"fresh", None, "default", False, 1)
    with pytest.raises(ValueError, match="--live"):
        run_job(job, "solve")
    with pytest.raises(ValueError, match="calls"):
        run_job(replace(job, live=True, max_calls=513), "solve")
    with pytest.raises(ValueError, match="outside"):
        run_job(replace(job, live=True, out=project/"new"), "solve")
    with pytest.raises(ValueError, match="--live"):
        run_job(replace(job, spec=lookup("query"), case="r47", live=True), "solve")
    assert not job.out.exists()


@pytest.mark.parametrize("case", ["native", "native@all", "all"])
def test_roster(case):
    tasks = investigate.cases(case)
    assert len(tasks) == len(set(tasks)) == 54
    assert {domain for domain, _ in tasks} == set(COUNTS)
    assert sum(COUNTS.values()) == 29


@pytest.mark.parametrize("case", ["native@a:0", "agnews:1,agnews:1", "yelp:999", "native@agnews:1/../../gold",
                                 "all:1", "native@", "agnews:01"])
def test_bad_rosters(case):
    with pytest.raises(ValueError):
        investigate.cases(case)


def test_dab_local_metadata():
    from contextlib import closing
    with closing(investigate.database()) as db:
        db.execute("CREATE TABLE authorized AS SELECT 68 AS value")
        db.execute("SET enable_external_access=false")
        tool = investigate.Local(db, ["authorized"])
        answer, proof = tool.select("SELECT value FROM authorized")
        assert answer == "68" and "68" not in json.dumps(proof["shape"])
        with pytest.raises(ValueError):
            tool.select("select * from unauthorized")
        with pytest.raises(ValueError):
            tool.select("select * from read_csv('x')")


@pytest.mark.parametrize("question, sql, expected", [
    ("How many events?", "SELECT * FROM t LIMIT 1", "raw_preview_requires_calculation"),
    ("Which are the top 2?", "SELECT name FROM t LIMIT 2", "raw_preview_requires_ranking"),
    ("Which are the top 2?", "SELECT name FROM t ORDER BY n DESC LIMIT 2", None),
    ("How many events?", "SELECT count(*) FROM t LIMIT 1", None),
])
def test_previews(question, sql, expected):
    assert shape_issue(question, sql) == expected


def test_alias_quotes_are_local_only():
    sql = "SELECT at.x, 'at.x' AS note FROM facts AS at /* at.x */"
    fixed = quote_aliases(sql, ["facts"])
    assert fixed == """SELECT "at".x, 'at.x' AS note FROM facts AS "at" /* at.x */"""
    assert quote_aliases(fixed, ["facts"]) is None
    assert quote_aliases(sql, ["other"]) is None
    assert quote_aliases(sql+"; DROP TABLE facts", ["facts"]) is None


def test_large_elt_import_scopes_cache_and_restores_driver(tmp_path, monkeypatch):
    import sys
    from nexus.bench import elt_sources as origin
    folder = tmp_path / "one-catalog"
    folder.mkdir()
    calls = []
    def load(db, scratch, entry):
        # Uncompressed, seekable CSV lets the exact full-sample type inference
        # run on data larger than the memory budget.
        assert scratch / "member.csv" == folder / "raw/member.csv"
        calls.append(entry[2].file_size)
        return "done"
    def connect(path, *, config):
        assert config == dict(threads="1", memory_limit="1GB",
                              temp_directory=str(folder/"spill"), max_temp_directory_size="512MiB")
        calls.append(path)
        return SimpleNamespace(interrupt=lambda: pytest.fail("unexpected guard"))
    def stage(project, task, where, size, **kwargs):
        assert kwargs["preserve_source_csv_lexemes"]
        assert kwargs["preserve_rest_temporal_strings"]
        db = driver.duckdb.connect(str(where/"source_snapshot.duckdb"),
                                   config=dict(threads="2", memory_limit="1GB"))
        return driver.load_table(db, where/"raw", [None, None, SimpleNamespace(file_size=1754*2**20)])
    native = SimpleNamespace(connect=connect, __version__="test")
    driver = SimpleNamespace(stage=stage, load_table=load, duckdb=native, yaml=yaml)
    monkeypatch.setitem(sys.modules, "stage_native_author_v5", driver)
    monkeypatch.setattr(origin, "os", SimpleNamespace(name="nt"))
    volume = SimpleNamespace(free=34*2**30)
    monkeypatch.setattr(origin, "shutil", SimpleNamespace(disk_usage=lambda path: volume))
    assert origin._stage(tmp_path, "one", folder, 2400*2**20) == "done"
    assert calls == [str(folder/"source_snapshot.duckdb"), 1754*2**20]
    volume.free = 29*2**30
    with pytest.raises(ValueError, match="space"):
        origin._stage(tmp_path, "one", folder, 2400*2**20)
    assert driver.duckdb is native and driver.load_table is load and driver.yaml is yaml
    assert len(calls) == 2


def test_readonly_inventory_spill_is_disposable_and_scoped(tmp_path, monkeypatch):
    import sys
    from nexus.bench import elt_sources as origin
    def connect(path, *, read_only, config):
        assert read_only and config["enable_external_access"] == "false"
        assert config["memory_limit"] == "1GB"
        assert config["max_temp_directory_size"] == "512MiB"
        folder = Path(config["temp_directory"])
        assert folder.is_dir() and folder.parent == tmp_path
        return folder
    driver = SimpleNamespace(connect=connect)
    audit = SimpleNamespace(duckdb=driver)
    warehouse = tmp_path/"frozen.duckdb"
    monkeypatch.setitem(sys.modules, "audit_native_elt_ingest", audit)
    monkeypatch.setattr(origin, "os", SimpleNamespace(name="nt"))
    config = dict(enable_external_access="false", memory_limit="1GB")
    with origin.readonly_audit_cache(warehouse, tmp_path):
        cache = audit.duckdb.connect(warehouse, read_only=True, config=config)
        for path, ro, access in [(warehouse, False, "false"), (warehouse, True, "true"),
                                 (tmp_path/"elsewhere", True, "false")]:
            with pytest.raises(ValueError, match="inventory"):
                audit.duckdb.connect(path, read_only=ro, config={"enable_external_access": access})
    assert audit.duckdb is driver and not cache.exists() and "temp_directory" not in config


def test_yaml_prose_preserves_identity():
    text = b"models:\n- name: model\n  description: Read note: name only\n"
    assert load_spec(text)["models"] == [{"name": "model", "description": "Read note: name only"}]
    with pytest.raises(yaml.YAMLError):
        load_spec("models:\n- name: model: unexpected\n")
    with pytest.raises(yaml.YAMLError):
        load_spec("description: foo: bar # trailing comment\n")


def test_bird_batch_fanout(tmp_path, monkeypatch):
    rows = [{"qid": i, "split": "dev"} for i in reversed(range(1534))]
    monkeypatch.setattr(query, "pinned", lambda path, expected: path)
    monkeypatch.setattr(query, "read", lambda path: {"rows": rows})
    parts = [query.tasks("batch-"+str(i), tmp_path) for i in range(1, 7)]
    assert list(map(len, parts)) == [256]*5+[254]
    assert sum(parts, []) == query.tasks("r47", tmp_path) == query.tasks("all", tmp_path)
    with pytest.raises(ValueError):
        query.tasks("1,1", tmp_path)


def test_bird_keeps_numeric_order_and_original_bytes(tmp_path):
    entries = {"10": "select '文'", "2": "two", "1": "one"}
    f = tmp_path/"predict_dev.json"
    query.write_predictions(f, entries)
    assert list(json.loads(f.read_text("ascii"))) == ["1", "2", "10"]
    assert read(f) == entries and f.read_bytes().endswith(b"\n")
    with pytest.raises(FileExistsError):
        query.write_predictions(f, entries)
    with pytest.raises(ValueError):
        query.write_predictions(tmp_path/"second", {"01": "x"})


def test_r47_selection():
    assert merge("x", "new", "x", "new") == "new"
    assert merge("x", "x", "terminal", "x") == "terminal"
    assert merge("x", "new", "x", "speed") == "speed"
    with pytest.raises(ValueError):
        merge("x", "new", "terminal", "new")
    with pytest.raises(ValueError):
        merge("x", "x", "terminal", "speed")


def test_guard_may_only_override_with_evidence():
    one, two = "SELECT x FROM t", "SELECT DISTINCT x FROM t"
    sample = SimpleNamespace(request=lambda *a, **kw: (json.dumps(dict(sql=one, check=two)), "stop"))
    row = dict(question="How many entities?", evidence="", key="dev-3")
    meta = {"tables": {"t": dict(cols=[["x", "INT", True]], fk=[])}}
    db = SimpleNamespace(compile_safe=lambda *a, **kw: True,
                         shape=lambda text, *a, **kw: (("ok", 1), {(1 if text == two else 2,)}))
    best, _ = query._propose(row, meta, sample, db, False)
    assert best == one
    best, attempts = query._propose(row, meta, sample, db, False,
                                    lambda r, old, new, db: (old, {"count_identity": {"n": 1}}))
    assert best == two and attempts[0]["identity_evidence"]["count_identity"]["n"] == 1


def sealed(root, *, key="query", run_id="fixture", case="default", model="deepseek-flash"):
    for folder in ("predictions", "calls", "scoring"):
        (root/folder).mkdir(parents=True, exist_ok=False)
    write(root/"predictions/demo.json", {"demo": 1})
    write(root/"scoring/output.json", {"unit_test": True})
    req = dict(model=model, messages=[])
    write(root/"calls/001-request.json", req)
    write(root/"calls/001-receipt.json", dict(id=run_id, task="dev-0", model=model, returned=model,
          state="ok", payload_sha256=wire_hash(req)))
    data = dict(profile=key, benchmark=lookup(key).benchmark, case=case, engine="abc", python="3.12", submitted=False)
    write(root/"seal.json", dict(**data, live=True, mode="metered", predictions=file_map(root/"predictions"),
          calls_sha256=file_map(root/"calls"), max_calls=1, result=dict(calls=1, missing_receipts=0,
          models_returned=[model], model_requested=model)))
    write(root/"score.json", dict(**data, solver_engine="abc", seal_sha256=sha(root/"seal.json"),
          scores=file_map(root/"scoring"), result={}))
    return root


@pytest.mark.parametrize("target", ["seal.json", "predictions/demo.json", "calls/001-request.json",
                                    "calls/001-receipt.json", "scoring/output.json"])
def test_seals(tmp_path, target):
    root = sealed(tmp_path/"run")
    first = verify(root, "query")
    assert first["verified"] and first["checked_transcripts"]
    with (root/target).open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(ValueError):
        verify(root, "query")


def test_no_trial_reuse(tmp_path):
    a, b = sealed(tmp_path/"x"), sealed(tmp_path/"y")
    with pytest.raises(ValueError, match="Repeated"):
        _roster([a, a], "query")
    with pytest.raises(ValueError, match="reused"):
        _roster([a, b], "query")
    with pytest.raises(ValueError, match="five"):
        prepare("investigate", [sealed(tmp_path/"one", key="investigate")], tmp_path/"dest")
    assert not (tmp_path/"dest").exists()


def test_dab_bundle_requires_originals_and_all_calls(tmp_path):
    # This only exercises the export format. No model or validator runs here.
    runs = []
    for trial in range(5):
        root = tmp_path/str(trial)
        folder = root/"predictions"
        folder.mkdir(parents=True)
        rows, calls = [], {}
        for domain, qid in investigate.cases("all"):
            key = f"{domain}:{qid}"
            identity = f"{trial}-{key}"
            calls[identity] = dict(task=key, payload_sha256="x")
            path = folder/f"{domain}-{qid}.json"
            step = dict(action={"mode": "answer"}, finish="stop", shape={"status": "ok"},
                        proof=dict(result_sha256=sha256(b"fixture").hexdigest()), request_id=identity)
            write(path, dict(dataset=domain, query=qid, run=0, native=True, steps=[step], hints=True,
                tuned=True, snapshot=["x"]*COUNTS[domain], answer="fixture", commit=investigate.COMMIT))
            rows.append(dict(dataset=domain, query=qid, answer="fixture", trace_sha256=sha(path)))
        (folder/"answers.jsonl").write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
        info = dict(commit=investigate.COMMIT, queries=54, hints=True, tuned=True, source_kind="native",
                    inventory_sha256=INVENTORY, max_per_query=2, session_sha256="fixed")
        runs.append((root, dict(result=info, max_calls=108), dict(result=dict(queries=54)), calls))
    docs, proto = _dab(runs)
    assert len(docs["results.json"]) == len(docs["traces.json"]) == proto["trials"] == 270
    assert {r["run"] for r in docs["results.json"]} == set("01234")
    runs[0][1]["result"]["source_kind"] = "projected"
    with pytest.raises(ValueError, match="original"):
        _dab(runs)


def test_dab_selected_step_and_reexecution():
    from nexus.bench.dab_verify import check_selected,selection
    from types import SimpleNamespace
    prep=dict(library={},views={},edges=[],exclusions=[],engine="analyst.plan_and_read",observed_catalog={"a":{}})
    step=dict(action={"sql":"SELECT count(*) FROM a"},shape={"status":"ok"},finish="stop",
              proof={"sql":"SELECT COUNT(*) FROM a","rows":1,"columns":["count"],"shape":{"status":"ok"}},
              selected=True)
    trace=dict(source_preparation=prep,answer="2",steps=[step,dict(shape={"status":"audit_kept"})])
    assert selection(trace)==0
    assert check_selected(SimpleNamespace(select=lambda s:("2",step["proof"])),step,"2")==sha256(b"2").hexdigest()
    with pytest.raises(ValueError):
        check_selected(SimpleNamespace(select=lambda s:("3",step["proof"])),step,"2")
    for broken in [dict(trace,answer=""),dict(trace,steps=[step,step]),
                   dict(trace,steps=[step,dict(shape={"status":"abstained"})])]:
        with pytest.raises(ValueError):
            selection(broken)


def test_bird_bundle_requires_complete_disjoint_dev(tmp_path):
    runs = []
    for start in range(0, 1534, 256):
        root = tmp_path/str(start)
        folder = root/"predictions"
        folder.mkdir(parents=True)
        keys = [str(i) for i in range(start, min(1534, start+256))]
        query.write_predictions(folder/"predict_dev.json", {i: "SELECT x FROM t"+query.SEPARATOR+"test" for i in keys})
        write(folder/"attempts.json", {k: dict(attempts=[{}], db="test") for k in keys})
        runs.append((root, dict(result=dict(ids=keys, split="dev"), max_calls=len(keys)),
                     dict(result=dict(tasks=len(keys))), {i: dict(task="dev-"+i) for i in keys}))
    docs, proto = _bird(runs)
    assert len(docs["predict_dev.json"]) == proto["questions"] == 1534
    with pytest.raises(ValueError, match="1534"):
        _bird(runs[:-1])
    with pytest.raises(ValueError, match="Overlapping"):
        _bird(runs+[runs[0]])
    runs[0][3]["0"]["task"] = "dev-1"
    with pytest.raises(ValueError, match="Detached"):
        _bird(runs)
