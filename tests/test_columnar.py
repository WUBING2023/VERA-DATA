from io import BytesIO

import polars as pl
import pytest
from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, create_app
from nexus.contracts import Proposal, Source, SourceLimits, Standard
from nexus.model import ModelResult
from nexus.sources import SourceError, read_source
from nexus.table_io import freeze_table
from nexus.store import Store


pytestmark = pytest.mark.filterwarnings("error:file cache is no longer supported:DeprecationWarning")


def test_configured_source_limits_reject_overflow(tmp_path):
    path = tmp_path / "input.csv"
    path.write_text("id,value\n0001,a\n0002,b\n", encoding="utf-8")
    source = Source(id="input", connector="csv", location=str(path))
    with pytest.raises(SourceError, match="记录数"):
        read_source(source, SourceLimits(max_records=1))
    with pytest.raises(SourceError, match="字节"):
        read_source(source, SourceLimits(max_file_bytes=1))
    assert len(read_source(source, SourceLimits(max_records=2)).records) == 2
    columnar = Source(id="input", connector="csv", location=str(path), columnar={})
    store = Store(tmp_path / "state.sqlite")
    with pytest.raises(SourceError, match="记录数"):
        freeze_table(store, columnar, SourceLimits(max_records=1))
    assert not list(store.blobs.glob("*.parquet"))
    with pytest.raises(SourceError, match="字段数"):
        freeze_table(store, columnar, SourceLimits(max_fields=1))
    _, frozen = freeze_table(store, columnar, SourceLimits(max_records=2, max_fields=2))
    assert frozen.record_count == 2
    assert frozen.scan().select("id").collect()["id"].to_list() == ["0001", "0002"]


def test_columnar_release_quality_and_frozen_replay(tmp_path):
    base_path = tmp_path / "orders.csv"
    base_path.write_text(
        "ident,code,status\n0001,x,yes\n0001,x,yes\n0002,x,yes\n0002,y,yes\n"
        "0003,z,yes\n0004,x,no\n0005,y,yes\n", encoding="utf-8",
    )
    right_path = tmp_path / "labels.parquet"
    pl.DataFrame({"key": ["x", "y"], "label": ["Red", "Blue"]}).write_parquet(right_path)
    sources = (
        Source(id="orders", connector="csv", location=str(base_path), columnar={}),
        Source(id="labels", connector="parquet", location=str(right_path), columnar={}),
    )
    standard = Standard.model_validate({
        "ref": "columnar@1", "dataset": "orders", "title": "Orders with labels", "description": "Label valid orders.",
        "row_grain": "order", "primary_key": "id", "fields": [
            {"id": field, "type": "text", "semantic": field, "description": field} for field in ("id", "status", "label")
        ],
        "required_filters": [{"field": "status", "equals": "yes"}],
    })
    plan = Proposal.model_validate({
        "standard_ref": "columnar@1", "standard_reason": "Orders.", "objective": "Label valid orders.", "row_grain": "order",
        "filters": [{"field": "status", "equals": "yes"}], "questions": [],
        "mappings": {target: {"source": source, "field": field, "operator": "copy", "reason": "Direct field."}
                     for target, source, field in (("id", "orders", "ident"), ("status", "orders", "status"),
                                                   ("label", "labels", "label"))},
        "join": {"left": {"source": "orders", "field": "code"}, "right": {"source": "labels", "field": "key"},
                 "cardinality": "many_to_one", "reason": "Published label codes."},
    })

    class Planner:
        def propose(self, context):
            assert context["source_profiles"][0]["record_count"] == 7
            return ModelResult(plan, {"mode": "fixture"})

    state = tmp_path / "state.sqlite"
    settings = Settings(state, sources, (standard,), {
        "owner": Actor("owner", "requester", ("test",)),
        "reviewer": Actor("reviewer", "reviewer"),
        "approver": Actor("approver", "approver"),
    }, ("orders", "labels"), "test", Planner())

    def as_actor(role):
        return {"Authorization": f"Bearer {role}"}

    with TestClient(create_app(settings)) as client:
        result = client.post("/v1/runs", headers=as_actor("owner"), json={"requirement": "Label orders."}).raise_for_status().json()
        route = f"/v1/runs/{result['id']}"
        approved = client.post(route + "/decisions", headers=as_actor("reviewer"), json={
            "kind": "mapping", "decision": "approve", "note": "Scope confirmed.", "plan_digest": result["plan_digest"],
        }).raise_for_status().json()
        version = approved["version"]
        artifacts = f"/v1/datasets/orders/versions/{version['id']}/artifacts/"
        headers, params = as_actor("owner"), {"purpose_ref": "test"}
        assert client.get(artifacts + "data", headers=headers, params=params).status_code == 403
        client.post(route + "/decisions", headers=as_actor("approver"), json={
            "kind": "release", "decision": "approve", "version": version["id"], "purpose_ref": "test",
            "note": "Approved for test only.", "content_digest": version["content_digest"],
        }).raise_for_status()
        expected = [{"id": "0001", "status": "yes", "label": "Red"}, {"id": "0005", "status": "yes", "label": "Blue"}]
        response = client.get(artifacts + "data", headers=headers, params={**params, "format": "parquet"}).raise_for_status()
        assert pl.read_parquet(BytesIO(response.content)).to_dicts() == expected
        assert client.get(artifacts + "data", headers=headers, params=params).raise_for_status().json() == expected
        quality = client.get(artifacts + "quality", headers=headers, params=params).raise_for_status().json()
        assert [quality[key] for key in ("accepted", "filtered", "quarantined", "duplicates_removed")] == [2, 1, 3, 1]
        assert [item["reasons"][0] for item in quality["exceptions"]] == [
            "exact_duplicate", "conflicting_primary_key", "conflicting_primary_key", "unmatched_relationship",
        ]
        lineage = client.get(artifacts + "lineage", headers=headers, params=params).raise_for_status().json()
        assert [row["inputs"][0]["record"] for row in lineage["rows"]] == ["row:0", "row:6"]
        base_path.write_text("ident,code,status\nchanged", encoding="utf-8")
        replay = client.post(route + "/replay", headers=headers).raise_for_status().json()
        assert replay["matches"] and replay["model_calls"] == 0
        manifest = client.get(artifacts + "manifest", headers=headers, params=params).raise_for_status().json()
        Store(state).file(manifest["files"]["data"]).write_bytes(b"invalid parquet")
        assert client.get(artifacts + "data", headers=headers, params=params).status_code == 409
