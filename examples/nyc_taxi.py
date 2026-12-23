"""Audit a complete public TLC file with two roles for one lookup table.

Supply the original TLC files in INPUT. The program runs an in-process API
with a disclosed, fixed mapping and four temporary test identities. It makes
no model requests. It never opens a server or publishes the data online.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import asdict
import csv
from itertools import zip_longest
import json
from pathlib import Path

import pyarrow as pa
from pyarrow.parquet import ParquetFile

from nexus.algorithms.role_impact import measure_role_swap
from nexus.contracts import (ColumnarSource, FieldRef, Link,
                             Mapping, Proposal, Source, SourceField,
                             Standard, TargetField)
from nexus.relationships import relationship_id
from nexus.store import file_digest

if __package__:
    from ._governed import require, run_authorized
else:
    from _governed import require, run_authorized

TRIPS = "yellow_tripdata_2024-01.parquet"
ZONES = "taxi_zone_lookup.csv"
EXPECTED = {
    TRIPS: "c4d59da7bbc8abaeeeb1727947ee93d9891a71acb42854bd80db1571b2030510",
    ZONES: "1a99e105092230f8620f301edcca7f80d3080642ff404d28ed957d3fa222c8ed",
}
PURPOSE = "public-trip-audit"
NOTE = ("TLC records the pickup in PULocationID and the drop-off in DOLocationID. "
        "Each field refers to LocationID in the taxi zone lookup.")


def sources(folder):
    def register(file, name, columns, row=None):
        return Source(id=name, connector=file.suffix.lstrip("."), location=str(file.resolve()),
                      columnar=ColumnarSource(row_number=row),
                      fields={k: SourceField(path=(column,), type=dtype)
                              for k, (column, dtype) in columns.items()})
    zones = {"zone_code": ("LocationID", "integer"), "area_name": ("Zone", "text")}
    return (
        register(folder / TRIPS, "trips", {"trip_row": ("trip_row", "integer"),
                 "pickup_code": ("PULocationID", "integer"), "dropoff_code": ("DOLocationID", "integer")},
                 row="trip_row"),
        register(folder / ZONES, "pickup_zones", zones),
        register(folder / ZONES, "dropoff_zones", zones),
    )


def contract():
    goal = "Give each yellow taxi trip its pickup and drop-off zone names."
    specs = [("trip", "integer", "trips", "trip_row", "One-based row number in the frozen Parquet"),
             ("pickup_zone", "text", "pickup_zones", "area_name", "Name of pickup zone"),
             ("dropoff_zone", "text", "dropoff_zones", "area_name", "Name of drop-off zone")]
    standard = Standard(ref="tlc-roles@1", dataset="transport", title=goal, description=goal,
                        row_grain="One record per original trip", primary_key="trip", fields=tuple(
                            TargetField(id=k, type=t, semantic=k, description=d) for k, t, _, _, d in specs))
    relations = [Link(left=FieldRef(source="trips", field=role + "_code"),
                      right=FieldRef(source=role + "_zones", field="zone_code"),
                      cardinality="many_to_one", reason=NOTE) for role in ("pickup", "dropoff")]
    mapping = {k: Mapping(source=src, field=col, operator="copy", reason=d) for k, _, src, col, d in specs}
    plan = Proposal(standard_ref=standard.ref, standard_reason=NOTE, objective=goal,
                    row_grain=standard.row_grain, filters=[], mappings=mapping,
                    join=relations[0], extra_joins=relations[1:], questions=[])
    return standard, plan, {relationship_id(r) for r in relations}


def records(file, names):
    for batch in file.iter_batches(columns=names, batch_size=65_536):
        yield from zip(*(col.to_pylist() for col in batch.columns), strict=True)


def check_output(folder, payload):
    """Read the two source files again with csv and PyArrow, independent of the joins."""
    with (folder / ZONES).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    labels = {int(r["LocationID"]): r["Zone"] for r in rows}
    borough = {int(r["LocationID"]): r["Borough"] for r in rows}
    require(len(rows) == len(labels) == 265, "The zone key must be unique")
    zone_flows = Counter()
    n = swapped = same_key = 0
    with closing(ParquetFile(folder / TRIPS)) as raw, closing(ParquetFile(pa.BufferReader(payload))) as received:
        require(received.schema_arrow.names == ["trip", "pickup_zone", "dropoff_zone"], "Column mismatch")
        pairs = zip_longest(records(raw, ["PULocationID", "DOLocationID"]), records(received, None))
        for n, (original, actual) in enumerate(pairs, 1):
            require(original is not None and actual is not None, "Missing or extra trip")
            pu, do = original
            require(actual == (n, labels[pu], labels[do]), f"Trip {n} differs from the reference")
            swapped += labels[pu] != labels[do]
            same_key += pu == do
            zone_flows[pu, do] += 1
    require(n == 2_964_624, "Unexpected trip count")
    fine = measure_role_swap(zone_flows)
    coarse = measure_role_swap(zone_flows, groups=borough)
    require(fine.n == coarse.n == n and fine.rows_changed == n-same_key,
            "Role test disagrees with the independent scan")
    routes = Counter()
    for (a, b), trips in zone_flows.items():
        routes[borough[a], borough[b]] += trips
    groups = sorted(set(borough.values()))
    return dict(trips=n, zones=len(labels), matched_zone_values=2*n, checked_cells=3*n,
                distinct_output_ids=n, mismatched_trips=0, same_zone_id=same_key,
                swapped_names_would_change=swapped, boroughs=groups,
                role_impact={"zone_id": asdict(fine), "borough": asdict(coarse)},
                by_pickup_then_dropoff=[[routes[a, b] for b in groups] for a in groups])


def run(folder: Path):
    def snapshot():
        return {name: file_digest(folder / name) for name in EXPECTED}
    require(snapshot() == EXPECTED, "Input file hashes differ. Use the frozen TLC files in docs/taxi.md.")
    payload, audit = run_authorized(sources(folder), contract(), purpose=PURPOSE,
                                    note=NOTE, approval="Local verification of these two TLC files only.",
                                    max_records=3_500_000)
    summary = check_output(folder, payload)
    require(snapshot() == EXPECTED, "Source files changed")
    return dict(inputs=EXPECTED, **audit, **summary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path, help="Directory containing both original TLC files")
    print(json.dumps(run(cli.parse_args().input), indent=2))
