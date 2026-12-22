import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .contracts import Snapshot


def canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Conflict(Exception):
    pass


class IntegrityError(Exception):
    pass


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.blobs = path.with_name(path.name + ".files")
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, idem TEXT, request_hash TEXT NOT NULL,
                    revision INTEGER NOT NULL, document TEXT NOT NULL, UNIQUE(owner, idem)
                );
                CREATE TABLE IF NOT EXISTS snapshots (hash TEXT PRIMARY KEY, document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audits (
                    seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL, document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS audits_by_run ON audits(run_id);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def create(self, owner: str, idem: str | None, request: dict) -> tuple[dict, bool]:
        request_hash = digest(request)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT request_hash, document FROM runs WHERE owner = ? AND idem = ?", (owner, idem)
            ).fetchone()
            if row:
                if row[0] != request_hash:
                    raise Conflict("该幂等键已绑定不同的请求。")
                return json.loads(row[1]), False
            run = {
                "id": str(uuid4()), "owner": owner, "request": request, "revision": 0,
                "state": "collecting", "created_at": now(), "events": [],
            }
            db.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, 0, ?)",
                (run["id"], owner, idem, request_hash, canonical(run)),
            )
            return run, True

    def save(self, run: dict, audit: dict | None = None, *, prepare=None) -> dict:
        revision = run["revision"]
        updated = {**run, "revision": revision + 1}
        with self.connect() as db:
            if prepare is not None:
                db.execute("BEGIN IMMEDIATE")
                prepare(updated, db)
            count = db.execute(
                "UPDATE runs SET revision = ?, document = ? WHERE id = ? AND revision = ?",
                (updated["revision"], canonical(updated), run["id"], revision),
            ).rowcount
            if count != 1:
                raise Conflict("运行状态已变化，请重新读取后提交。")
            if audit is not None:
                self.audit(run["id"], audit, db)
        return updated

    def fork(self, previous: dict, successor: dict, audit: dict, *, prepare) -> dict:
        """Publish a replacement and close the older draft in the same transaction."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            archived = {**previous, "successor_id": successor["id"], "revision": previous["revision"] + 1}
            if previous["state"] != "released":
                archived.update(state="superseded", prior_state=previous["state"])
            count = db.execute(
                "UPDATE runs SET revision = ?, document = ? WHERE id = ? AND revision = ? AND "
                "json_extract(document, '$.successor_id') IS NULL",
                (archived["revision"], canonical(archived), previous["id"], previous["revision"]),
            ).rowcount
            if count != 1:
                raise Conflict("当前修订已变化，请打开最新的修订。")
            prepare(successor, db)
            db.execute("INSERT INTO runs VALUES (?, ?, NULL, ?, ?, ?)",
                       (successor["id"], successor["owner"], digest(successor["request"]),
                        successor["revision"], canonical(successor)))
            self.audit(previous["id"], {"actor": audit["actor"], "action": "workflow_revised",
                                       "successor_id": successor["id"]}, db)
            self.audit(successor["id"], audit, db)
        return successor

    def get(self, run_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT document FROM runs WHERE id = ?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def versions(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT document FROM runs WHERE json_type(document, '$.version') = 'object'").fetchall()
        return [json.loads(row[0]) for row in rows]

    def recent(self, owner: str | None, limit: int = 50) -> list[dict]:
        with self.connect() as db:
            if owner is None:
                rows = db.execute("SELECT document FROM runs ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = db.execute("SELECT document FROM runs WHERE owner = ? ORDER BY rowid DESC LIMIT ?",
                                  (owner, limit)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def put_snapshot(self, snapshot: Snapshot) -> str:
        return self.put_snapshot_document(snapshot.model_dump(mode="json"))

    def put_snapshot_document(self, data: dict) -> str:
        document = canonical(data)
        key = hashlib.sha256(document.encode("utf-8")).hexdigest()
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO snapshots VALUES (?, ?)", (key, document))
        return key

    def snapshot(self, key: str) -> Snapshot:
        return Snapshot.model_validate_json(self.snapshot_document(key))

    def snapshot_document(self, key: str) -> str:
        with self.connect() as db:
            row = db.execute("SELECT document FROM snapshots WHERE hash = ?", (key,)).fetchone()
        if not row or hashlib.sha256(row[0].encode("utf-8")).hexdigest() != key:
            raise IntegrityError("输入快照缺失或指纹不一致。")
        return row[0]

    def file_workspace(self) -> TemporaryDirectory:
        self.blobs.mkdir(parents=True, exist_ok=True)
        return TemporaryDirectory(prefix=".stage-", dir=self.blobs)

    def put_file(self, path: Path) -> str:
        key = file_digest(path)
        destination = self.blobs / (key + ".parquet")
        if destination.exists():
            self.file(key)
        else:
            try:
                path.replace(destination)
            except PermissionError:
                if not destination.exists():
                    raise
                self.file(key)
        return key

    def file(self, key: str) -> Path:
        if not re.fullmatch("[0-9a-f]{64}", key):
            raise IntegrityError("文件指纹格式有误。")
        path = self.blobs / (key + ".parquet")
        try:
            fingerprint = file_digest(path)
        except FileNotFoundError:
            raise IntegrityError("冻结文件缺失。") from None
        except OSError:
            raise IntegrityError("当前服务身份无法读取冻结文件。") from None
        if fingerprint != key:
            raise IntegrityError("冻结文件缺失或指纹不一致。")
        return path

    def audit(self, run_id: str, data: dict, db: sqlite3.Connection | None = None) -> None:
        sql = "INSERT INTO audits (run_id, document) VALUES (?, ?)"
        values = (run_id, canonical({"at": now(), **data}))
        if db is not None:
            db.execute(sql, values)
        else:
            with self.connect() as connection:
                connection.execute(sql, values)

    def audits(self, run_id: str) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT document FROM audits WHERE run_id = ? ORDER BY seq", (run_id,)).fetchall()
        return [json.loads(row[0]) for row in rows]
