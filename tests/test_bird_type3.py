"""Offline tests against the actual extraction, with invented databases and API responses."""
import importlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
import zipfile

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "packaging/bird_type3"


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    target = tmp_path / "pack.zip"
    subprocess.run([sys.executable, str(SOURCE / "build.py"), target], check=True)
    with zipfile.ZipFile(target) as bundle:
        assert set(bundle.namelist()) == {
            "run.py", "database.py", "requirements.txt", "README.md", "LICENSE", "SHA256SUMS",
            "nexus/__init__.py", "nexus/algorithms/__init__.py",
            "nexus/algorithms/schema_retrieval.py", "nexus/algorithms/sql_checks.py",
        }
        bundle.extractall(tmp_path / "standalone")
    monkeypatch.syspath_prepend(str(tmp_path / "standalone"))
    for module in ("database", "run"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    run = importlib.import_module("run")
    name = "novel-store"
    folder = tmp_path / "data" / name
    folder.mkdir(parents=True)
    path = folder / (name + ".sqlite")
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE "Ship log" (id INTEGER PRIMARY KEY, place TEXT, mass REAL)')
        db.executemany('INSERT INTO "Ship log" VALUES (?,?,?)',
                       [(i, "A" * 60 + str(i), i * 2) for i in range(4)])
    args = SimpleNamespace(input=tmp_path / "test.json", tables=None,
                           databases=folder.parent, output=tmp_path / "out", samples=False,
                           model="deepseek-flash", workers=1, split="test", limit=None, preflight=False)
    rows = [dict(question=f"What is the total mass as of trip {i}?", db_id=name,
                 evidence=None, question_id=55-i, private_note="LEAK_MARKER") for i in range(12)]
    rows[1]["SQL"] = "LEAK_MARKER"
    args.input.write_text(json.dumps(rows))
    yield run, args, path
    for module in ("database", "run"):
        sys.modules.pop(module, None)


SQL = 'SELECT SUM(mass) FROM "Ship log"'


def response(sql=SQL, alt=SQL):
    return httpx.Response(200, json=dict(
        choices=[dict(message=dict(content=json.dumps(dict(sql=sql, check=alt))), finish_reason="stop")],
        usage={"prompt_tokens": 80, "completion_tokens": 10}, model="mock"))


def mock(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_held_out_resume_and_order(fixture):
    run, args, db = fixture
    calls = []
    def reply(req):
        assert str(req.url) == "https://api.deepseek.com/chat/completions"
        assert b"LEAK_MARKER" not in req.content and b"AAAAA" not in req.content
        payload = json.loads(req.content)
        task = json.loads(payload["messages"][1]["content"])
        assert set(task) == {"schema", "question", "evidence"}
        calls.append(task["question"])
        return response()

    before = db.read_bytes()
    with mock(reply) as client:
        args.limit = 2
        assert run.process(args, client) == 0
        assert not (args.output / "predict_test.json").exists()
        args.limit = None
        assert run.process(args, client) == run.process(args, client) == 0
        assert len(set(calls)) == len(calls) == 12
        result = json.loads((args.output / "predict_test.json").read_text())
        assert list(result) == list(map(str, range(12)))
        assert all(v == SQL + run.SEPARATOR + db.stem for v in result.values())
        assert json.loads((args.output / "summary.json").read_text())["prompt_tokens"] == 960
        assert before == db.read_bytes()
        args.samples = True
        with pytest.raises(ValueError, match="changed"):
            run.process(args, client)


def test_does_not_use_forbidden_fields(fixture):
    run, args, _ = fixture
    sig = run.prepare(args)[2]
    rows = json.loads(args.input.read_text())
    for row in rows:
        row["SQL"] = "this must never influence a decision"
        row["difficulty"] = "ignored"
    args.input.write_text(json.dumps(rows))
    assert run.prepare(args)[2] == sig
    rows[0]["db_id"] = "../outside"
    args.input.write_text(json.dumps(rows))
    with pytest.raises(ValueError):
        run.prepare(args)


def test_sample_limits_and_retry_without_execution_results(fixture):
    run, args, _ = fixture
    args.samples = True
    args.limit = 1
    calls = []
    def reply(req):
        payload = json.loads(req.content)
        assert "LEAK_MARKER" not in str(payload) and "invented" not in str(payload)
        task = json.loads(payload["messages"][1]["content"])
        samples = task["value_samples"]
        assert 0 < len(samples) <= 12
        assert all(len(vs) <= 2 and all(len(v) <= 48 for v in vs) for _, _, vs in samples)
        calls.append(payload)
        if len(calls) == 1:
            return response("SELECT invented FROM nowhere", "DROP TABLE foo")
        return response()
    with mock(reply) as client:
        assert run.process(args, client) == 0
    assert len(calls) == 2
    task = json.loads((args.output / "tasks/0.json").read_text())
    assert task["sql"] == SQL and task["checks"] == ["invalid", "invalid", "ok", "ok"]


@pytest.mark.parametrize("query", ["DELETE FROM \"Ship log\"", "PRAGMA database_list",
                                   SQL + "; SELECT 1", "SELECT * FROM sqlite_master",
                                   "ATTACH DATABASE 'bad' AS second", "SELECT 42"])
def test_refuses_non_read_or_unscoped_queries(fixture, query):
    run, args, db = fixture
    meta = run.prepare(args)[1][db.stem][1]
    assert run.check(query, meta, db)[0] == "invalid"


def test_service_failure_can_resume(fixture):
    run, args, _ = fixture
    args.limit = 1
    with mock(lambda r: httpx.Response(401, text="DO_NOT_PERSIST")) as client:
        assert run.process(args, client) == 2
    task = args.output / "tasks/0.json"
    assert "DO_NOT_PERSIST" not in task.read_text()
    assert not json.loads(task.read_text())["done"]
    with mock(lambda r: response()) as client:
        assert run.process(args, client) == 0
    assert json.loads(task.read_text())["done"]


def test_all_invalid_stays_in_output(fixture):
    run, args, _ = fixture
    args.input.write_text(json.dumps(json.loads(args.input.read_text())[:1]))
    with mock(lambda r: response("bad", "bad")) as client:
        assert run.process(args, client) == 0
    result = json.loads((args.output / "predict_test.json").read_text())
    assert result == {"0": run.SEPARATOR + "novel-store"}
    assert json.loads((args.output / "summary.json").read_text())["empty"] == 1


def test_reconsiders_disagreement_without_reference(fixture):
    run, args, path = fixture
    meta = run.prepare(args)[1][path.stem][1]
    other = 'SELECT COUNT(*) FROM "Ship log"'
    remaining = iter([response(other, SQL), response(SQL, SQL)])
    calls = []
    with mock(lambda r: next(remaining)) as client:
        answer, statuses, votes = run.predict(client, args.model, {}, meta, path, calls)
    assert answer == SQL and votes == 3 and statuses == ["ok"] * 4
    assert len(calls) == 2


def test_transient_retry_accounting(fixture, monkeypatch):
    run, args, _ = fixture
    args.limit = 1
    monkeypatch.setattr(run.time, "sleep", lambda seconds: None)
    pending = iter([httpx.Response(429), response()])
    with mock(lambda r: next(pending)) as client:
        assert run.process(args, client) == 0
    summary = json.loads((args.output / "summary.json").read_text())
    assert summary["requests"] == 2 and summary["unmetered"] == 1


def test_cli_preflight_from_clean_extraction(fixture, tmp_path):
    run, args, _ = fixture
    tables = tmp_path / "test_tables.json"
    tables.write_text(json.dumps([dict(db_id="novel-store", table_names_original=["Ship log"],
                                      column_names_original=[[-1, "*"], [0, "id"]],
                                      primary_keys=[1], foreign_keys=[])]))
    subprocess.run([sys.executable, str(Path(run.__file__).resolve()), "--input", str(args.input),
                    "--databases", str(args.databases), "--output", str(args.output),
                    "--tables", str(tables), "--split", "test", "--preflight"],
                   env={}, cwd=tmp_path, check=True)
    manifest = json.loads((args.output / "run.json").read_text())
    assert manifest["questions"] == 12
    assert not (args.output / "tasks").exists()


def test_separate_dev_audit_counts_failures_and_order(fixture, tmp_path):
    run, args, db = fixture
    dev = tmp_path / "dev.json"
    predictions = tmp_path / "predictions.json"
    report = tmp_path / "audit.json"
    dev.write_text(json.dumps([dict(question_id=i, db_id=db.stem, SQL=SQL) for i in range(3)]))
    values = [SQL, "", 'SELECT COUNT(*) FROM "Ship log"']
    data = {str(i): text + run.SEPARATOR + db.stem for i, text in enumerate(values)}
    predictions.write_text(json.dumps(data))
    command = [sys.executable, str(ROOT / "tools/bird_dev_ex.py"), "--dev", str(dev),
               "--predictions", str(predictions), "--databases", str(args.databases),
               "--report", str(report), "--workers", "1"]
    subprocess.run(command, check=True)
    assert json.loads(report.read_text())["counts"] == {"match": 1, "missing": 1, "mismatch": 1}
    predictions.write_text(json.dumps(dict(reversed(data.items()))))
    failure = subprocess.run(command, capture_output=True)
    assert failure.returncode and b"misordered" in failure.stderr
