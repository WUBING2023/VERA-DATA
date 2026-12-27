"""Review unlabelled SQLite candidate portfolios offline. No API or scoring."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import Path
import re
import sqlite3

from ..algorithms.sql_ranking import OutcomeReviewer, WEIGHTS_SHA256, MAX_SLOTS
from . import protect_solver, require, sha, write
from .bird_fresh import prepare as prepare_roster, load
from .model import wire_hash
from .query import SEPARATOR, write_predictions


def bind(source, entry, digest):
    """Prevent a valid SQL portfolio from being attached to the wrong request."""
    return wire_hash(
        dict(
            database=source,
            sha256=digest,
            question=entry["question"],
            evidence=entry.get("evidence"),
        )
    )


def _valid(sql):
    return (
        isinstance(sql, str)
        and 1 <= len(sql) <= 24000
        and "\0" not in sql
        and SEPARATOR not in sql
    )


def validate(records, groups, inputs):
    require(
        type(records) is dict
        and set(records) == {str(i) for group in groups.values() for i in group},
        "Supply exactly one candidate portfolio per request",
    )
    for source, group in groups.items():
        m, _ = inputs[source]
        for i, item in group.items():
            row = records[str(i)]
            require(
                type(row) is dict
                and set(row) == {"request", "original", "locked", "slots"}
                and row["request"] == bind(source, item, m["sha256"]),
                "Unexpected fields or changed task binding",
            )
            require(
                type(row["locked"]) is bool and _valid(row["original"]),
                "Invalid original prediction or protected flag",
            )
            slots = row["slots"]
            require(
                type(slots) is dict
                and len(slots) <= MAX_SLOTS
                and all(
                    isinstance(s, str)
                    and re.fullmatch("[a-zA-Z0-9._-]{1,80}", s)
                    and _valid(v)
                    for s, v in slots.items()
                ),
                "Only named candidate queries are allowed",
            )


def prepare(questions, root, proposals, weights):
    require(
        weights.is_file()
        and not weights.is_symlink()
        and weights.stat().st_size <= 256000
        and sha(weights) == WEIGHTS_SHA256,
        "Unexpected training artifact",
    )
    details, groups, inputs, _ = prepare_roster(questions, root)
    records, digest = load(proposals)
    validate(records, groups, inputs)
    source = dict(details["code"])
    for key in ("sql_rank_features.py", "sql_shape_signals.py", "sql_ranking.py"):
        source[key] = sha256(
            files("nexus.algorithms").joinpath(key).read_bytes()
        ).hexdigest()
    source["reviewer"] = sha256(
        files("nexus.bench").joinpath("bird_rank.py").read_bytes()
    ).hexdigest()
    import numpy as np
    import platform
    import sqlglot

    manifest = dict(
        mode="Offline outcome review of supplied SQL, set equality only",
        generations=0,
        official_result=False,
        input_sha256=details["input_sha256"],
        portfolio_sha256=digest,
        weights=WEIGHTS_SHA256,
        code=source,
        snapshot=details["snapshot"],
        count=details["count"],
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        sqlglot=sqlglot.__version__,
        numpy=np.__version__,
        seconds_per_statement=3.0,
    )
    return manifest, groups, inputs, records


def run(questions, root, proposals, weights, destination, approval):
    # Rebuild from approved bytes. Never accept mutable prevalidated objects.
    manifest, groups, inputs, records = prepare(questions, root, proposals, weights)
    require(approval == wire_hash(manifest), "Review approval does not match")
    destination.mkdir(parents=True, exist_ok=False)
    write(destination / "manifest.json", manifest)
    started = datetime.now(timezone.utc)
    decisions = Counter()
    predictions = {}
    timed = 0
    with (destination / "trace.jsonl").open("x", encoding="utf-8") as trace:
        for source, group in groups.items():
            meta, _ = inputs[source]
            with OutcomeReviewer(meta, weights, semantics="set") as reviewer:
                for i, r in group.items():
                    c = records[str(i)]
                    verdict = reviewer.review(
                        r, c["original"], c["slots"], locked=c["locked"]
                    )
                    decisions[verdict.decision] += 1
                    meta_row = asdict(verdict)
                    s = meta_row.pop("sql")
                    clock = bool(
                        re.search(
                            r"""(?i)\bcurrent_(?:date|timestamp|time)\b|['"]now['"]""",
                            s,
                        )
                    )
                    timed += clock
                    out = dict(
                        question_id=i,
                        db=source,
                        request=c["request"],
                        clock_expression=clock,
                        original=sha256(c["original"].encode()).hexdigest(),
                        chosen=sha256(s.encode()).hexdigest(),
                        **meta_row,
                    )
                    trace.write(
                        json.dumps(out, ensure_ascii=True, allow_nan=False) + "\n"
                    )
                    predictions[str(i)] = s + SEPARATOR + source
    require(len(predictions) == manifest["count"], "Incomplete portfolio")
    target = destination / "predict.json"
    write_predictions(target, predictions)
    result = dict(
        manifest=approval,
        rows=len(predictions),
        decisions=dict(decisions),
        clock_expressions=timed,
        started_utc=started.isoformat(),
        ended_utc=datetime.now(timezone.utc).isoformat(),
        predictions=sha(target),
        trace=sha(destination / "trace.jsonl"),
        model_calls=0,
    )
    write(destination / "run.json", result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("questions", "db-root", "proposals", "weights"):
        p.add_argument("--" + arg, type=Path, required=True)
    p.add_argument("--approve")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    protect_solver(
        "/gold/", "dev_gold", "_scores.json", "/annotations/", "/judged/", "/verdicts/"
    )
    paths = (args.questions, args.db_root, args.proposals, args.weights)
    if not args.approve:
        obj = prepare(*paths)
        print(
            json.dumps(
                dict(dry_run=True, approval_digest=wire_hash(obj[0]), manifest=obj[0]),
                indent=2,
            )
        )
        return
    require(
        args.out is not None and not args.out.exists(),
        "Select a fresh output directory",
    )
    print(json.dumps(run(*paths, args.out, args.approve)))


if __name__ == "__main__":
    main()
