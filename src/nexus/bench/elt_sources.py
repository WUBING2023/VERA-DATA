"""Read the author ELT v5 archives one task at a time, without changing the research assets."""
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

from . import pinned, read, require, sha, source_hash

RELEASE = "3b068d5f15f64541d05fbc33a817e4b08c6bf173"
TREE = "041ea2842e5e9ffdb1d273bfc5d54dd6701296a495a2199a0fb78301bff11cd8"
INVENTORY = "e75229ebdb4920a1450b80edfec0f0081b3e985ecc82956ea7ecb318c08b09a3"
ARCHIVE = "8ac9525f6e1451eb9a5583d8386968681c85568f5b57a97052bd513faabcb990"


def load_spec(raw):
    """A colon inside an unquoted plain description must be preserved as literal prose."""
    import yaml
    try:
        return yaml.safe_load(raw)
    except yaml.scanner.ScannerError as error:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        lines = text.splitlines()
        line = error.problem_mark.line
        match = re.fullmatch(r"(\s*description:\s+)([^'\x22>|].*:\s+.*)", lines[line])
        if not match or " #" in match[2]:
            raise
        lines[line] = match[1] + json.dumps(match[2], ensure_ascii=False)
        return yaml.safe_load("\n".join(lines))


def index(project, *, verify_archive=False):
    """Use the public schema catalogue as the denominator. Never inspect the judge."""
    import stage_native_author_v5 as stage
    raw = project/"official-openhands-v5/input"
    folder = raw/"author-v5-questions/elt-bench"
    archives = raw/"source-archives"
    specs = sorted((folder/"snowflake").glob("*/data_model.yaml"))
    schemas = sorted((folder/"schemas").glob("*/*.csv"))
    require(len(specs) == 100 and len(schemas) == 835 and source_hash(specs + schemas, folder) == TREE,
            "Public model or source definitions changed")
    inv = read(pinned(archives/"data_db.expected-table-inventory-v1.json", INVENTORY))
    pinned(raw/"author-rest-source/setup/elt_snowflake.yaml",
           "3dfbd447f8d1d477af484118e66c08991dd026a760aed98784fcec728462ae42")
    db = project/stage.DATABASE_MIRROR
    require(stage.SOURCE_COMMIT == RELEASE and inv["archive_sha256"] == ARCHIVE
            and db.stat().st_size == inv["archive_bytes"], "Unexpected ELT release")
    if verify_archive:
        pinned(db, ARCHIVE)
    api = pinned(archives/"data_api.zip", "bee1e91bd4ec5f6dc6d97abf3a618881ab7b33c5cadcfc3edf51ba4eec2ce4fc")
    flat = pinned(archives/"standalone-snowflake-v5.zip",
                  "a81a1336989ae8e99f3038a234a500042da8643e656f3c789cc79d13b440b671")
    result = {}
    with ZipFile(db) as dbzip, ZipFile(api) as apizip, ZipFile(flat) as flatzip:
        for spec in specs:
            name = spec.parent.name
            models = [item["name"] for item in load_spec(spec.read_bytes())["models"]]
            require(re.fullmatch(r"[a-z0-9_]+", name) and all(re.fullmatch(r"[a-zA-Z_]\w*", m) for m in models)
                    and models and len(set(models)) == len(models), "Unsafe or duplicate ELT model")
            plan = stage.source_plan(name, dbzip, apizip, flatzip, inv)
            require(plan and set(plan) == {p.stem.casefold() for p in schemas if p.parent.name == name},
                    "ELT source roster changed")
            result[name] = dict(models=models, bytes=sum(row[2].file_size for row in plan.values()), tables=len(plan))
    require(sum(len(row["models"]) for row in result.values()) == 202, "Incomplete v5 release")
    return result


@contextmanager
def _space_guard(db,folder):
    from threading import Thread,Event
    done,stop=Event(),Event()
    def check():
        maximum=0
        while not done.wait(.25):
            try:
                amount=sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
                maximum=max(maximum,amount)
                if amount>2950*2**20 or shutil.disk_usage(folder).free < 30.5*2**30:
                    stop.set()
            except FileNotFoundError:
                continue
            if stop.is_set():
                db.interrupt()
        print("ELT measured staging peak bytes",maximum,flush=True)
    watcher=Thread(target=check,daemon=True)
    watcher.start()
    try:
        yield
        require(not stop.is_set(),"Staging reached the host reserve")
    finally:
        done.set()
        watcher.join()


def _stage(project, task, folder, size):
    import stage_native_author_v5 as source
    # This function is only used inside a single-purpose child worker. The staging module
    # reads the original document and hashes it. The judge runs separately and unchanged.
    parser = source.yaml
    driver = source.duckdb
    original_load=source.load_table
    try:
        source.yaml = SimpleNamespace(safe_load=load_spec)
        # DuckDB 1.5.0 can pick an invalid UNC path (double backslash + .tmp)
        # on Windows. Only the trusted archive loader needs access to file IO.
        # Its temporary cache stays inside the disposable staging directory.
        # Do not change the database driver of the solver or of the grader.
        if os.name == "nt":
            def stage_connect(database, *, config):
                require(Path(database).resolve() == (folder/"source_snapshot.duckdb").resolve(),
                        "Unexpected ELT staging target")
                options = {**config, "temp_directory": str(folder/"spill"),
                           "max_temp_directory_size": "512MiB"}
                if size > 2**31:
                    options["threads"] = "1"
                return driver.connect(database, config=options)
            source.duckdb = SimpleNamespace(connect=stage_connect, __version__=driver.__version__)
            if size>2**31:
                require(shutil.disk_usage(folder.parent).free>=33.25*2**30,
                        "Need space for a guarded large-table import")
                def guarded_load(db,scratch,entry,*args,**kwargs):
                    # Keep CSVs seekable: sample_size=-1 on a gzip input makes the
                    # reader hold the full decompressed table during type inference.
                    require(entry[2].file_size <= 1800 * 2**20, "Unexpected large v5 member")
                    with _space_guard(db,folder):
                        return original_load(db,scratch,entry,*args,**kwargs)
                source.load_table=guarded_load
        return source.stage(project, task, folder, size, sql_timezone="UTC",
                            preserve_rest_temporal_strings=True, preserve_source_csv_lexemes=True,
                            align_published_source_names=True)
    finally:
        source.load_table=original_load
        source.yaml = parser
        source.duckdb = driver


@contextmanager
def readonly_audit_cache(warehouse, parent):
    """Set the spill *location* of the source inventory pass in its grade-only worker.

    On Windows a UNC default temp directory can fail on COUNT(DISTINCT ...).
    Do not change the query, the read-only policy, the memory limit, the
    evaluator, or database connections used by the model.
    """
    if os.name != "nt":
        yield
        return
    import audit_native_elt_ingest as inventory
    driver = inventory.duckdb
    with TemporaryDirectory(dir=parent, prefix="inventory-cache-") as cache:
        def connect(path, *, read_only, config):
            require(read_only is True and config.get("enable_external_access") == "false"
                    and Path(path).resolve() == Path(warehouse).resolve(),
                    "Unexpected inventory connection")
            return driver.connect(path, read_only=True, config={
                **config, "temp_directory": cache, "max_temp_directory_size": "512MiB"})
        try:
            inventory.duckdb = SimpleNamespace(connect=connect)
            yield
        finally:
            inventory.duckdb = driver


def fingerprint(folder, manifest):
    files = [folder/name/item for name in manifest["models"] for item in ("visible.json", "source-relations.json")]
    return dict(sources={k: v["sha256"] for k, v in manifest["sources"].items()},
                rows=manifest["source_rows"], contract=manifest["model_yaml_sha256"],
                public_plan=source_hash(files, folder))


def check_space(base, volume):
    need = 4*volume + 128*2**20
    # Keep a larger reserve for big imports. Small examples can run on a partially filled disk.
    reserve = (20 if need >= 2**30 else 1)*2**30
    require(shutil.disk_usage(base).free > need + reserve, "Insufficient space for this source. Use a roomier volume.")


@contextmanager
def workspace(job, root, selected, release, task):
    """Retain source digests, not additional raw copies. Rebuild only absent warehouses."""
    frozen = root/task
    present = (frozen/"source-manifest.json").is_file()
    if not present:
        size = release[task]["bytes"]
        check_space(job.out, size)
    ctx = nullcontext() if present else TemporaryDirectory(dir=job.out, prefix="elt-stage-")
    with ctx as temp:
        path = frozen if present else Path(temp)/task
        doc = read(path/"source-manifest.json") if present else _stage(job.project, task, path, size)
        require(doc["models"] == selected[task] and doc["task"] == task and doc["author_commit"] == RELEASE,
                "ELT batch identity changed")
        pinned(path/"source_snapshot.duckdb", doc["source_warehouse_sha256"])
        yield path, fingerprint(path, doc)
