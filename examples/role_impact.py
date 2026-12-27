"""Read two official NYC TLC files. Check a role reversal by two independent routes.

Supply --zones taxi_zone_lookup.csv and one or more yellow-trip Parquet paths.
Use only trusted local files. No SQL strings, plans, identifiers, URLs or
expressions are taken from the command line. No network or model is needed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import csv
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

import duckdb
from pyarrow.parquet import ParquetFile
from nexus.algorithms.role_impact import measure_role_swap


def digest(path):
    with path.open("rb") as stream:
        value = sha256()
        for part in iter(lambda: stream.read(2**20), b""):
            value.update(part)
        return value.hexdigest()


def independent_check(path, zones, summary):
    """A second scan. Recompute joint and marginal TV by SQL on original rows."""
    with closing(duckdb.connect(config={"threads": 2, "enable_external_access": False,
                                        "allow_unsigned_extensions": False})) as engine:
        with closing(ParquetFile(path)) as reader:
            engine.register("trips", reader.read(columns=["PULocationID", "DOLocationID"]))
        engine.execute("CREATE TEMP TABLE lookup (id BIGINT PRIMARY KEY, grp VARCHAR NOT NULL)")
        engine.executemany("INSERT INTO lookup VALUES (?, ?)", list(zones.items()))
        engine.execute("""CREATE TEMP VIEW all_pairs AS
            SELECT PULocationID AS x, DOLocationID AS y, a.grp AS u, b.grp AS v
            FROM trips LEFT JOIN lookup AS a ON PULocationID = a.id
                       LEFT JOIN lookup AS b ON DOLocationID = b.id""")
        if engine.execute("SELECT count(*) FROM all_pairs WHERE u IS NULL OR v IS NULL").fetchone()[0]:
            raise ValueError("Incomplete lookup")
        for name, cols in [("zone_id", "x AS a, y AS b"), ("borough", "u AS a, v AS b")]:
            # Two directions are counted independently. A full join retains
            # unreciprocated cells. L1 distance counts each moved unit twice.
            values = engine.execute(f"""WITH p AS (SELECT {cols} FROM all_pairs),
                f AS (SELECT a, b, count(*) n FROM p GROUP BY a, b),
                r AS (SELECT b AS a, a AS b, count(*) n FROM p GROUP BY 1, 2),
                left_side AS (SELECT a AS k, count(*) n FROM p GROUP BY a),
                right_side AS (SELECT b AS k, count(*) n FROM p GROUP BY b)
                SELECT (SELECT count(*) FROM p),
                       (SELECT count(*) FROM p WHERE a <> b),
                       (SELECT sum(abs(coalesce(f.n,0)-coalesce(r.n,0))) FROM f FULL JOIN r USING(a,b)),
                       (SELECT sum(abs(coalesce(l.n,0)-coalesce(r.n,0))) FROM left_side l
                         FULL JOIN right_side r USING(k))""").fetchone()
            result = summary[name]
            if values != (result.n, result.rows_changed, 2*result.joint_mass, 2*result.marginal_mass):
                raise ValueError(f"Independent check failed for {name}")


def evaluate(path: Path, zone_path: Path) -> dict:
    inputs = {p.name: digest(p) for p in (path, zone_path)}
    with zone_path.open(encoding="utf-8-sig", newline="") as handle:
        labels = list(csv.DictReader(handle))
    zones = {int(row["LocationID"]): row["Borough"] for row in labels}
    if len(zones) != len(labels) or not all(zones.values()):
        raise ValueError("Invalid reference")
    counts = Counter()
    with closing(ParquetFile(path)) as trips:
        for batch in trips.iter_batches(columns=["PULocationID", "DOLocationID"]):
            counts.update(zip(batch.column(0).to_pylist(), batch.column(1).to_pylist(), strict=True))
    summary = {"zone_id": measure_role_swap(counts), "borough": measure_role_swap(counts, groups=zones)}
    independent_check(path, zones, summary)
    if inputs != {p.name: digest(p) for p in (path, zone_path)}:
        raise ValueError("A source changed during the audit")
    return dict(inputs=inputs, categories=len(zones), distinct_pairs=len(counts),
                **{k: asdict(a) for k, a in summary.items()}, independent_sql_agrees=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--zones", type=Path, required=True)
    cli.add_argument("trips", type=Path, nargs="+")
    args = cli.parse_args()
    print(json.dumps([evaluate(path, args.zones) for path in args.trips], indent=2))


if __name__ == "__main__":
    main()
