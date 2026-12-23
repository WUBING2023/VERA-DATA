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
import hashlib
from itertools import zip_longest
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
import pyarrow as pa
from pyarrow.parquet import ParquetFile

from nexus.algorithms.role_impact import measure_role_swap
from nexus.api import Actor, Settings, create_app
from nexus.contracts import (AIReviewProposal, ColumnarSource, FieldRef, Link,
                             Mapping, Proposal, Source, SourceField, SourceLimits,
                             Standard, TargetField)
from nexus.governance import joins_needing_review
from nexus.model import AIReviewResult, ModelResult
from nexus.relationships import relationship_id
from nexus.store import file_digest

TRIPS = "yellow_tripdata_2024-01.parquet"
ZONES = "taxi_zone_lookup.csv"
EXPECTED = {
    TRIPS: "c4d59da7bbc8abaeeeb1727947ee93d9891a71acb42854bd80db1571b2030510",
    ZONES: "1a99e105092230f8620f301edcca7f80d3080642ff404d28ed957d3fa222c8ed",
}
PURPOSE = "public-trip-audit"
NOTE = ("TLC records the pickup in PULocationID and the drop-off in DOLocationID. "
        "Each field refers to LocationID in the taxi zone lookup.")
ROLES = {"reader": "requester", "peer": "requester", "review": "reviewer", "approve": "approver"}


def require(test, reason):
    if not test:
        raise RuntimeError(reason)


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


class FixedPlan:
    def __init__(self, plan):
        self.plan = plan

    def propose(self, context):
        require(context["requirement"] == self.plan.objective, "Unexpected task")
        return ModelResult(self.plan, {"mode": "configured"})

    def review(self, context):
        return AIReviewResult(AIReviewProposal(), {"mode": "configured"})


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
    standard, plan, links = contract()
    registered = sources(folder)
    tokens = {name: secrets.token_urlsafe(32) for name in ROLES}
    actors = {tokens[name]: Actor(name, role, (PURPOSE, "other")) for name, role in ROLES.items()}
    auth = {name: {"Authorization": f"Bearer {token}"} for name, token in tokens.items()}
    with TemporaryDirectory(prefix="vera-tlc-") as tmp:
        setup = Settings(state=Path(tmp) / "state.sqlite", sources=registered, standards=(standard,),
                         actors=actors, model=FixedPlan(plan), default_purpose=PURPOSE,
                         default_sources=tuple(s.id for s in registered),
                         source_limits=SourceLimits(max_records=3_500_000, max_file_bytes=128 * 1024**2))
        with TestClient(create_app(setup)) as client:
            def post(path, actor, body):
                return client.post(path, headers=auth[actor], json=body).raise_for_status().json()

            run = post("/v1/runs", "reader", dict(requirement=plan.objective, standard_ref=standard.ref,
                                                  source_refs=[s.id for s in registered]))
            initial = run["state"]
            path = "/v1/runs/" + run["id"]
            if initial == "needs_mapping_review":
                if run["questions"]:
                    choices = []
                    for item in run["questions"]:
                        candidates = [x["id"] for x in item["options"] if x["id"] in links
                                      and x["id"] not in item.get("disallowed_options", ())]
                        require(len(candidates) <= 1, "Unresolved role ambiguity")
                        choices.append(dict(question_id=item["id"], answer=NOTE,
                                            candidate=candidates[0] if candidates else None))
                    run = post(path + "/clarifications", "review", dict(
                        plan_digest=run["plan_digest"], revision=run["revision"], answers=choices))
                decision = dict(kind="mapping", decision="approve", plan_digest=run["plan_digest"], note=NOTE)
                if run["issues"]:
                    checks = joins_needing_review(plan, run["join_evidence"], include_close=True,
                                                  strict_relationships=True)
                    ids = {c["id"] for c in checks if c["reason"] != "missing_relationship_constraint"}
                    require(ids <= links, "Unrecognized join")
                    decision.update(replacement=plan.model_dump(mode="json"), confirmed_joins=sorted(ids))
                run = post(path + "/decisions", "review", decision)
            require(run["state"] == "awaiting_release", "Not ready for approval: " + run["state"])
            version = run["version"]
            base = f"/v1/datasets/{version['dataset']}/versions/{version['id']}/artifacts/"
            params = dict(purpose_ref=PURPOSE, format="parquet")
            release = dict(kind="release", decision="approve", version=version["id"],
                           content_digest=version["content_digest"], purpose_ref=PURPOSE,
                           note="Local verification of these two TLC files only.")
            denied = dict(before_approval=client.get(base+"data", headers=auth["reader"], params=params).status_code,
                          requester_approval=client.post(path+"/decisions", headers=auth["reader"],
                                                         json=release).status_code)
            require(post(path+"/decisions", "approve", release)["state"] == "released", "Approval failed")
            denied["other_reader"] = client.get(base+"data", headers=auth["peer"], params=params).status_code
            denied["other_purpose"] = client.get(base+"data", headers=auth["reader"],
                                                 params=dict(params, purpose_ref="other")).status_code
            require(set(denied.values()) == {403}, "An access test failed")
            manifest = client.get(base+"manifest", headers=auth["reader"],
                                  params={"purpose_ref": PURPOSE}).raise_for_status().json()
            for name in ("data", "lineage"):
                payload = client.get(base+name, headers=auth["reader"], params=params).raise_for_status().content
                require(hashlib.sha256(payload).hexdigest() == manifest["files"][name], "Digest failed: " + name)
                if name == "data":
                    summary = check_output(folder, payload)
                else:
                    with closing(ParquetFile(pa.BufferReader(payload))) as lineage:
                        require(lineage.metadata.num_rows == summary["trips"], "Lineage row count differs")
                del payload
            replay = client.post(path+"/replay", headers=auth["reader"]).raise_for_status().json()
            require(replay["matches"] and replay["model_calls"] == 0, "Frozen-plan replay failed")
    require(snapshot() == EXPECTED, "Source files changed")
    return dict(inputs=EXPECTED, plan="fixed", initial_state=initial, state="released",
                denied=denied, metadata_and_payload_hashes_checked=True, lineage_rows=summary["trips"],
                replay_matches=True, model_calls=0, **summary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path, help="Directory containing both original TLC files")
    print(json.dumps(run(cli.parse_args().input), indent=2))
