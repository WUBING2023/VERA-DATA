"""Verify lab attribution for unit stays in the public eICU-CRD Demo v2.0.1.

Run python -m examples.icu_stays PATH_TO_TWO_GZ_FILES from the source root.
The released table stays inside this process. Only aggregate counts are printed.
This is a fixed-contract data audit, not a clinical quality indicator.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import pyarrow as pa
import pyarrow.csv as pcsv
import pyarrow.parquet as pq

from nexus.contracts import (ColumnarSource, FieldRef, Link, Mapping, Proposal, Source,
                             SourceField, Standard, TargetField)
from nexus.relationships import relationship_id
from nexus.store import file_digest

if __package__:
    from ._governed import require, run_authorized
else:
    from _governed import require, run_authorized

EXPECTED = {
    "patient.csv.gz": "15e1eb52169828e3cfff3b67132a087298de4d0365bbb31bb294f6043bffd474",
    "lab.csv.gz": "e06852850abeb65211bc22ac43f17121ba41b14656fac862396449af84d8273a",
}
PROJECTIONS = {
    "labs": ("lab.csv.gz", ["labid", "patientunitstayid", "labresultoffset"]),
    "stays": ("patient.csv.gz", ["patientunitstayid", "patienthealthsystemstayid",
                                 "unitdischargeoffset"]),
}
NOTE = ("The eICU data dictionary identifies the unit stay by patientunitstayid in both tables. "
        "The hospital admission may contain more than one such stay. Offsets are in minutes "
        "from entry to the named unit.")
TARGETS = [
    ("lab_row", "labs", "labid", "Source laboratory row"),
    ("unit_stay", "labs", "patientunitstayid", "Unit stay recorded on the laboratory row"),
    ("draw_min", "labs", "labresultoffset", "Minutes from unit entry to sample collection"),
    ("admission", "stays", "patienthealthsystemstayid", "Hospital stay containing the unit stay"),
    ("exit_min", "stays", "unitdischargeoffset", "Minutes from unit entry to departure"),
]


def project(folder, out):
    sources = []
    for name, (filename, columns) in PROJECTIONS.items():
        table = pcsv.read_csv(str(folder/filename), convert_options=pcsv.ConvertOptions(
            include_columns=columns, column_types={k: pa.int64() for k in columns}))
        require(all(not column.null_count for column in table.columns), "Missing ID or time")
        path = out/(name+".parquet")
        pq.write_table(table, path)
        sources.append(Source(id=name, connector="parquet", location=str(path.resolve()),
                              columnar=ColumnarSource(), fields={
                                  k: SourceField(path=(k,), type="integer") for k in columns}))
    return sources


def contract():
    question = "Retain each public lab row with its unit stay, admission and time offsets."
    standard = Standard(ref="unit-stay-audit@1", dataset="research", title=question,
                        description=question, row_grain="One row per source laboratory record",
                        primary_key="lab_row", fields=tuple(
                            TargetField(id=k, type="integer", semantic=k, description=desc)
                            for k, _, _, desc in TARGETS))
    link = Link(left=FieldRef(source="labs", field="patientunitstayid"),
                right=FieldRef(source="stays", field="patientunitstayid"),
                cardinality="many_to_one", reason=NOTE)
    plan = Proposal(standard_ref=standard.ref, standard_reason=NOTE, objective=question,
                    row_grain=standard.row_grain, filters=[], questions=[], join=link,
                    mappings={k: Mapping(source=s, field=f, operator="copy", reason=d)
                              for k, s, f, d in TARGETS})
    return standard, plan, {relationship_id(link)}


def grouped(delivered, roster):
    """Start from the entire stay roster, including stays with no joined labs."""
    sql = """
    WITH counts AS (
        SELECT r.patientunitstayid AS u, r.patienthealthsystemstayid AS h,
               COUNT(l.lab_row) AS linked,
               COUNT(l.lab_row) FILTER (WHERE l.draw_min >= 0 AND l.draw_min < 1440
                           AND l.draw_min < l.exit_min) AS within_stay,
               COUNT(l.lab_row) FILTER (WHERE l.draw_min BETWEEN 0 AND 1439) AS without_exit
        FROM roster r LEFT JOIN delivered l ON r.patientunitstayid = l.unit_stay
        WHERE r.unitdischargeoffset > 0
        GROUP BY 1, 2)
    SELECT u, h, linked, within_stay, without_exit,
           SUM(within_stay) OVER (PARTITION BY h) AS pooled FROM counts
    """
    with duckdb.connect(":memory:", config={"enable_external_access": "false"}) as db:
        db.register("roster", roster)
        db.register("delivered", delivered)
        return db.execute(sql).fetchall()


def source_rows(path, fields):
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        header = next(rows)
        cols = [header.index(f) for f in fields]
        for row in rows:
            yield tuple(int(row[i]) for i in cols)


def verify(folder, received, roster):
    """Rebuild from CSV with no Nexus joins, Arrow grouping or SQL time predicates."""
    require(received.column_names == [v[0] for v in TARGETS], "Unexpected output projection")
    stays = {}
    for uid, aid, end in source_rows(folder/"patient.csv.gz", PROJECTIONS["stays"][1]):
        require(uid not in stays and end >= 0, "Ambiguous stay or negative duration")
        stays[uid] = aid, end
    require(len(stays) == roster.num_rows, "Stay roster length differs")
    require(all(stays.get(u) == (a, d) for u, a, d in zip(*[c.to_pylist() for c in roster.columns])),
            "Stay metadata differs")
    remaining = {lab: (uid, minute, admission, end)
                 for lab, uid, minute, admission, end in zip(*[c.to_pylist() for c in received.columns])}
    require(len(remaining) == received.num_rows, "Duplicate output lab key")
    all_labs, in_stay, day, admission_counts = (Counter() for _ in range(4))
    rejected = dict(zero_duration=0, before_entry=0, after_day=0, after_exit_within_day=0)
    for lab, uid, minute in source_rows(folder/"lab.csv.gz", PROJECTIONS["labs"][1]):
        require(uid in stays, "Laboratory record without a stay")
        aid, end = stays[uid]
        require(remaining.pop(lab, None) == (uid, minute, aid, end), "Missing or altered lab row")
        all_labs[uid] += 1
        if end == 0:
            rejected["zero_duration"] += 1
        elif minute < 0:
            rejected["before_entry"] += 1
        elif minute >= 24*60:
            rejected["after_day"] += 1
        else:
            day[uid] += 1
            if minute >= end:
                rejected["after_exit_within_day"] += 1
            else:
                in_stay[uid] += 1
                admission_counts[aid] += 1
    require(not remaining, "Additional output laboratory records")
    require(all_labs.total() == in_stay.total()+sum(rejected.values()), "Unaccounted event")
    valid = {u: a for u, (a, d) in stays.items() if d > 0}
    pending = set(valid)
    for uid, aid, n, k, loose, pool in grouped(received, roster):
        require(uid in pending and (aid, n, k, loose, pool) ==
                (valid[uid], all_labs[uid], in_stay[uid], day[uid], admission_counts[aid]),
                "Independent stay counts differ")
        pending.remove(uid)
    require(not pending, "Missing eligible stay")
    multiple = Counter(valid.values())
    spread = {u for u, a in valid.items() if admission_counts[a]}
    by_admission = spread - in_stay.keys()
    by_time = day.keys() - in_stay.keys()
    return dict(stays=len(stays), eligible=len(valid), admissions=len(multiple),
                multi_admissions=sum(v > 1 for v in multiple.values()),
                stays_in_multi=sum(v for v in multiple.values() if v > 1),
                stays_without_lab=len(valid.keys() - all_labs.keys()), lab_rows=all_labs.total(),
                excluded_rows=rejected, in_window_rows=in_stay.total(), stays_with_record=len(in_stay),
                pooled_stays=len(spread), pooled_excess=len(by_admission),
                affected_admissions=len({valid[u] for u in by_admission}),
                without_exit_stays=len(day), without_exit_excess=len(by_time),
                common_excess=len(by_time & by_admission),
                checked_cells=received.num_rows * received.num_columns,
                independently_checked_stays=len(valid))


def run(folder):
    def check_input():
        require({n: file_digest(folder/n) for n in EXPECTED} == EXPECTED,
                "Use unmodified eICU-CRD Demo v2.0.1 files. See docs/icu-stays.md.")
    check_input()
    with TemporaryDirectory(prefix="vera-unit-") as tmp:
        sources = project(folder, Path(tmp))
        payload, audit = run_authorized(
            sources, contract(), purpose="public-stay-audit", note=NOTE, max_records=500_000,
            approval="In-process verification of unit-stay membership in the public demo only.")
        counts = verify(folder, pq.read_table(pa.BufferReader(payload)), pq.read_table(Path(tmp)/"stays.parquet"))
        require(counts["lab_rows"] == audit["lineage_rows"], "Lineage count differs")
    check_input()
    return dict(source="eICU-CRD Demo 2.0.1", inputs=EXPECTED, audit=audit, **counts)


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("directory", type=Path)
    print(json.dumps(run(args.parse_args().directory), indent=2))
