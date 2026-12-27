"""Offline R48. Rebuild R47 from candidate banks, then diagnose against the same database."""

from collections import Counter, defaultdict
from dataclasses import replace

from . import read, require, sha, write


def solve(job):
    from . import bird_candidates
    from .query import SEPARATOR, catalog, tasks, write_predictions

    require(job.case == "r48" and not job.live, "Grounded replay is offline")
    prior = replace(job, case="r47", out=job.pred / "incumbent")
    prior.pred.mkdir(parents=True)
    proof = bird_candidates.solve(prior)
    original = prior.pred / "predict_dev.json"
    previous = read(original)
    home = job.delivery / "bird-r27-ds-four-hour-v1"
    databases = catalog(home)
    by_db = defaultdict(list)
    for row in tasks("all", home):
        by_db[row["db"]].append(row)

    # The pinned SQLite build is bound by the original candidate reader.
    import sqlite3

    from sqlglot.errors import SqlglotError

    from ..algorithms.sql_grounding import QueryGrounder

    counters = Counter()
    changes = {}
    output = {}
    for name, items in by_db.items():
        meta = databases["dev/" + name]
        engine = QueryGrounder(meta, (row["question"] for row in items))
        for row in items:
            key = str(row["qid"])
            sql, db = previous[key].rsplit(SEPARATOR, 1)
            require(db == name, "Mismatched question and database")
            candidate = sql
            try:
                suggestions = engine.alternatives(
                    row["question"], sql, row["evidence"] or ""
                )
            except (
                sqlite3.Error,
                SqlglotError,
                TypeError,
                ValueError,
                RecursionError,
                UnicodeError,
                OverflowError,
            ) as exc:
                # R47 was previously validated. A read failure never authorizes a different SQL.
                engine.verify()
                counters["retained_after_probe_error"] += 1
                changes[key] = dict(action="retained", error=type(exc).__name__)
            else:
                if suggestions:
                    pick = suggestions[0]
                    candidate = pick.sql
                    changes[key] = dict(
                        action=pick.kind,
                        evidence=pick.evidence,
                        before=pick.original_columns,
                        after=pick.proposed_columns,
                        proposals=len(suggestions),
                    )
                    counters[pick.kind] += 1
            output[key] = candidate + SEPARATOR + name
        engine.verify()
        print("Reviewed", name, len(items), flush=True)
    require(len(output) == len(previous) == 1534, "Incomplete BIRD candidate bank")
    write_predictions(job.pred / "predict_dev.json", output)
    write(
        job.pred / "review.json",
        dict(parent=sha(original), counters=counters, changes=changes),
    )
    return dict(
        calls=0,
        tasks=len(output),
        changed=sum(output[k] != v for k, v in previous.items()),
        upstream=proof["candidate_pools"],
        full=True,
        split="dev",
        observations=counters,
        sqlite=sqlite3.sqlite_version,
        conditions="Tuned public Dev only. Rebuilt frozen candidate pools plus local checks. No fresh LLM inference or hidden Test.",
    )
