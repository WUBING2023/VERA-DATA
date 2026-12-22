import polars as pl

from nexus.contracts import Link, Source, SourceLimits
from nexus.store import Store
from nexus.table_io import association_evidence, freeze_table, include_table_proposed, profile_table
from nexus.table_search import MAX_SINGLE_MEASUREMENTS


def snapshots_for(tmp_path, frames):
    store = Store(tmp_path / "search.sqlite")
    snapshots = {}
    for name, frame in frames.items():
        path = tmp_path / f"{name}.parquet"
        frame.write_parquet(path)
        source = Source(id=name, connector="parquet", location=str(path), columnar={})
        _, snapshots[name] = freeze_table(store, source, SourceLimits())
    return snapshots


def link_between(left, left_col, right, right_col):
    return Link.model_validate({
        "left": {"source": left, "field": left_col},
        "right": {"source": right, "field": right_col},
        "cardinality": "many_to_one", "reason": "Proposed identifier relationship",
    })


def test_wide_search_bounds_full_jobs_and_measures_proposed_omission(tmp_path, monkeypatch):
    import nexus.table_io as table_io

    row_count = 257
    frame = pl.select([pl.int_range(0, row_count).alias(f"key_{branch:02}") for branch in range(96)])
    snapshots = snapshots_for(tmp_path, {f"source{i}": frame for i in range(8)})
    profiles = [profile_table(snapshot) for snapshot in snapshots.values()]
    assert all(profile["fields"]["key_95"]["distinct"] == row_count for profile in profiles)

    original = table_io.table_count
    checks = 0

    def count(query):
        nonlocal checks
        checks += 1
        return original(query)

    monkeypatch.setattr(table_io, "table_count", count)
    evidence = association_evidence(snapshots, profiles)
    assert 0 < checks <= MAX_SINGLE_MEASUREMENTS
    assert all(item["search_limited"] and item["matches"] == row_count for item in evidence)
    assert len({(item["left"]["source"], item["right"]["source"]) for item in evidence}) == 56

    measured = {item["id"] for item in evidence}
    unlisted = next(key for key in frame.columns if f"source0.{key}->source1.{key}" not in measured)
    submitted = link_between("source0", unlisted, "source1", unlisted)
    previous = checks
    reviewed = include_table_proposed(snapshots, evidence, [submitted])
    item = next(item for item in reviewed if item["id"] == f"source0.{unlisted}->source1.{unlisted}")
    assert checks == previous + 1 and item["matches"] == item["right_distinct"] == row_count
    assert item["search_limited"]


def test_exact_alias_proofs_distinguish_full_row_assignments(tmp_path):
    snapshots = snapshots_for(tmp_path, {
        "order": pl.DataFrame({
            "customer": ["1", "2", "3", "4", ""], "copied_id": ["1", "2", "3", "4", None],
            "seller": ["1", "2", "4", "3", None],
        }),
        "customers": pl.DataFrame({
            "id": ["1", "2", "3", "4"], "external_id": ["1", "2", "3", "4"],
        }),
    })
    profiles = [profile_table(snapshot) for snapshot in snapshots.values()]
    evidence = association_evidence(snapshots, profiles)
    assert all("search_limited" not in item for item in evidence)
    nominated = link_between("order", "customer", "customers", "id")
    reviewed = include_table_proposed(snapshots, evidence, [nominated])
    chosen = next(item for item in reviewed if item["id"] == "order.customer->customers.id")
    assert set(chosen["equivalent_ids"]) == {
        "order.customer->customers.external_id", "order.copied_id->customers.id",
        "order.copied_id->customers.external_id",
    }
    seller = next(item for item in reviewed if item["id"] == "order.seller->customers.id")
    assert seller["matches"] == chosen["matches"] == 4


def test_unlisted_single_link_has_measured_no_overlap(tmp_path):
    snapshots = snapshots_for(tmp_path, {
        "incoming": pl.DataFrame({"local": [11, 13, 17, 19]}),
        "reference": pl.DataFrame({"lookup": [23, 29, 31, 37]}),
    })
    profiles = [profile_table(snapshot) for snapshot in snapshots.values()]
    assert association_evidence(snapshots, profiles) == []
    submitted = link_between("incoming", "local", "reference", "lookup")
    [item] = include_table_proposed(snapshots, [], [submitted])
    assert item["types_match"] and item["matches"] == 0 and item["right_distinct"] == 4
    assert "search_limited" not in item


def test_wide_profiles_keep_exact_counts_across_column_batches(tmp_path):
    rows = 263
    fields = [pl.int_range(0, rows).alias(f"col{i}") for i in range(13)]
    table = pl.select(fields).with_columns(
        pl.when(pl.col("col12") == rows - 1).then(None).otherwise(pl.col("col12")).alias("col12")
    )
    fields = profile_table(snapshots_for(tmp_path, {"test": table})["test"], sample_values=True)["fields"]
    assert fields["col0"]["distinct"] == rows
    assert fields["col12"]["typed_records"] == fields["col12"]["distinct"] == rows - 1
    assert fields["col12"]["missing_or_wrong_type"] == 1
    assert fields["col12"]["examples"] == [0, 1, 2, 3]
