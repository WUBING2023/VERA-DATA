import polars as pl
import pytest
from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, create_app
from nexus.contracts import Link, Proposal, Source, SourceLimits, Standard
from nexus.governance import PlanError
from nexus.model import ModelResult
from nexus.relationships import FUZZY_COMPARISON_LIMIT, relationship_id
from nexus.store import Store, digest
from nexus.table_execution import artifact_rows, execute_tables
from nexus.table_io import ROW_GROUP, association_evidence, freeze_table, include_table_proposed, profile_table
from nexus.table_relationships import measure_table


def frozen_pair(tmp_path, incoming, reference, *, limits=None):
    store = Store(tmp_path / "nexus.sqlite")
    refs, snapshots = {}, {}
    for source_id, frame in (("incoming", incoming), ("reference", reference)):
        path = tmp_path / f"{source_id}.parquet"
        frame.write_parquet(path, row_group_size=ROW_GROUP)
        source = Source(id=source_id, connector="parquet", location=str(path), columnar={})
        refs[source_id], snapshots[source_id] = freeze_table(store, source, limits or SourceLimits())
    return store, snapshots, refs


def relationship(left, right, method="exact", *, pairs=(), valid_to=None):
    return Link.model_validate({
        "left": {"source": "incoming", "field": left},
        "right": {"source": "reference", "field": right},
        "cardinality": "many_to_one", "reason": "Known relationship in the fixture",
        "method": method, "pairs": [{"left": a, "right": b} for a, b in pairs],
        "valid_to": valid_to,
    })


def plan_and_standard(link):
    spec = ("columnar-relationships@1", "one row per event")
    standard = Standard.model_validate({
        "ref": spec[0], "dataset": "events", "title": "Event detail", "description": "Event with reference value.",
        "primary_key": "id", "row_grain": spec[1],
        "fields": [
            {"id": "id", "type": "integer", "semantic": "event-id", "description": "Event ID"},
            {"id": "label", "type": "text", "semantic": "reference-label", "description": "Reference value"},
        ],
    })
    plan = Proposal.model_validate({
        "standard_ref": spec[0], "standard_reason": "Event detail", "row_grain": spec[1], "objective": "Join reference",
        "filters": [], "questions": [], "join": link,
        "mappings": {
            "id": {"source": "incoming", "field": "id", "operator": "copy", "reason": "Event ID"},
            "label": {"source": "reference", "field": "label", "operator": "copy", "reason": "Reference value"},
        },
    })
    return plan, standard


def execute_and_replay(store, snapshots, refs, link, evidence):
    plan, standard = plan_and_standard(link)
    confirmations = [relationship_id(link)]
    approved = execute_tables(store, plan, standard, snapshots, refs, evidence, confirmations)
    replayed = execute_tables(store, plan, standard, snapshots, refs, evidence, confirmations, persist=False)
    assert digest(replayed) == digest(approved)
    return approved


def read_artifact(store, bundle, kind):
    file_key = "exceptions" if kind == "quality" else kind
    return list(artifact_rows(store.file(bundle["files"][file_key]), bundle, kind))


def test_columnar_composite_discovers_global_key_and_isolates_empty_component(tmp_path):
    incoming = pl.DataFrame({
        "id": [1, 2, 3, 4, 5, 6], "machine": ["m1", "m1", "m2", "m2", None, "   "],
        "plant": ["east", "west", "west", "east", "west", "east"],
    })
    reference = pl.DataFrame({
        "machine": ["m1", "m2", "m1", "m2"], "plant": ["west", "east", "east", "west"],
        "label": ["w1", "e2", "e1", "w2"],
    })
    store, snapshots, refs = frozen_pair(tmp_path, incoming, reference)
    link = relationship("machine", "machine", pairs=(("plant", "plant"),))
    profiles = [profile_table(item) for item in snapshots.values()]
    evidence = association_evidence(snapshots, profiles, discover=True)
    chosen = next(item for item in evidence if item["id"] == relationship_id(link))
    assert chosen["left_records"] == 6 and chosen["matches"] == 4
    bundle = execute_and_replay(store, snapshots, refs, link, evidence)
    assert read_artifact(store, bundle, "data") == [
        {"id": 1, "label": "e1"}, {"id": 2, "label": "w1"}, {"id": 3, "label": "w2"}, {"id": 4, "label": "e2"},
    ]
    assert [row["inputs"][1]["record"] for row in read_artifact(store, bundle, "lineage")] == [
        "row:2", "row:0", "row:3", "row:1",
    ]
    assert [row["reasons"] for row in read_artifact(store, bundle, "quality")] == [
        ["invalid_relationship_key"], ["invalid_relationship_key"],
    ]


def test_columnar_composite_duplicate_across_row_groups_blocks_plan(tmp_path):
    incoming = pl.DataFrame({"id": [1], "machine": [0], "plant": ["east"]})
    reference = pl.DataFrame({
        "machine": [*range(ROW_GROUP), 0], "plant": ["east"] * (ROW_GROUP + 1),
        "label": ["value"] * (ROW_GROUP + 1),
    })
    store, snapshots, refs = frozen_pair(tmp_path, incoming, reference, limits=SourceLimits(max_records=ROW_GROUP + 1))
    link = relationship("machine", "machine", pairs=(("plant", "plant"),))
    evidence = include_table_proposed(snapshots, [], [link])
    assert len(evidence) == 1 and evidence[0]["right_duplicate_keys"] == 1
    assert evidence[0]["matches"] == 0
    plan, standard = plan_and_standard(link)
    with pytest.raises(PlanError, match="重复"):
        execute_tables(store, plan, standard, snapshots, refs, evidence, [relationship_id(link)])


def test_columnar_fuzzy_blocking_ties_and_lineage_scores(tmp_path):
    incoming = pl.DataFrame({
        "id": [1, 2, 3, 4], "store_name": ["Riverdale Supply Compny", "Sunset Hardware", "Long Pines Studio", "  "],
        "region": ["north", "east", "west", "north"],
    })
    reference = pl.DataFrame({
        "store_name": ["Riverdale Supply Company", "Riverdale Supply Compny", "Sunset Hardware", "Sunset Hardware"],
        "region": ["north", "south", "east", "east"], "label": ["right-branch", "foreign-branch", "tie-1", "tie-2"],
    })
    store, snapshots, refs = frozen_pair(tmp_path, incoming, reference)
    link = relationship("store_name", "store_name", "fuzzy", pairs=(("region", "region"),))
    evidence = include_table_proposed(snapshots, [], [link])
    assert evidence[0]["nonidentical_text_matches"] == 1
    bundle = execute_and_replay(store, snapshots, refs, link, evidence)
    assert read_artifact(store, bundle, "data") == [{"id": 1, "label": "right-branch"}]
    [proof] = read_artifact(store, bundle, "lineage")
    assert proof["inputs"][1]["record"] == "row:0"
    [score] = proof["relationship_scores"]
    assert score["id"] == relationship_id(link) and 90 <= score["score"] < 100 and score["margin"] is None
    assert [(row["relationship"], row["reasons"]) for row in read_artifact(store, bundle, "quality")] == [
        (relationship_id(link), ["ambiguous_relationship"]),
        (relationship_id(link), ["fuzzy_below_threshold"]),
        (relationship_id(link), ["invalid_relationship_key"]),
    ]


def test_columnar_fuzzy_checks_comparison_budget_before_cartesian_join(tmp_path):
    size = int(FUZZY_COMPARISON_LIMIT ** 0.5) + 1
    incoming = pl.DataFrame({"id": range(size), "entity": [f"left {i}" for i in range(size)]})
    reference = pl.DataFrame({"name": [f"right {i}" for i in range(size)], "label": ["unknown"] * size})
    _, snapshots, _ = frozen_pair(tmp_path, incoming, reference)
    evidence = measure_table(snapshots["incoming"], snapshots["reference"], relationship("entity", "name", "fuzzy"))
    assert evidence["comparison_limit"] and evidence["matches"] == 0
    assert evidence["right_distinct"] == size


def test_columnar_effective_timezone_end_gap_and_conflicting_partitions(tmp_path):
    incoming = pl.DataFrame({
        "id": [1, 2, 3, 4, 5, 6, 7], "region": ["east", "west", "east", "south", "east", "north", "west"],
        "event_at": [
            "2025-02-01T00:00:00Z", "not-a-time", "2025-03-01T00:00:00Z", "2025-01-20",
            "2025-01-31T23:59:59Z", "2025-01-05", "2025-01-02",
        ],
    })
    reference = pl.DataFrame({
        "region": ["east", "east", "south", "south", "north", "west"],
        "start": [
            "2025-02-01T08:00:00+08:00", "2025-01-01T08:00:00+08:00",
            "2025-01-01", "2025-01-10", "2025-01-01", "2025-01-01",
        ],
        "end": ["2025-03-01T08:00:00+08:00", "2025-02-01T08:00:00+08:00",
                "2025-01-30", "2025-02-01", "", None],
        "label": ["new", "old", "overlap-a", "overlap-b", "bad-end", "unbounded"],
    })
    store, snapshots, refs = frozen_pair(tmp_path, incoming, reference)
    link = relationship("event_at", "start", "effective", pairs=(("region", "region"),), valid_to="end")
    evidence = include_table_proposed(snapshots, [], [link])
    bundle = execute_and_replay(store, snapshots, refs, link, evidence)
    quality = bundle["quality"]["relationships"][0]
    assert quality["conflicting_groups"] == 2 and quality["invalid_right_rows"] == 1
    assert read_artifact(store, bundle, "data") == [
        {"id": 1, "label": "new"}, {"id": 5, "label": "old"}, {"id": 7, "label": "unbounded"},
    ]
    assert [row["reasons"] for row in read_artifact(store, bundle, "quality")] == [
        ["invalid_relationship_time"], ["outside_effective_period"], ["conflicting_validity"], ["conflicting_validity"],
    ]


def test_columnar_temporal_parquet_preserves_zoned_nanosecond_boundaries(tmp_path):
    incoming = pl.DataFrame({"id": [1, 2, 3, 4], "event_at": [0, 1, 1000, 1001]}).with_columns(
        pl.col("event_at").cast(pl.Datetime("ns", "UTC")),
    )
    reference = pl.DataFrame({"start": [0, 1000], "end": [1000, 1001], "label": ["first", "second"]}).with_columns(
        pl.col("start", "end").cast(pl.Datetime("ns", "Asia/Shanghai")),
    )
    store, snapshots, refs = frozen_pair(tmp_path, incoming, reference)
    link = relationship("event_at", "start", "effective", valid_to="end")
    evidence = include_table_proposed(snapshots, [], [link])
    bundle = execute_and_replay(store, snapshots, refs, link, evidence)
    assert read_artifact(store, bundle, "data") == [
        {"id": 1, "label": "first"}, {"id": 2, "label": "first"}, {"id": 3, "label": "second"},
    ]
    [outside] = read_artifact(store, bundle, "quality")
    assert outside["ref"] == "row:3" and outside["reasons"] == ["outside_effective_period"]


def test_columnar_effective_all_invalid_timestamps_still_returns_evidence(tmp_path):
    incoming = pl.DataFrame({"id": [1, 2], "event_at": ["bad-1", "bad-2"]})
    reference = pl.DataFrame({"start": ["bad-start"], "label": ["value"]})
    _, snapshots, _ = frozen_pair(tmp_path, incoming, reference)
    evidence = measure_table(snapshots["incoming"], snapshots["reference"], relationship("event_at", "start", "effective"))
    assert evidence["matches"] == 0
    assert evidence["invalid_right_rows"] == 1 and evidence["exceptions_by_reason"] == {"invalid_relationship_time": 2}


def test_columnar_composite_reaches_api_release_and_replay(tmp_path):
    frames = {
        "incoming": pl.DataFrame({"id": [1, 2, 3, 4], "machine": ["m1", "m1", "m2", "m2"],
                                  "plant": ["east", "west", "west", "east"]}),
        "reference": pl.DataFrame({"machine": ["m2", "m1", "m2", "m1"], "plant": ["west", "east", "east", "west"],
                                  "label": ["w2", "e1", "e2", "w1"]}),
    }
    sources = []
    for source_id, frame in frames.items():
        path = tmp_path / f"{source_id}.parquet"
        frame.write_parquet(path)
        sources.append(Source(id=source_id, connector="parquet", location=str(path), columnar={}))
    plan, standard = plan_and_standard(relationship("machine", "machine", pairs=(("plant", "plant"),)))

    class Planner:
        def propose(self, context):
            assert len(context["join_evidence"]) > 0
            return ModelResult(plan, {"mode": "fixture"})

    settings = Settings(tmp_path / "api.sqlite", tuple(sources), (standard,), {
        "owner": Actor("owner", "requester", ("test",)),
        "reviewer": Actor("reviewer", "reviewer"),
        "approver": Actor("approver", "approver"),
    }, ("incoming", "reference"), "test", Planner())
    owner = {"Authorization": "Bearer owner"}
    with TestClient(create_app(settings)) as client:
        run = client.post("/v1/runs", headers=owner, json={"requirement": "Build composite events"}).raise_for_status().json()
        route = f"/v1/runs/{run['id']}"
        assert not run["issues"]
        approved = client.post(route + "/decisions", headers={"Authorization": "Bearer reviewer"}, json={
            "kind": "mapping", "decision": "approve", "note": "Fixture composite confirmed", "plan_digest": run["plan_digest"],
        }).raise_for_status().json()
        version = approved["version"]
        path = f"/v1/datasets/events/versions/{version['id']}/artifacts/data"
        assert client.get(path, headers=owner, params={"purpose_ref": "test"}).status_code == 403
        client.post(route + "/decisions", headers={"Authorization": "Bearer approver"}, json={
            "kind": "release", "decision": "approve", "version": version["id"], "content_digest": version["content_digest"],
            "purpose_ref": "test", "note": "Release fixture",
        }).raise_for_status()
        rows = client.get(path, headers=owner, params={"purpose_ref": "test"}).raise_for_status().json()
        assert rows == [{"id": 1, "label": "e1"}, {"id": 2, "label": "w1"},
                        {"id": 3, "label": "w2"}, {"id": 4, "label": "e2"}]
        replay = client.post(route + "/replay", headers=owner).raise_for_status().json()
        assert replay["matches"] and replay["model_calls"] == 0
