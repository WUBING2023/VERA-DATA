"""Generate BIRD answers from unlabeled questions and frozen SQLite files.

Inspect the dry manifest first. The only network adapter is the official DeepSeek
endpoint. No relay, no gold inputs, no stored candidates and no automatic retries.
"""

from __future__ import annotations

import argparse
import hashlib
from importlib.resources import files
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing

import httpx

from nexus.algorithms.sql_grounding import adaptive
from nexus.algorithms.sql_grounding.observations import active_journal, verify_snapshot
from nexus.algorithms.sql_grounding.generation import safe_public
from nexus.algorithms.sql_grounding.shape_index import MASK_DIGEST
from nexus.bench import require, sha, protect_solver
from nexus.bench.bird_journal import Journal
from nexus.bench.model import wire_hash
from nexus.bench.query import write_predictions, SEPARATOR

ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"


def unique(pairs):
    data = {}
    for k, v in pairs:
        require(k not in data, "Duplicate JSON key")
        data[k] = v
    return data


def load(path):
    require(
        path.is_file() and path.stat().st_size <= 32 * 1024**2,
        "Expected a small JSON file",
    )
    raw = path.read_bytes()
    return json.loads(
        raw.decode("utf-8-sig"), object_pairs_hook=unique
    ), hashlib.sha256(raw).hexdigest()


def table_catalog(path):
    require(path.is_file() and not active_journal(path), "Incomplete SQLite snapshot")
    fp = sha(path)
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {}
        objects = db.execute(
            "SELECT name,type,sql FROM sqlite_schema WHERE type IN ('view','table') ORDER BY name"
        )
        for tab, kind, ddl in objects:
            if tab.casefold().startswith("sqlite_"):
                continue
            require(
                kind == "table"
                and ddl
                and not re.search(r"(?i)\bvirtual\s+table\b", ddl),
                "Only ordinary SQLite tables are allowed",
            )
            require(safe_public(tab), "Table name blocked")
            cols = [
                [x[1], x[2], x[5]]
                for x in db.execute("SELECT * FROM pragma_table_info(?)", (tab,))
            ]
            refs = [
                [x[0], x[1], x[3], x[2], x[4]]
                for x in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (tab,))
            ]
            require(
                cols and all(safe_public(c) for c, _, _ in cols),
                "Column blocked or missing",
            )
            tables[tab] = dict(cols=cols, fk=refs)
    value = dict(path=str(path), sha256=fp, tables=tables)
    verify_snapshot(value)
    return value


def matching(root, name):
    require(re.fullmatch("[A-Za-z0-9_-]{1,128}", name), "Unsafe database identifier")
    # Programmatic callers can pin several separately mounted, authorized roots.
    # Never interpret paths found inside question or catalogue documents.
    if isinstance(root, dict):
        require(name in root, "No authorized mount for this database")
        root = root[name]
    root = root.resolve(strict=True)
    path = (root / name / (name + ".sqlite")).resolve(strict=True)
    require(path == root / name / (name + ".sqlite"), "Snapshot must not be redirected")
    return path


def _code():
    """Hash package resources. A path under an unextracted wheel is not a filesystem directory."""

    def digest(file):
        return hashlib.sha256(file.read_bytes()).hexdigest()

    source = files("nexus.algorithms.sql_grounding")
    index = {p.name: digest(p) for p in source.iterdir() if p.name.endswith(".py")}
    require("adaptive.py" in index and "nohit.py" in index, "Missing generation code")
    index["sql_checks"] = digest(files("nexus.algorithms").joinpath("sql_checks.py"))
    for key, module in (
        ("driver", "bird_fresh.py"),
        ("journal", "bird_journal.py"),
        ("bench", "__init__.py"),
        ("model", "model.py"),
        ("export", "query.py"),
    ):
        index[key] = digest(files("nexus.bench").joinpath(module))
    return index


def prepare(
    questions, root, *, catalog=None, style=None, report_plans=False, review_empty=False,
    resolve_splits=False,
):
    require(type(report_plans) is bool, "Expected a report budget flag")
    require(type(review_empty) is bool, "Expected a review budget flag")
    require(type(resolve_splits) is bool, "Expected a reasoning budget flag")
    raw, questions_sha = load(questions)
    require(type(raw) is list and raw, "Empty task roster")
    allow = {"question_id", "db_id", "question", "evidence", "difficulty"}
    by_db = defaultdict(dict)
    roster = {}
    previous = -1
    for pos, row in enumerate(raw):
        require(
            type(row) is dict
            and set(row) <= allow
            and {"question", "db_id"} <= set(row),
            "Only unlabelled BIRD inputs are accepted",
        )
        k = row.get("question_id", pos)
        require(
            type(k) is int and k > previous,
            "Expected ordered, distinct integer question IDs",
        )
        previous = k
        require(type(row["db_id"]) is str, "Invalid DB identifier")
        item = adaptive.read_question(
            {"question": row["question"], "evidence": row.get("evidence")}
        )
        require(
            all(safe_public(part or "") for part in item.values()),
            "Question contains blocked content",
        )
        by_db[row["db_id"]][k] = item
        roster[k] = item
    details, cat_sha = load(catalog) if catalog is not None else ({}, None)
    require(
        type(details) is dict and not set(details) - set(by_db),
        "Unexpected catalog database",
    )
    sources = {}
    fingerprints = {}
    for name in by_db:
        meta = table_catalog(matching(root, name))
        valid = {t: {c for c, _, _ in z["cols"]} for t, z in meta["tables"].items()}
        info = details.get(name, {})
        require(
            type(info) is dict and set(info) <= {"glossary", "notes"},
            "Unknown metadata fields",
        )
        for group in info.values():
            require(type(group) is list and len(group) <= 50000, "Excess glossary")
            for row in group:
                require(
                    type(row) is list
                    and len(row) == 3
                    and all(type(v) is str for v in row),
                    "Expected [table, column, description]",
                )
                require(
                    row[1] in valid.get(row[0], set()) and len(row[2]) <= 4096,
                    "Unbound metadata",
                )
        sources[name] = (meta, info)
        fingerprints[name] = dict(
            sha256=meta["sha256"],
            tables=len(valid),
            columns=sum(map(len, valid.values())),
        )
    if style is not None:
        require(sha(style) == MASK_DIGEST, "Unexpected masked Train archive")
    code = _code()
    reports = (
        sum(
            adaptive.reports.is_report(t["question"], t["evidence"])
            for t in roster.values()
        )
        if report_plans
        else 0
    )
    manifest = dict(
        endpoint=ENDPOINT,
        model=MODEL,
        purpose="BIRD SQL generation only, inference without training",
        protocol="SQLite read-only. Profile at most 250 local rows/table. Share schema, notes and input phrase flags, never raw records."
        + (
            " Include previous generated SQL and up to six predicate domain checks as categorical flags."
            if review_empty
            else ""
        )
        + (
            " For unresolved single votes, allow one deep reasoning call on the problem, evidence, database identifier and full physical schema."
            if resolve_splits
            else ""
        ),
        input_sha256=questions_sha,
        metadata_sha256=cat_sha,
        mask_sha256=MASK_DIGEST if style is not None else None,
        snapshot=fingerprints,
        code=code,
        count=len(roster),
        sqlite=sqlite3.sqlite_version,
        report_plans=report_plans,
        report_eligible=reports,
        review_empty=review_empty,
        resolve_splits=resolve_splits,
        max_requests=(3 + int(review_empty) + int(resolve_splits)) * len(roster) + reports,
        semantics="set",
        official_result=False,
    )
    return manifest, by_db, sources, adaptive.shape_hints(roster, style)


class OfficialFlash:
    """Usage limits are supplied by the operator. Stop on transport or model mismatch."""

    def __init__(self, client, *, token, calls, token_limit):
        require(
            0 < len(token) < 512 and not re.search(r"[\s\x00]", token),
            "Supply DEEPSEEK_API_KEY in the environment",
        )
        require(
            calls > 0 and token_limit > 0,
            "Explicit positive call and token limits required",
        )
        self._client = client
        self._token = token
        self.limit = calls
        self.calls = 0
        self.tokens = 0
        self.maximum = token_limit

    def preflight(self, body):
        require(
            body.get("model") == MODEL
            and (
                body.get("stream") is False
                or (
                    "stream" not in body
                    and body.get("thinking") == {"type": "enabled"}
                    and body.get("max_tokens") == 8192
                )
            ),
            "Unexpected model configuration",
        )
        require(
            type(body.get("max_tokens")) is int and 0 < body["max_tokens"] <= 8192,
            "Invalid output limit",
        )
        raw = json.dumps(
            body, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        # Upper-bound a UTF-8 request plus template overhead. Cancel if the allowance is too small.
        reserve = 2 * len(raw) + 8192 + body["max_tokens"]
        require(
            len(raw) <= 16384
            and self.calls < self.limit
            and self.tokens + reserve <= self.maximum,
            "Local API allowance exhausted",
        )
        return raw, reserve

    def __call__(self, stage, body):
        raw, reserve = self.preflight(body)
        self.calls += 1
        try:
            r = self._client.post(
                ENDPOINT,
                headers={
                    "Authorization": "Bearer " + self._token,
                    "Content-Type": "application/json",
                },
                content=raw,
                follow_redirects=False,
            )
            if r.status_code != 200:
                raise RuntimeError(
                    f"Official provider HTTP {r.status_code}, check usage before resuming"
                )
            data = r.json()
            model = data["model"]
            require(
                model in (MODEL, "deepseek-v4.1-flash-1214"),
                "Unexpected returned model, inspect the account",
            )
            usage = {
                k: data["usage"][k] for k in ("prompt_tokens", "completion_tokens")
            }
            require(
                all(type(n) is int and n >= 0 for n in usage.values()), "Missing usage"
            )
            self.tokens += sum(usage.values())
            require(
                self.tokens <= self.maximum and sum(usage.values()) <= reserve,
                "Unexpected provider accounting",
            )
            choice = data["choices"][0]
            stop = choice["finish_reason"]
            text = choice["message"].get("content") or ""
            require(
                isinstance(text, str) and isinstance(stop, str),
                "Malformed provider result",
            )
            return (text if stop == "stop" else ""), dict(
                usage=usage, model=model, finish=stop
            )
        except (httpx.HTTPError, TypeError, ValueError, IndexError, KeyError):
            raise RuntimeError(
                "No verifiable completion. Stop and check provider usage before retry."
            ) from None


def run(inputs, output, provider, *, journal=None):
    meta, roster, databases, hints = inputs
    if journal is not None:
        require(
            journal.api is provider and journal.scope == wire_hash(meta),
            "Journal is not authorized for this run",
        )
    output.mkdir(exist_ok=False, parents=True)
    (output / "manifest.json").write_text(
        json.dumps(meta, sort_keys=True, indent=2), "utf-8"
    )
    pred = {}
    stats = Counter()
    with (output / "trace.jsonl").open("x", encoding="utf-8") as stream:
        for name, batch in roster.items():
            db, info = databases[name]
            session = adaptive.FreshSession(
                db,
                batch,
                glossary=info.get("glossary", ()),
                notes=info.get("notes", ()),
                semantics="set",
            )

            def emit(data):
                stream.write(
                    json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n"
                )
                stream.flush()

            for k in batch:

                def generate(stage, body):
                    start = time.monotonic()
                    stamp = dict(question_id=k, stage=stage, request=wire_hash(body))
                    try:
                        if journal is None:
                            raw, receipt = provider(stage, body)
                        else:
                            raw, receipt, stamp["replayed"] = journal.call(k, stage, body)
                    except Exception as err:
                        emit(dict(**stamp, state="stopped", error=type(err).__name__))
                        raise
                    stats["calls"] += 1
                    for key in ("prompt_tokens", "completion_tokens"):
                        stats[key] += receipt.get("usage", {}).get(key, 0)
                    emit(
                        dict(
                            **stamp,
                            model=receipt["model"],
                            finish=receipt["finish"],
                            usage=receipt.get("usage"),
                            digest=hashlib.sha256(raw.encode()).hexdigest(),
                            seconds=round(time.monotonic() - start, 4),
                        )
                    )
                    return raw

                chosen = session.solve(
                    k,
                    generate,
                    hint=hints.get(k, ""),
                    report_plans=meta["report_plans"],
                    review_empty=meta["review_empty"],
                    split_database=name if meta.get("resolve_splits") else None,
                )
                pred[str(k)] = chosen.sql + SEPARATOR + name
                stats["questions"] += 1
                stats["unanswered"] += int(not chosen.sql)
                emit(
                    dict(
                        question_id=k,
                        decision=chosen.decision,
                        observations=chosen.observations,
                        applied=chosen.rules,
                        sql_sha256=hashlib.sha256(chosen.sql.encode()).hexdigest(),
                    )
                )
            session.verify()
        for db, _ in databases.values():
            verify_snapshot(db)
    require(len(pred) == meta["count"], "Incomplete, no final export")
    write_predictions(output / "predict.json", pred)
    proof = dict(
        stats,
        manifest=wire_hash(meta),
        predictions=sha(output / "predict.json"),
        trace=sha(output / "trace.jsonl"),
        local_generation_only=True,
        submitted=False,
    )
    if journal is not None:
        proof["journal"] = journal.stats()
    (output / "run.json").write_text(
        json.dumps(proof, sort_keys=True, indent=2), "utf-8"
    )
    if journal is not None:
        journal.finish(proof)
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--questions", required=True, type=Path)
    parser.add_argument("--db-root", required=True, type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--train-masks", type=Path)
    parser.add_argument(
        "--report-plans",
        action="store_true",
        help="Allow one additional, validated multi-step plan per long request",
    )
    parser.add_argument(
        "--review-empty",
        action="store_true",
        help="Opt into one bounded diagnostic request for an empty, all-null or scalar zero output",
    )
    parser.add_argument("--approve")
    parser.add_argument(
        "--resolve-splits",
        action="store_true",
        help="Allow one independent schema-only reasoning query on unresolved votes",
    )
    progress = parser.add_mutually_exclusive_group()
    progress.add_argument("--journal", type=Path, help="New, private, local receipt file")
    progress.add_argument("--resume-journal", type=Path, help="Resume this exact unfinished run")
    parser.add_argument(
        "--accept-missing", action="store_true",
        help="After billing review, count an unsettled attempt in full and never retry it",
    )
    parser.add_argument("--max-calls", type=int, default=0)
    parser.add_argument("--max-tokens", type=int, default=0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    require(
        not args.accept_missing or (args.resume_journal and args.approve),
        "A missing receipt can only be acknowledged on an approved resume",
    )
    protect_solver(
        "/gold/",
        "dev_gold",
        "_scores.json",
        "/annotations/",
        "/judged/",
        "/verdicts/",
        "predict_dev.json",
    )
    inputs = prepare(
        args.questions,
        args.db_root,
        catalog=args.catalog,
        style=args.train_masks,
        report_plans=args.report_plans,
        review_empty=args.review_empty,
        resolve_splits=args.resolve_splits,
    )
    grant = wire_hash(inputs[0])
    if args.approve is None:
        print(
            json.dumps(
                dict(dry_run=True, approval_digest=grant, manifest=inputs[0]), indent=2
            )
        )
        return
    require(
        grant == args.approve,
        "Approval does not match these exact inputs, endpoint and code",
    )
    require(
        args.out is not None and not args.out.exists(),
        "Choose a fresh output directory",
    )
    with httpx.Client(timeout=90.0, trust_env=False, follow_redirects=False) as http:
        provider = OfficialFlash(
            http,
            token=os.environ.get("DEEPSEEK_API_KEY", ""),
            calls=args.max_calls,
            token_limit=args.max_tokens,
        )
        private = args.journal or args.resume_journal
        if private is None:
            result = run(inputs, args.out, provider)
        else:
            with Journal(
                private, inputs[0], provider,
                resume=args.resume_journal is not None, accept_missing=args.accept_missing,
            ) as journal:
                result = run(inputs, args.out, provider, journal=journal)
        print(json.dumps(result))


if __name__ == "__main__":
    main()
