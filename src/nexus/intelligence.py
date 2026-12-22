"""Versioned, organization-scoped data knowledge and dependency tracking."""

import json
import re
import sqlite3
from collections import deque
from collections.abc import Mapping, Sequence
from contextlib import contextmanager, nullcontext
from pathlib import Path

from .store import Conflict, canonical, digest, now


ASSET_KINDS = frozenset({"semantic", "variable", "group", "mapping", "relationship", "quality", "standard", "plan", "dataset"})
FINGERPRINT = re.compile(r"[a-f0-9]{64}")

DDL = """
CREATE TABLE IF NOT EXISTS nexus_catalog_schema (
    organization TEXT NOT NULL, source TEXT NOT NULL, version INTEGER NOT NULL,
    fingerprint TEXT NOT NULL, document TEXT NOT NULL,
    PRIMARY KEY (organization, source, version)
);
CREATE TABLE IF NOT EXISTS nexus_catalog_observation (
    organization TEXT NOT NULL, source TEXT NOT NULL, batch INTEGER NOT NULL,
    version INTEGER NOT NULL, snapshot TEXT, observed_at TEXT NOT NULL,
    PRIMARY KEY (organization, source, batch),
    FOREIGN KEY (organization, source, version)
        REFERENCES nexus_catalog_schema (organization, source, version)
);
CREATE TABLE IF NOT EXISTS nexus_catalog_asset (
    organization TEXT NOT NULL, asset_key TEXT NOT NULL, version INTEGER NOT NULL,
    kind TEXT NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active', 'stale', 'superseded')),
    created_at TEXT NOT NULL, invalidated_at TEXT, invalidation_reason TEXT,
    PRIMARY KEY (organization, asset_key, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS nexus_catalog_asset_active
    ON nexus_catalog_asset (organization, asset_key) WHERE status = 'active';
CREATE TABLE IF NOT EXISTS nexus_catalog_source_dependency (
    organization TEXT NOT NULL, asset_key TEXT NOT NULL, version INTEGER NOT NULL,
    source TEXT NOT NULL, fields TEXT NOT NULL, fingerprint TEXT NOT NULL,
    observed_version INTEGER NOT NULL,
    PRIMARY KEY (organization, asset_key, version, source),
    FOREIGN KEY (organization, asset_key, version)
        REFERENCES nexus_catalog_asset (organization, asset_key, version),
    FOREIGN KEY (organization, source, observed_version)
        REFERENCES nexus_catalog_schema (organization, source, version)
);
CREATE INDEX IF NOT EXISTS nexus_catalog_source_ref
    ON nexus_catalog_source_dependency (organization, source);
CREATE TABLE IF NOT EXISTS nexus_catalog_asset_dependency (
    organization TEXT NOT NULL, asset_key TEXT NOT NULL, version INTEGER NOT NULL,
    upstream_key TEXT NOT NULL, upstream_version INTEGER NOT NULL,
    PRIMARY KEY (organization, asset_key, version, upstream_key),
    FOREIGN KEY (organization, asset_key, version)
        REFERENCES nexus_catalog_asset (organization, asset_key, version),
    FOREIGN KEY (organization, upstream_key, upstream_version)
        REFERENCES nexus_catalog_asset (organization, asset_key, version)
);
CREATE INDEX IF NOT EXISTS nexus_catalog_upstream_ref
    ON nexus_catalog_asset_dependency (organization, upstream_key, upstream_version);
CREATE TABLE IF NOT EXISTS nexus_catalog_proof (
    seq INTEGER PRIMARY KEY, organization TEXT NOT NULL, asset_key TEXT NOT NULL,
    version INTEGER NOT NULL, basis TEXT NOT NULL, fingerprint TEXT NOT NULL,
    document TEXT NOT NULL, verified_at TEXT NOT NULL,
    UNIQUE (organization, asset_key, version, fingerprint),
    FOREIGN KEY (organization, asset_key, version)
        REFERENCES nexus_catalog_asset (organization, asset_key, version)
);
"""


def identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 300:
        raise ValueError(f"Invalid {label}.")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"Invalid {label}.")
    return value


def schema_changes(previous: dict, current: dict) -> list[dict]:
    before, after = previous["fields"], current["fields"]
    changes = [
        {"field": name, "kind": "added" if name not in before else "removed" if name not in after else "changed",
         "before": digest(before[name]) if name in before else None,
         "after": digest(after[name]) if name in after else None}
        for name in sorted(before.keys() | after.keys())
        if name not in before or name not in after or canonical(before[name]) != canonical(after[name])
    ]
    old_table = {name: value for name, value in previous.items() if name != "fields"}
    new_table = {name: value for name, value in current.items() if name != "fields"}
    changes.extend(
        {"field": None, "attribute": name, "kind": "changed",
         "before": digest(old_table.get(name)), "after": digest(new_table.get(name))}
        for name in sorted(old_table.keys() | new_table.keys())
        if name not in old_table or name not in new_table or canonical(old_table[name]) != canonical(new_table[name])
    )
    return changes


def dependency_fingerprint(schema: dict, fields: Sequence[str]) -> str | None:
    """Bind selected columns and the table constraints in which they participate."""
    if not fields:
        return digest(schema)
    columns = schema["fields"]
    if any(name not in columns for name in fields):
        return None
    names = set(fields)
    table = {name: value for name, value in schema.items() if name != "fields"}
    if "primary_key" in table and names.isdisjoint(table["primary_key"]):
        table["primary_key"] = []
    if "unique_keys" in table:
        table["unique_keys"] = [key for key in table["unique_keys"] if not names.isdisjoint(key)]
    for constraint in ("foreign_keys", "checks"):
        if constraint in table:
            table[constraint] = [
                item for item in table[constraint]
                if not item.get("fields") or not names.isdisjoint(item["fields"])
            ]
    return digest({**table, "fields": {name: columns[name] for name in fields}})


class Catalog:
    """Shares the deployment's SQLite file without duplicating input snapshots."""

    def __init__(self, state: Path, organization: str):
        self.state = Path(state)
        self.organization = identifier(organization, "organization")
        self.state.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(DDL)

    @contextmanager
    def _connect(self, *, write: bool = False):
        db = sqlite3.connect(self.state, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def _observation_rows(self, db, source: str | None = None, *, latest: bool = False):
        query = """
            SELECT o.source, o.batch, o.version, s.fingerprint, s.document, o.snapshot, o.observed_at
            FROM nexus_catalog_observation o JOIN nexus_catalog_schema s
              ON (s.organization, s.source, s.version) = (o.organization, o.source, o.version)
            WHERE o.organization = ?
        """
        args = [self.organization]
        if source is not None:
            query += " AND o.source = ?"
            args.append(source)
        if latest:
            query += """
                AND o.batch = (SELECT MAX(candidate.batch) FROM nexus_catalog_observation candidate
                    WHERE candidate.organization = o.organization AND candidate.source = o.source)
            """
        return db.execute(query + " ORDER BY o.source, o.batch", args)

    @staticmethod
    def _observation(row: sqlite3.Row) -> dict:
        return {"source": row["source"], "batch": row["batch"], "version": row["version"],
                "schema_digest": row["fingerprint"], "schema": json.loads(row["document"]),
                "snapshot_digest": row["snapshot"], "observed_at": row["observed_at"]}

    def observations(self, source: str) -> list[dict]:
        with self._connect() as db:
            return [self._observation(row) for row in self._observation_rows(db, source)]

    def sources(self) -> list[dict]:
        with self._connect() as db:
            return [self._observation(row) for row in self._observation_rows(db, latest=True)]

    def observe(self, source: str, schema: dict, snapshot_digest: str | None = None) -> dict:
        source = identifier(source, "source")
        if not isinstance(schema, dict) or not isinstance(schema.get("fields"), dict):
            raise ValueError("Schema must contain field metadata.")
        for name, field in schema["fields"].items():
            identifier(name, "field")
            if not isinstance(field, dict):
                raise ValueError("Field metadata must be an object.")
        if snapshot_digest is not None and (
            not isinstance(snapshot_digest, str) or not FINGERPRINT.fullmatch(snapshot_digest)
        ):
            raise ValueError("Invalid snapshot fingerprint.")
        document = canonical(schema)
        schema_digest = digest(schema)
        with self._connect(write=True) as db:
            row = self._observation_rows(db, source, latest=True).fetchone()
            previous = self._observation(row) if row is not None else None
            changed = previous is not None and previous["schema_digest"] != schema_digest
            new_schema = previous is None or changed
            if snapshot_digest is None and not new_schema:
                snapshot_digest = previous["snapshot_digest"]
            version = 1 if previous is None else previous["version"] + int(changed)
            if new_schema:
                db.execute(
                    "INSERT INTO nexus_catalog_schema VALUES (?, ?, ?, ?, ?)",
                    (self.organization, source, version, schema_digest, document),
                )
            if new_schema or previous["snapshot_digest"] != snapshot_digest:
                batch = 1 if previous is None else previous["batch"] + 1
                observed_at = now()
                db.execute(
                    "INSERT INTO nexus_catalog_observation VALUES (?, ?, ?, ?, ?, ?)",
                    (self.organization, source, batch, version, snapshot_digest, observed_at),
                )
            else:
                batch, observed_at = previous["batch"], previous["observed_at"]

            changes, invalidated = [], {}
            if changed:
                changes = schema_changes(previous["schema"], schema)
                affected = db.execute("""
                    SELECT d.asset_key, d.version, d.fields, d.fingerprint
                    FROM nexus_catalog_source_dependency d JOIN nexus_catalog_asset a
                      ON (a.organization, a.asset_key, a.version) = (d.organization, d.asset_key, d.version)
                    WHERE d.organization = ? AND d.source = ? AND a.status = 'active'
                """, (self.organization, source)).fetchall()
                roots = [(item["asset_key"], item["version"]) for item in affected
                         if dependency_fingerprint(schema, json.loads(item["fields"])) != item["fingerprint"]]
                invalidated = self._invalidate(db, roots, f"schema_drift:{source}")

        return {"source": source, "batch": batch, "version": version, "schema_digest": schema_digest,
                "snapshot_digest": snapshot_digest, "observed_at": observed_at,
                "new_source": previous is None, "schema_changed": changed, "changes": changes,
                **self._impact(invalidated)}

    def _active(self, db, key: str):
        return db.execute("""
            SELECT * FROM nexus_catalog_asset
            WHERE organization = ? AND asset_key = ? AND status = 'active'
        """, (self.organization, key)).fetchone()

    def _source_bindings(self, db, dependencies: Mapping[str, Sequence[str]], expected: Mapping | None) -> dict:
        bindings = {}
        for source, names in sorted(dependencies.items()):
            identifier(source, "dependency source")
            if isinstance(names, str) or not isinstance(names, Sequence):
                raise ValueError("Dependency fields must be a list.")
            fields = sorted({identifier(name, "dependency field") for name in names})
            row = self._observation_rows(db, source, latest=True).fetchone()
            if row is None:
                raise Conflict(f"Dependency source is unobserved: {source}.")
            observation = self._observation(row)
            prior = expected.get(source) if expected is not None else None
            if expected is not None and (not isinstance(prior, Mapping) or any(
                prior.get(name) != observation[name] for name in ("schema_digest", "snapshot_digest")
            )):
                raise Conflict(f"Source changed before verification was recorded: {source}.")
            fingerprint = dependency_fingerprint(observation["schema"], fields)
            if fingerprint is None or observation["schema"].get("available") is False:
                raise Conflict(f"Dependency fields are unavailable: {source}.")
            bindings[source] = {"fields": fields, "fingerprint": fingerprint,
                                **{name: observation[name] for name in ("version", "schema_digest", "snapshot_digest")}}
        return bindings

    def _upstream(self, db, key: str, upstream: Sequence[str | dict]) -> dict:
        bindings = {}
        for item in upstream:
            name = identifier(item if isinstance(item, str) else item.get("key"), "upstream key")
            if name in bindings:
                raise ValueError("Upstream assets must be distinct.")
            row = self._active(db, name)
            if row is None or isinstance(item, dict) and any(
                field in item and item[field] != value
                for field, value in (("version", row["version"]), ("digest", row["fingerprint"]))
            ):
                raise Conflict(f"Upstream asset changed or is inactive: {name}.")
            bindings[name] = {"version": row["version"], "digest": row["fingerprint"]}
        for name in bindings:
            cycle = db.execute("""
                WITH RECURSIVE ancestors(asset_key, version) AS (
                    SELECT ?, ?
                    UNION
                    SELECT d.upstream_key, d.upstream_version
                    FROM ancestors a JOIN nexus_catalog_asset_dependency d
                      ON (d.asset_key, d.version) = (a.asset_key, a.version)
                    WHERE d.organization = ?
                ) SELECT 1 FROM ancestors WHERE asset_key = ? LIMIT 1
            """, (name, bindings[name]["version"], self.organization, key)).fetchone()
            if cycle:
                raise Conflict("Asset dependencies would form a cycle.")
        return dict(sorted(bindings.items()))

    def save_asset(
        self, kind: str, payload: dict, dependencies: Mapping[str, Sequence[str]], proof: dict,
        *, key: str | None = None, upstream: Sequence[str | dict] = (), expected: Mapping | None = None, connection=None,
    ) -> dict:
        if kind not in ASSET_KINDS or not isinstance(payload, dict) or not isinstance(dependencies, Mapping):
            raise ValueError("Invalid asset kind, payload, or dependencies.")
        if not isinstance(proof, dict) or proof.get("basis") not in {"verifier", "expert"} or not (
            isinstance(proof.get("digest"), str) and FINGERPRINT.fullmatch(proof["digest"])
        ):
            raise ValueError("An asset requires a verifier or expert receipt with a verified evidence fingerprint.")
        if not dependencies and not upstream and kind != "standard":
            raise ValueError("An asset must refer to source fields or to existing upstream assets.")
        key = identifier(key if key is not None else f"{kind}:{digest(payload)}", "asset key")
        document = canonical(payload)
        with (nullcontext(connection) if connection is not None else self._connect(write=True)) as db:
            sources = self._source_bindings(db, dependencies, expected)
            upstream_bindings = self._upstream(db, key, upstream)
            fingerprint = digest({"kind": kind, "payload": payload, "upstream": upstream_bindings,
                                  "dependencies": {name: {"fields": bound["fields"], "digest": bound["fingerprint"]}
                                                   for name, bound in sources.items()}})
            current = self._active(db, key)
            latest = db.execute("""
                SELECT version, kind FROM nexus_catalog_asset
                WHERE organization = ? AND asset_key = ? ORDER BY version DESC LIMIT 1
            """, (self.organization, key)).fetchone()
            if latest is not None and latest["kind"] != kind:
                raise Conflict("An existing asset key cannot change kind.")
            invalidated = {}
            if current is not None and current["fingerprint"] == fingerprint:
                version = current["version"]
            else:
                if current is not None:
                    root = (key, current["version"])
                    invalidated = self._invalidate(db, [root], "upstream_asset_replaced", superseded={root})
                version = 1 if latest is None else latest["version"] + 1
                db.execute("""
                    INSERT INTO nexus_catalog_asset VALUES (?, ?, ?, ?, ?, ?, 'active', ?, NULL, NULL)
                """, (self.organization, key, version, kind, fingerprint, document, now()))
                db.executemany("""
                    INSERT INTO nexus_catalog_source_dependency VALUES (?, ?, ?, ?, ?, ?, ?)
                """, [(self.organization, key, version, source, canonical(item["fields"]),
                       item["fingerprint"], item["version"]) for source, item in sources.items()])
                db.executemany("""
                    INSERT INTO nexus_catalog_asset_dependency VALUES (?, ?, ?, ?, ?)
                """, [(self.organization, key, version, upstream_key, item["version"])
                      for upstream_key, item in upstream_bindings.items()])
            receipt = {**proof, "sources": {
                name: {field: values[field] for field in ("version", "schema_digest", "snapshot_digest")}
                for name, values in sources.items()
            }}
            db.execute("""
                INSERT OR IGNORE INTO nexus_catalog_proof
                (organization, asset_key, version, basis, fingerprint, document, verified_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (self.organization, key, version, proof["basis"], digest(receipt), canonical(receipt), now()))
            invalidated.pop(key, None)
            return {**self._asset(db, self._active(db, key)), **self._impact(invalidated)}

    @staticmethod
    def _impact(invalidated: dict) -> dict:
        return {"invalidated_assets": sorted(invalidated),
                "impacted_datasets": sorted(key for key, kind in invalidated.items() if kind == "dataset")}

    def _invalidate(self, db, roots, reason: str, *, superseded=frozenset()) -> dict:
        pending = deque(roots)
        visited = set()
        changed = {}
        while pending:
            item = pending.popleft()
            if item in visited:
                continue
            visited.add(item)
            key, version = item
            result = db.execute("""
                UPDATE nexus_catalog_asset
                SET status = ?, invalidated_at = ?, invalidation_reason = ?
                WHERE organization = ? AND asset_key = ? AND version = ? AND status = 'active'
                RETURNING kind
            """, ("superseded" if item in superseded else "stale", now(), reason,
                  self.organization, key, version)).fetchone()
            if result is None:
                continue
            changed[key] = result["kind"]
            pending.extend((row["asset_key"], row["version"]) for row in db.execute("""
                SELECT asset_key, version FROM nexus_catalog_asset_dependency
                WHERE organization = ? AND upstream_key = ? AND upstream_version = ?
            """, (self.organization, key, version)))
        return changed

    def invalidate(self, key: str, reason: str, *, expected_version: int | None = None, connection=None) -> dict:
        key = identifier(key, "asset key")
        reason = identifier(reason, "invalidation reason")
        with (nullcontext(connection) if connection is not None else self._connect(write=True)) as db:
            current = self._active(db, key)
            if current is not None and expected_version is not None and current["version"] != expected_version:
                raise Conflict("The active asset changed before it could be invalidated.")
            impacted = {} if current is None else self._invalidate(db, [(key, current["version"])], reason)
            return self._impact(impacted)

    def _asset(self, db, row: sqlite3.Row) -> dict:
        ref = (self.organization, row["asset_key"], row["version"])
        sources = db.execute("""
            SELECT source, fields, fingerprint, observed_version FROM nexus_catalog_source_dependency
            WHERE organization = ? AND asset_key = ? AND version = ? ORDER BY source
        """, ref).fetchall()
        upstream = db.execute("""
            SELECT a.asset_key, a.version, a.fingerprint
            FROM nexus_catalog_asset_dependency d JOIN nexus_catalog_asset a
              ON (a.organization, a.asset_key, a.version) = (d.organization, d.upstream_key, d.upstream_version)
            WHERE d.organization = ? AND d.asset_key = ? AND d.version = ? ORDER BY d.upstream_key
        """, ref).fetchall()
        proof = db.execute("""
            SELECT document, verified_at FROM nexus_catalog_proof
            WHERE organization = ? AND asset_key = ? AND version = ?
            ORDER BY (basis = 'expert') DESC, seq DESC LIMIT 1
        """, ref).fetchone()
        return {
            "key": row["asset_key"], "kind": row["kind"], "version": row["version"],
            "digest": row["fingerprint"], "payload": json.loads(row["payload"]), "status": row["status"],
            "dependencies": {item["source"]: json.loads(item["fields"]) for item in sources},
            "dependency_fingerprints": {item["source"]: {"version": item["observed_version"],
                                                          "digest": item["fingerprint"]} for item in sources},
            "upstream": [{"key": item["asset_key"], "version": item["version"], "digest": item["fingerprint"]}
                         for item in upstream],
            "proof": json.loads(proof["document"]), "verified_at": proof["verified_at"],
            "created_at": row["created_at"], "invalidated_at": row["invalidated_at"],
            "invalidation_reason": row["invalidation_reason"],
        }

    def assets(self, kind: str | None = None, *, active_only: bool = True, connection=None) -> list[dict]:
        with (nullcontext(connection) if connection is not None else self._connect()) as db:
            rows = db.execute("""
                SELECT * FROM nexus_catalog_asset
                WHERE organization = ? AND (? IS NULL OR kind = ?) AND (? = 0 OR status = 'active')
                ORDER BY asset_key, version DESC
            """, (self.organization, kind, kind, active_only)).fetchall()
            return [self._asset(db, row) for row in rows]

    def history(self, key: str) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM nexus_catalog_asset
                WHERE organization = ? AND asset_key = ? ORDER BY version
            """, (self.organization, key)).fetchall()
            return [self._asset(db, row) for row in rows]

    def evidence(self, key: str, version: int | None = None) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("""
                SELECT version, document, verified_at FROM nexus_catalog_proof
                WHERE organization = ? AND asset_key = ? AND (? IS NULL OR version = ?) ORDER BY seq
            """, (self.organization, key, version, version)).fetchall()
            return [{"version": row["version"], "proof": json.loads(row["document"]),
                     "verified_at": row["verified_at"]} for row in rows]
