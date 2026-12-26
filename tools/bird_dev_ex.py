"""Local Dev EX audit, run only after prediction export. Excluded from the Test bundle."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

SEP = "\t----- bird -----\t"


def execute(path, sql, deadline):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8_000_000)
        db.set_progress_handler(lambda: time.monotonic() > deadline, 5000)
        values = set()
        for n, row in enumerate(db.execute(sql)):
            if n % 512 == 0 and time.monotonic() > deadline:
                raise TimeoutError
            values.add(row)
        return values


def grade(args):
    i, db, sql, reference, difficulty, seconds = args
    start = time.monotonic()
    side = "prediction"
    try:
        if not sql.strip():
            reason = "missing"
        else:
            a = execute(db, sql, start + seconds)
            side = "reference"
            b = execute(db, reference, start + seconds)
            reason = "match" if a == b else "mismatch" if a else "empty_mismatch"
    except (TimeoutError, sqlite3.Error, OverflowError) as exc:
        reason = side + ("_timeout" if isinstance(exc, TimeoutError) or
                         "interrupted" in str(exc) else "_error")
    return dict(index=i, database=db.stem, difficulty=difficulty, result=reason,
                seconds=round(time.monotonic()-start, 4))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ["dev", "databases", "predictions", "report"]:
        ap.add_argument("--" + name, required=True, type=Path)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--seconds", type=int, default=30)
    args = ap.parse_args()
    raw = args.predictions.read_bytes()
    predictions = json.loads(raw)
    source = args.dev.read_bytes()
    rows = json.loads(source)
    if not rows or list(predictions) != [str(i) for i in range(len(rows))]:
        raise ValueError("Incomplete or misordered predictions")
    jobs = []
    for i, row in enumerate(rows):
        sql, name = predictions[str(i)].rsplit(SEP, 1)
        if name != row["db_id"] or row.get("question_id", i) != i:
            raise ValueError(f"Task mismatch at {i}")
        path = (args.databases / name / (name + ".sqlite")).resolve(strict=True)
        if not path.is_relative_to(args.databases.resolve()):
            raise ValueError("Database outside data root")
        jobs.append((i, path, sql, row["SQL"], row.get("difficulty"), args.seconds))
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(grade, jobs))
    counts = Counter(r["result"] for r in results)
    report = dict(tasks=len(rows), counts=dict(counts), percent=100*counts["match"]/len(rows),
                  seconds_per_pair=args.seconds, sqlite=sqlite3.sqlite_version,
                  dev_sha256=sha256(source).hexdigest(), predictions_sha256=sha256(raw).hexdigest())
    print(json.dumps(report))
    with args.report.open("x") as f:
        json.dump(dict(**report, rows=results), f, indent=2)


if __name__ == "__main__":
    main()
