import csv
from io import StringIO
from pathlib import Path

import polars as pl
import pytest
from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, create_app
from nexus.store import Store, digest
from nexus.table_execution import ref


ID = 2**53
MAX_AMOUNT = 2**63 - 1
PURPOSE = "operations"
HEADERS = {"Authorization": "Bearer owner-token"}


def field(name, kind):
    return {"id": name, "type": kind, "semantic": name, "description": name, "operator": "copy"}


def version(tmp_path, columnar):
    state = tmp_path / "nexus.sqlite"
    store = Store(state)
    run, _ = store.create("owner", None, {"purpose_ref": PURPOSE, "requirement": "授权批次"})
    values = ("北区", "北区", "南区", None, "（空值）", "=1+1")
    rows = [{"record_id": ID + i, "zone": zone, "amount": MAX_AMOUNT - i,
             "event_day": "2026-01-03T08:00:00" if i < 3 else "2026-01-04"}
            for i, zone in enumerate(values)]
    snapshot = "a" * 64
    dictionary = {"primary_key": "record_id", "row_grain": "event", "standard_ref": "events@1",
                  "fields": [field(name, kind) for name, kind in (
                      ("record_id", "integer"), ("zone", "text"), ("amount", "integer"), ("event_day", "text")
                  )]}
    bundle = {"dictionary": dictionary, "quality": {
        "passed": True, "accepted": len(rows), "filtered": 0, "quarantined": 0, "exceptions": [{"secret": "exception"}],
    }, "lineage": {"columns": [{"target": "record_id", "source": "events", "path": ["id"], "operator": "copy"}]}}
    if columnar:
        with store.file_workspace() as scratch:
            data = Path(scratch) / "data.parquet"
            blood = Path(scratch) / "lineage.parquet"
            pl.DataFrame(rows).write_parquet(data)
            pl.DataFrame({"record_id": [row["record_id"] for row in rows], ref("events"): range(len(rows)),
                          "score": [98.5] * len(rows), "margin": [7.5] * len(rows)}).write_parquet(blood)
            bundle["files"] = {"data": store.put_file(data), "lineage": store.put_file(blood)}
        bundle["lineage"].update(source_snapshots={"events": snapshot}, source_order=["events"],
                                 relationship_score_columns=[{"id": "relation-1", "score": "score", "margin": "margin"}])
    else:
        bundle["data"] = rows
        bundle["lineage"]["rows"] = [
            {"output_key": row["record_id"], "inputs": [{"source": "events", "snapshot": snapshot, "record": f"row:{i}"}]}
            for i, row in enumerate(rows)
        ]
    manifest = {"id": run["id"], "dataset": "events", "content_digest": digest(bundle)}
    store.save({**run, "version": manifest, "inputs": {"events": snapshot}, "bundle": bundle, "columnar": columnar,
                "state": "released", "release": {"recipient": "owner", "purpose_ref": PURPOSE,
                                                 "version": run["id"], "content_digest": manifest["content_digest"]}})
    actors = {"owner-token": Actor("owner", "requester", (PURPOSE, "other-purpose")),
              "other-token": Actor("other", "requester", (PURPOSE,)),
              "reviewer-token": Actor("owner", "reviewer", (PURPOSE,))}
    app = create_app(Settings(state, (), (), actors, (), PURPOSE, None))
    return TestClient(app), f'/v1/datasets/events/versions/{run["id"]}/explore', rows


@pytest.mark.parametrize("columnar", [False, True], ids=["inline", "parquet"])
def test_exploration_uses_full_counts_and_exact_primary_keys(tmp_path, columnar):
    client, path, rows = version(tmp_path, columnar)

    def get(suffix="", **params):
        return client.get(path + suffix, headers=HEADERS, params={"purpose_ref": PURPOSE, **params}).raise_for_status()

    first = get(limit=2, groups=1)
    assert first.headers["Cache-Control"] == "private, no-store"
    value = first.json()
    assert value["summary"]["total_rows"] == 6
    assert value["summary"]["group_count"] == 2
    assert value["summary"]["bucket"] == "day"
    assert value["summary"]["groups"] == [{"key": "2026-01-04", "name": "2026-01-04", "records": 3, "value": 3}]
    assert [row["record_id"] for row in value["page"]["rows"]] == [str(ID), str(ID + 1)]
    assert value["quality"]["accepted"] == 6 and "exceptions" not in value["quality"]
    assert "lineage" not in value

    summary = get("/summary", dimension="zone", measure="amount", aggregation="sum").json()
    assert summary["value"] == str(sum(row["amount"] for row in rows))
    assert summary["group_count"] == 5
    assert len({group["name"] for group in summary["groups"]}) == 5
    assert summary["groups"][0]["value"] == str(2 * MAX_AMOUNT - 1)
    mean = get("/summary", dimension="zone", measure="amount", aggregation="mean").json()
    assert next(group["value"] for group in mean["groups"] if group["key"] == "北区") == "9223372036854775806.5"

    second = get("/rows", offset=2, limit=2).json()
    assert second["total"] == 6
    assert [row["record_id"] for row in second["rows"]] == [str(ID + 2), str(ID + 3)]
    assert get("/rows", offset=100).json()["rows"] == []
    grouped = get("/rows", filter_field="zone", filter_null=True).json()
    assert [row["record_id"] for row in grouped["rows"]] == [str(ID + 3)]
    timestamp = get("/rows", filter_field="event_day", filter_value="2026-01-03", filter_bucket="day").json()
    assert timestamp["total"] == 3
    exact = get("/rows", filter_field="record_id", filter_value=str(ID + 1)).json()
    assert [row["record_id"] for row in exact["rows"]] == [str(ID + 1)]
    blood = get("/lineage", key=str(ID + 1)).json()
    assert blood["output_key"] == str(ID + 1)
    assert blood["inputs"] == [{"source": "events", "record": "row:1", "snapshot": "a" * 64}]
    if columnar:
        assert blood["relationship_scores"] == [{"id": "relation-1", "score": 98.5, "margin": 7.5}]
    exported = list(csv.DictReader(StringIO(get("/csv").content.decode("utf-8-sig"))))
    assert [row["record_id"] for row in exported] == [str(row["record_id"]) for row in rows]
    assert [row["amount"] for row in exported] == [str(row["amount"]) for row in rows]
    assert exported[-1]["zone"] == "'=1+1"
    filtered = get("/csv", filter_field="record_id", filter_value=str(ID + 1)).content.decode("utf-8-sig")
    assert [row["record_id"] for row in csv.DictReader(StringIO(filtered))] == [str(ID + 1)]


def test_exploration_does_not_bypass_release_or_filter_validation(tmp_path):
    client, path, _ = version(tmp_path, False)
    for suffix, required in (("", {}), ("/summary", {"dimension": "zone"}), ("/rows", {}),
                             ("/lineage", {"key": str(ID)}), ("/csv", {})):
        params = {"purpose_ref": PURPOSE, **required}
        for token in ("other-token", "reviewer-token"):
            assert client.get(path + suffix, headers={"Authorization": f"Bearer {token}"}, params=params).status_code == 403
        assert client.get(path + suffix, headers=HEADERS, params={**params, "purpose_ref": "other-purpose"}).status_code == 403
    assert client.get(path, headers=HEADERS, params={"purpose_ref": PURPOSE, "limit": 101}).status_code == 422
    assert client.get(path + "/rows", headers=HEADERS, params={
        "purpose_ref": PURPOSE, "filter_field": "record_id", "filter_value": str(2**70),
    }).status_code == 422
    store = Store(tmp_path / "nexus.sqlite")
    run = store.get(path.split("/")[-2])
    store.save({**run, "state": "awaiting_release"})
    assert client.get(path, headers=HEADERS, params={"purpose_ref": PURPOSE}).status_code == 403


def test_exploration_checks_each_blob_when_requested(tmp_path):
    client, path, _ = version(tmp_path, True)
    store = Store(tmp_path / "nexus.sqlite")
    files = store.get(path.split("/")[-2])["bundle"]["files"]
    store.file(files["lineage"]).write_bytes(b"changed")
    params = {"purpose_ref": PURPOSE}
    assert client.get(path, headers=HEADERS, params=params).status_code == 200
    assert client.get(path + "/lineage", headers=HEADERS, params={**params, "key": str(ID)}).status_code == 409
    store.file(files["data"]).write_bytes(b"changed")
    assert client.get(path, headers=HEADERS, params=params).status_code == 409
