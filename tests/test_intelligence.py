from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from nexus.contracts import Source, SourceField
from nexus.database_schema import discover_database, schema_for_source
from nexus.intelligence import Catalog
from nexus.sources import SourceError, read_source
from nexus.store import Conflict, Store, digest, file_digest


def receipt(label: str, *, basis: str = "verifier") -> dict:
    return {"basis": basis, "digest": digest(label)}


def execute_sql(location: Path, statements: str):
    with closing(sqlite3.connect(location)) as db:
        db.executescript(statements)


def test_catalog_reuses_validated_assets_across_batches_and_processes(tmp_path):
    location = tmp_path / "source.sqlite"
    execute_sql(location, """
        CREATE TABLE raw_orders(id INTEGER PRIMARY KEY, amount INTEGER CHECK(amount >= 0));
        INSERT INTO raw_orders VALUES(1, 250);
    """)
    source = discover_database("orders", "sqlite", str(location))[0].source
    assert source is not None
    state = tmp_path / "organization.sqlite"
    store = Store(state)
    initial = read_source(source)
    initial_digest = store.put_snapshot(initial)
    catalog = Catalog(state, "acme")
    observation = catalog.observe(source.id, schema_for_source(source, initial), initial_digest)
    field = {"source": source.id, "field": "amount"}
    legacy_origin = {**receipt("verified v0.7 mapping", basis="expert"), "origin": "v0.7"}
    first = catalog.save_asset("mapping", field, {source.id: ["amount"]}, legacy_origin,
                               key="standard:order:amount", expected={source.id: observation})
    plan = catalog.save_asset("plan", {"plan": "orders"}, {}, receipt("confirmed"), key="plan:orders",
                              upstream=[first])
    publication = catalog.save_asset("dataset", {"release": "orders@1"}, {}, receipt("release"),
                                     key="orders@1", upstream=[plan])

    execute_sql(location, "INSERT INTO raw_orders VALUES(2, 500);")
    later = read_source(source)
    fresh_digest = store.put_snapshot(later)
    reopened = Catalog(state, "acme")
    fresh = reopened.observe(source.id, schema_for_source(source, later), fresh_digest)
    assert fresh["batch"] == 2 and fresh["version"] == first["version"]
    assert fresh["invalidated_assets"] == []
    assert reopened.assets("mapping")[0]["payload"] == field
    refreshed = reopened.observe(source.id, schema_for_source(source))
    assert refreshed["batch"] == fresh["batch"] and refreshed["snapshot_digest"] == fresh_digest
    with pytest.raises(Conflict, match="Source changed"):
        reopened.save_asset("mapping", field, {source.id: ["amount"]}, receipt("stale validation"),
                            key=first["key"], expected={source.id: observation})
    repeated = reopened.save_asset("mapping", field, {source.id: ["amount"]}, receipt("current validation"),
                                   key=first["key"], expected={source.id: fresh})
    assert repeated["version"] == first["version"] and repeated["digest"] == first["digest"]
    assert repeated["proof"]["basis"] == "expert"
    assert repeated["invalidated_assets"] == []
    assert reopened.assets("dataset")[0]["digest"] == publication["digest"]
    persisted = reopened.evidence(first["key"])
    assert [record["proof"]["sources"][source.id]["snapshot_digest"]
            for record in persisted] == [initial_digest, fresh_digest]
    assert Store(state).snapshot(initial_digest).records == initial.records


def test_schema_drift_invalidates_only_changed_constraints_and_downstream_datasets(tmp_path):
    location = tmp_path / "source.sqlite"
    execute_sql(location, """
        PRAGMA foreign_keys = ON;
        CREATE TABLE dictionary(x INTEGER PRIMARY KEY, z INTEGER UNIQUE NOT NULL);
        CREATE TABLE log(id INTEGER PRIMARY KEY, k INTEGER REFERENCES dictionary(x), note TEXT);
        INSERT INTO dictionary VALUES(1, 1);
        INSERT INTO log VALUES(1, 1, 'original text');
    """)
    tables = {item.table: item.source for item in discover_database("demo", "sqlite", str(location))}
    parent, log = tables["dictionary"], tables["log"]
    related = [parent, log]
    catalog = Catalog(tmp_path / "organization.sqlite", "org")
    for source in related:
        catalog.observe(source.id, schema_for_source(source, related_sources=related))
    link = catalog.save_asset("relationship", {"role": "dictionary_lookup"},
                              {log.id: ["k"], parent.id: ["x"]}, receipt("key"), key="relation:dict")
    mapping = catalog.save_asset("mapping", {"role": "reference_label"}, {}, receipt("derived"), key="mapping:label",
                                 upstream=[link])
    dataset = catalog.save_asset("dataset", {"version": "report@1"}, {}, receipt("release"), key="report@1",
                                 upstream=[mapping])
    independent = catalog.save_asset("semantic", {"label": "description"}, {log.id: ["note"]}, receipt("note"),
                                     key="semantic:note")
    wildcard = catalog.save_asset("quality", {"rule": "table_contract"}, {log.id: []}, receipt("table"),
                                  key="quality:table")

    execute_sql(location, "ALTER TABLE log ADD COLUMN amount REAL;")
    addition = catalog.observe(log.id, schema_for_source(log, related_sources=related))
    assert addition["changes"][0]["kind"] == "added"
    assert addition["invalidated_assets"] == [wildcard["key"]]

    execute_sql(location, """
        PRAGMA foreign_keys = OFF;
        CREATE TABLE replacement(id INTEGER PRIMARY KEY, k INTEGER REFERENCES dictionary(z), note TEXT, amount REAL);
        INSERT INTO replacement SELECT id, k, note, amount FROM log;
        DROP TABLE log;
        ALTER TABLE replacement RENAME TO log;
    """)
    change = catalog.observe(log.id, schema_for_source(log, related_sources=related))
    assert change["version"] == 3
    assert any(item.get("attribute") == "foreign_keys" for item in change["changes"])
    assert set(change["invalidated_assets"]) == {link["key"], mapping["key"], dataset["key"]}
    assert change["impacted_datasets"] == [dataset["key"]]
    assert catalog.assets()[0]["key"] == independent["key"]
    assert catalog.history(dataset["key"])[0]["upstream"][0]["digest"] == mapping["digest"]
    assert catalog.history(dataset["key"])[0]["status"] == "stale"

    revalidated = catalog.save_asset("relationship", {"role": "dictionary_lookup"},
                                     {log.id: ["k"], parent.id: ["z"]}, receipt("new key"), key=link["key"])
    assert revalidated["status"] == "active" and revalidated["version"] == 2
    assert [item["status"] for item in catalog.history(link["key"])] == ["stale", "active"]
    assert catalog.assets("dataset") == []


def test_catalog_scopes_tenants_and_refuses_stale_or_cyclic_references(tmp_path):
    state = tmp_path / "state.sqlite"
    a, b = Catalog(state, "tenant-a"), Catalog(state, "tenant-b")
    assert a.observe("same", {"fields": {"key": {"type": "integer"}}})["version"] == 1
    assert b.observe("same", {"fields": {"key": {"type": "integer"}}})["version"] == 1
    original = a.save_asset("semantic", {"meaning": "internal"}, {"same": ["key"]}, receipt("approved"),
                            key="semantic:id")
    assert b.assets() == [] and b.history(original["key"]) == [] and b.evidence(original["key"]) == []
    with pytest.raises(Conflict, match="inactive"):
        b.save_asset("mapping", {"meaning": "mapped"}, {}, receipt("approved"), upstream=[original])
    target = a.save_asset("mapping", {"target": "entity_id"}, {}, receipt("approved"),
                          key="mapping:id", upstream=[original["key"]])
    with pytest.raises(Conflict, match="cycle"):
        a.save_asset("semantic", {"meaning": "updated"}, {}, receipt("new"), key=original["key"],
                     upstream=[target["key"]])

    updated = a.save_asset("semantic", {"meaning": "updated"}, {"same": ["key"]}, receipt("new"),
                           key=original["key"])
    assert updated["version"] == original["version"] + 1
    assert updated["invalidated_assets"] == [target["key"]]
    assert a.history(original["key"])[0]["status"] == "superseded"
    with pytest.raises(Conflict, match="active asset changed"):
        a.invalidate(original["key"], "stale content probe", expected_version=original["version"])
    assert a.assets()[0]["version"] == updated["version"]
    with pytest.raises(Conflict, match="Upstream"):
        a.save_asset("mapping", {"target": "entity_id"}, {}, receipt("stale"), upstream=[original])
    assert b.sources()[0]["schema"]["fields"] == {"key": {"type": "integer"}}


def test_idempotent_writes_and_content_revalidation_invalidate_dependents(tmp_path):
    catalog = Catalog(tmp_path / "state.sqlite", "org")
    source = {"fields": {"column": {"type": "integer"}}}
    catalog.observe("task", source, digest("batch"))

    def register(_):
        return catalog.save_asset("quality", {"rule": "range"}, {"task": ["column"]},
                                  receipt("confirmed"), key="rule:amount")

    with ThreadPoolExecutor(max_workers=4) as executor:
        records = list(executor.map(register, range(12)))
    assert {item["digest"] for item in records} == {records[0]["digest"]}
    assert [item["version"] for item in catalog.history("rule:amount")] == [1]
    assert len(catalog.evidence("rule:amount")) == 1
    catalog.save_asset("dataset", {"release": "task@1"}, {}, receipt("authorized"),
                       key="task@1", upstream=[records[0]])
    with pytest.raises(ValueError, match="verifier or expert"):
        catalog.save_asset("quality", {"rule": "changed"}, {"task": ["column"]},
                           {"basis": "model", "digest": digest("invalid")}, key="rule:amount")
    with pytest.raises(ValueError):
        catalog.save_asset("quality", {"rule": "changed"}, {"task": ["column"]},
                           {**receipt("invalid JSON"), "score": float("nan")}, key="rule:amount")
    assert catalog.assets("dataset")[0]["status"] == "active"
    result = catalog.invalidate("rule:amount", "content_revalidation_failed")
    assert result["invalidated_assets"] == ["rule:amount", "task@1"]
    assert result["impacted_datasets"] == ["task@1"]
    assert catalog.invalidate("rule:amount", "content_revalidation_failed")["invalidated_assets"] == []


def test_sqlite_discovery_preserves_metadata_and_never_changes_database(tmp_path):
    location = tmp_path / "database with spaces.sqlite"
    execute_sql(location, """
        CREATE TABLE catalogue(code TEXT PRIMARY KEY, site TEXT NOT NULL, UNIQUE(site, code));
        CREATE TABLE facts(
            id INTEGER PRIMARY KEY, product TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity >= 0),
            note TEXT DEFAULT 'schema-literal-must-stay-local',
            FOREIGN KEY(product) REFERENCES catalogue ON DELETE RESTRICT
        );
        CREATE VIEW v AS SELECT * FROM facts;
        CREATE TABLE "opaque table"("质量" TEXT);
        CREATE TABLE wr(identifier TEXT PRIMARY KEY) WITHOUT ROWID;
        INSERT INTO catalogue VALUES('A', 'X');
        INSERT INTO facts(id, product, quantity, note) VALUES(1, 'A', 2, 'PRIVATE-ROW-LITERAL');
    """)
    original = file_digest(location)
    try:
        tables = {item.table: item for item in discover_database("warehouse", "sqlite", str(location))}
        assert set(tables) == {"catalogue", "facts", "opaque table", "wr"}
        assert tables["wr"].source is None and tables["wr"].schema["without_rowid"] is True
        assert tables["opaque table"].source is None
        assert next(iter(tables["opaque table"].schema["fields"].values()))["path"] == ["质量"]
        schema = tables["facts"].schema
        fk = schema["foreign_keys"][0]
        assert fk["target_source"] == tables["catalogue"].id and fk["target_fields"] == ["code"]
        assert fk["fields"] == ["product"] and fk["on_delete"] == "RESTRICT"
        assert schema["fields"]["quantity"]["minimum"] == 0
        assert not schema["fields"]["quantity"]["nullable"]
        assert not schema["fields"]["id"]["nullable"]
        assert tables["catalogue"].schema["fields"]["code"]["nullable"]
        assert json.dumps(schema).find(str(location)) == -1
        assert "PRIVATE-ROW-LITERAL" not in json.dumps(schema)
        assert "schema-literal-must-stay-local" not in json.dumps(schema)
        sources = [item.source for item in tables.values() if item.source is not None]
        snapshot = read_source(tables["facts"].source)
        assert len(snapshot.records) == 1
        assert schema_for_source(tables["facts"].source, snapshot, related_sources=sources) == schema
        assert set(discover_database("warehouse", "sqlite", str(location), max_fields=1)[0].schema["fields"]) == set()
        with pytest.raises(SourceError, match="table count"):
            discover_database("warehouse", "sqlite", str(location), max_tables=1)
    finally:
        assert file_digest(location) == original


def test_registered_aliases_and_same_database_scope_follow_real_column_changes(tmp_path):
    location = tmp_path / "primary.sqlite"
    same_name_elsewhere = tmp_path / "secondary.sqlite"
    execute_sql(location, """
        CREATE TABLE directory(office_id INTEGER PRIMARY KEY);
        CREATE TABLE event(id INTEGER PRIMARY KEY, foreign_code INTEGER REFERENCES directory(office_id), amount INT);
        INSERT INTO directory VALUES(1);
        INSERT INTO event VALUES(42, 1, 100);
    """)
    execute_sql(same_name_elsewhere, "CREATE TABLE directory(office_id INTEGER PRIMARY KEY);")
    facts = Source(id="events", connector="sqlite", table="event", location=str(location), fields={
        "code": SourceField(path=("foreign_code",), type="integer", description="Current office reference"),
        "pay": SourceField(path=("amount",), type="integer"),
    })
    right = Source(id="offices", connector="sqlite", table="directory", location=str(location), fields={
        "primary": SourceField(path=("office_id",), type="integer"),
    })
    decoy = right.model_copy(update={"id": "external_offices", "location": str(same_name_elsewhere)})
    snapshots = [facts, right, decoy]
    first = schema_for_source(facts, read_source(facts), related_sources=snapshots)
    assert first["fields"]["code"]["description"] == "Current office reference"
    assert first["foreign_keys"][0]["fields"] == ["code"]
    assert first["foreign_keys"][0]["target_source"] == "offices"
    assert first["foreign_keys"][0]["target_fields"] == ["primary"]

    catalog = Catalog(tmp_path / "organization.sqlite", "org")
    catalog.observe(facts.id, first)
    asset = catalog.save_asset("mapping", {"target": "budget"}, {facts.id: ["pay"]}, receipt("approved"),
                               key="mapping:budget")
    execute_sql(location, "ALTER TABLE event DROP COLUMN amount;")
    second = schema_for_source(facts, related_sources=snapshots)
    assert "pay" not in second["fields"]
    assert catalog.observe(facts.id, second)["invalidated_assets"] == [asset["key"]]
    execute_sql(location, "DROP TABLE event;")
    missing = schema_for_source(facts)
    assert missing["available"] is False and missing["fields"] == {}
    assert catalog.observe(facts.id, missing)["schema_changed"] is True
