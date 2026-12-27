"""Rebuild the optional BIRD question-pattern index from its sole frozen Train source.

This offline utility never connects to a database or model. It accepts the bytes
of one published JSONL, and exports no natural questions, SQL text, literals or
answer values. Output is not part of the package. Respect the dataset license.
"""

import argparse
import hashlib
import json
import re
from pathlib import Path

import sqlglot
from sqlglot import exp

from nexus.algorithms.sql_grounding.shape_index import MASK_DIGEST, pattern

TRAIN_SHA256 = "2ee64aa593e1adc59be7d5b9ce2395372a8ee27fdd94a3fb4d2fe09f3cd34bc8"
# The legacy data format carries the fingerprint of its original specification.
# It identifies the format, NOT a hash of this reimplementation.
FORMAT_ID = "b310cdac6b1b569342b50203d08e840f821f6972335c41f0a8e5273523eb863c"


def _role(expression):
    item = expression.unalias()
    if isinstance(item, exp.Column):
        words = set(
            re.findall("[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", item.name).lower())
        )
        if {"id", "identifier"} & words or item.name.lower().endswith("_key"):
            return "identifier"
        if words & {"title", "name", "surname", "forename", "firstname", "lastname"}:
            return "name"
        if words & {"date", "time", "day", "year"}:
            return "time"
        return "attribute"
    if isinstance(item, exp.Count):
        return "unique_count" if item.find(exp.Distinct) else "count"
    if item.find(exp.Div):
        return "fraction"
    if isinstance(item, (exp.Avg, exp.Min, exp.Max, exp.Sum)):
        return item.key
    if item.find(exp.DPipe):
        return "combined_text"
    if isinstance(item, exp.Star):
        return "all_columns"
    return "expression"


def _shape(sql):
    root = sqlglot.parse_one(sql, read="sqlite")
    if not isinstance(root, exp.Select):
        return None
    cols = [_role(col) for col in root.expressions]
    return [
        len(cols),
        "/".join(cols),
        bool(root.args.get("group")),
        bool(root.args.get("limit")),
        bool(root.find(exp.Round)),
    ]


def build(train: Path, output: Path) -> dict:
    with train.open("rb") as fp:
        raw = fp.read(2_654_295)
    if hashlib.sha256(raw).hexdigest() != TRAIN_SHA256:
        raise ValueError(
            "Expected the original, unmodified BIRD23 filtered Train JSONL"
        )
    rows = []
    names = set()
    lines = raw.splitlines()
    for line in lines:
        row = json.loads(line)
        names.add(row["db_id"])
        signature = _shape(row["SQL"])
        if signature is not None:
            rows.append([row["db_id"], pattern(row["question"]), signature])
    if (len(lines), len(rows), len(names)) != (6601, 6591, 69):
        raise RuntimeError("Unexpected Train coverage")
    index = dict(
        rows=rows,
        source=TRAIN_SHA256,
        filtered_databases=len(names),
        source_license="CC-BY-SA-4.0",
        algorithm=FORMAT_ID,
    )
    data = (
        json.dumps(index, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode()
    digest = hashlib.sha256(data).hexdigest()
    if digest != MASK_DIGEST:
        raise RuntimeError("Mask digest mismatch. Check the pinned SQLGlot version.")
    with output.open("xb") as fp:
        fp.write(data)
    return dict(
        sha256=digest,
        rows=len(rows),
        skipped_non_select=len(lines) - len(rows),
        databases=len(names),
        license=index["source_license"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.train, args.out), sort_keys=True))


if __name__ == "__main__":
    main()
