"""R49/R51/R53 public BIRD Dev. Typed evidence plus a frozen independent-view portfolio.

This is a research replay. A candidate bundle contains proposal SQL only.
The driver builds the incumbent, executes queries and selects on the pinned
database in the solver process. It never loads cached correctness feedback.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, replace
from hashlib import sha256
import json

from . import protect_solver, read, require, sha, write

SNAPSHOT = "fe6ebdf84cdf4badde948988e9550512e782defcc35174aa4e16cccdeb9e83fc"
DIRECT = frozenset({"ask", "native", "review", "schema", "nexus", "chess", "c"})
VIEWS = frozenset(
    {
        "focused_minimal",
        "focused_maximal",
        "full_minimal",
        "full_maximal",
        "focused_fused",
    }
)
FINAL = frozenset({"final_0", "final_1", "final_2"})


def binding(row):
    context = [row["question"], row["evidence"], row["db"]]
    raw = json.dumps(context, separators=(",", ":"), ensure_ascii=False).encode()
    return sha256(raw).hexdigest()


def proposals(record, row):
    from ..algorithms.sql_grounding.committee import Candidate
    from .query import SEPARATOR

    require(
        isinstance(record, dict) and set(record) == {"db", "request", "slots"},
        "Expected unscored proposals only",
    )
    require(
        record["db"] == row["db"] and record["request"] == binding(row),
        "Changed request",
    )
    slots = record["slots"]
    require(
        isinstance(slots, dict) and set(slots) <= DIRECT | VIEWS | FINAL,
        "Unrecognized candidate origin",
    )
    result = []
    for key, sql in sorted(slots.items()):
        require(
            isinstance(sql, str) and 0 < len(sql) <= 24000 and SEPARATOR not in sql,
            "Bad proposal or export separator",
        )
        stage = "draft" if key in VIEWS else "final" if key in FINAL else "direct"
        result.append(Candidate(key, key if stage == "direct" else "ask", sql, stage))
    return result


def family_proposals(record, row):
    """Decode three unscored siblings. Never accept decision hints or votes."""
    from ..algorithms.sql_grounding.families import GenerationViews
    from .query import SEPARATOR

    require(
        isinstance(record, dict)
        and set(record) == {"db", "request", "slots", "variants"},
        "Expected plain proposals with exactly three related generations",
    )
    siblings = record["variants"]
    require(
        type(siblings) is list
        and len(siblings) == 3
        and all(
            isinstance(s, str) and len(s) <= 24000 and SEPARATOR not in s
            for s in siblings
        ),
        "Invalid sibling SQL",
    )
    rest = {k: v for k, v in record.items() if k != "variants"}
    independent = proposals(rest, row)
    require("c" not in rest["slots"], "Only one slot for the generation family")
    return independent, GenerationViews("c", *siblings)


def validate(home, roster, metadata, *, families=False):
    require(home and home.is_dir(), "Supply a frozen proposal directory with --data")
    index_path = home / "index.json"
    path = home / "proposals.json"
    for p in [index_path, path]:
        require(
            not p.is_symlink() and p.is_file() and p.stat().st_size < 256_000_000,
            "Expected a regular, bounded file",
        )
    manifest = read(index_path)
    fingerprint = sha(path)
    require(manifest["sha256"] == fingerprint, "Candidate manifest mismatch")
    bundle = read(path)
    require(
        set(bundle) == {"protocol", "version", "dbs", "source", "rows"}
        and bundle["protocol"]
        == ("sqlite/families/1" if families else "sqlite/views/1")
        and bundle["version"] == SNAPSHOT,
        "Unknown proposal protocol",
    )
    require(
        bundle["dbs"]
        == {r["db"]: metadata["dev/" + r["db"]]["sha256"] for r in roster},
        "Source revisions differ",
    )
    require(
        set(bundle["rows"]) == {str(r["qid"]) for r in roster},
        "Incomplete candidate roster",
    )
    require(sha(path) == fingerprint, "Proposal bundle changed")
    return fingerprint, bundle["rows"]


def solve(job):
    from . import bird_grounded
    from .query import SEPARATOR, catalog, tasks, write_predictions

    require(
        job.case in ("r49", "r51", "r53") and not job.live,
        "Portfolio replay is offline",
    )
    grouped = job.case == "r53"
    protect_solver(
        "/gold/",
        "/dev_gold",
        "/judged/",
        "/verdicts/",
        "/validation/",
        "_scores.json",
        "/local-official-dev-format/",
        "/official-train-annotation",
        "/checks/bird-verdicts.csv",
    )
    home = job.delivery / "bird-r27-ds-four-hour-v1"
    roster = tasks("all", home)
    metadata = catalog(home)
    digest, raw = validate(job.data, roster, metadata, families=grouped)
    train = (
        job.delivery
        / "bird23-filtered-train-examples-v1"
        / "train-00000-of-00001.jsonl"
    )
    if job.case in ("r51", "r53"):
        require(
            not train.is_symlink()
            and train.is_file()
            and train.stat().st_size <= 64 * 1024**2
            and sha(train)
            == "2ee64aa593e1adc59be7d5b9ce2395372a8ee27fdd94a3fb4d2fe09f3cd34bc8",
            "The structural selector requires the pinned, disjoint public BIRD filtered Train release",
        )
    trial = replace(job, case="r48", out=job.pred / "grounded")
    trial.pred.mkdir(parents=True)
    evidence = bird_grounded.solve(trial)
    prior = read(trial.pred / "predict_dev.json")
    upstream = read(trial.pred / "incumbent/predictions/predict_dev.json")
    # Wait until the pinned SQLite runtime has been bound.
    from ..algorithms.sql_grounding.committee import QueryPortfolio

    roles = None
    fit = None
    if job.case in ("r51", "r53"):
        import sqlite3
        from sqlglot.errors import SqlglotError
        from ..algorithms.sql_grounding.role_prior import fit_roles
        from ..algorithms.sql_grounding.label_binding import literal_case

        roles, fit = fit_roles(train, roster)

    counts = Counter()
    by_db = defaultdict(list)
    for row in roster:
        by_db[row["db"]].append(row)
    final, notes = {}, {}
    for name, items in by_db.items():
        with QueryPortfolio(
            metadata["dev/" + name], semantics="set", seconds=6
        ) as committee:
            for row in items:
                k = str(row["qid"])
                sql, db = prior[k].rsplit(SEPARATOR, 1)
                require(name == db, "Different source for incumbent")
                if grouped:
                    plans, siblings = family_proposals(raw[k], row)
                else:
                    plans, siblings = proposals(raw[k], row), None
                try:
                    result = committee.compare(
                        sql,
                        plans,
                        locked=prior[k] != upstream[k],
                        shape_prior=roles[k] if roles is not None else None,
                        variants=siblings,
                    )
                except ValueError as exc:
                    if str(exc) != "Invalid or unauthorized incumbent":
                        raise
                    # Only the sealed historical incumbent can survive a rejected
                    # comparison. No new SQL is executed or authorized here.
                    notes[k] = {"action": "comparison_unavailable"}
                    final[k] = prior[k]
                else:
                    notes[k] = asdict(result)
                    notes[k].pop("sql")
                    answer = result.sql
                    if roles is not None:
                        try:
                            fix = literal_case(
                                answer,
                                row["question"],
                                row["evidence"],
                                metadata["dev/" + name],
                            )
                        except (
                            sqlite3.Error,
                            SqlglotError,
                            ValueError,
                            TypeError,
                            RecursionError,
                            OverflowError,
                            UnicodeError,
                        ) as err:
                            notes[k]["binding_check"] = type(err).__name__
                        else:
                            if fix:
                                answer = fix.sql
                                notes[k]["binding_check"] = fix.support
                                notes[k]["transformation"] = fix.kind
                    final[k] = answer + SEPARATOR + name
                counts[notes[k]["action"]] += 1
        print("Compared", name, len(items), flush=True)
    require(len(final) == len(roster) == 1534, "Missing predictions")
    require(sha(job.data / "proposals.json") == digest, "Changed portfolio")
    write_predictions(job.pred / "predict_dev.json", final)
    write(job.pred / "votes.json", dict(sha256=digest, decisions=notes, train=fit))
    return dict(
        calls=0,
        tasks=len(final),
        changed=sum(final[k] != prior[k] for k in final),
        full=True,
        split="dev",
        policy="set",
        actions=counts,
        prior=evidence,
        proposals_sha256=digest,
        structural_model=fit,
        conditions="Public Dev 1106, tuned. Replayed upstream generators, fresh local execution, no hidden Test.",
    )
