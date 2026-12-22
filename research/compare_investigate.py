"""Compare two fixed five-run Nexus Investigate cohorts after grading, offline.

Reads each run's own predictions, call transcripts and verdicts. It neither
imports a judge nor sends a model request. Reports missing provider receipts
instead of dropping those positions. This cannot build a submission bundle.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from statistics import mean

from nexus.bench import pinned, read, require, write
from nexus.bench.dab_native import INVENTORY
from nexus.bench.dab_verify import selection
from nexus.bench.investigate import COMMIT, cases
from nexus.bench.model import wire_hash
from nexus.bench.receipts import verify


def _hash(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _calls(root, info, seen):
    calls, settings = {}, set()
    for path in sorted((root/"calls").glob("*-receipt.json")):
        record = read(path)
        uid = record["id"]
        require(uid not in seen, "Repeated request ID")
        seen.add(uid)
        payload = read(path.with_name(path.name.replace("-receipt", "-request")))
        require(wire_hash(payload) == record["payload_sha256"], "Changed model payload")
        messages = payload.pop("messages")
        settings.add(json.dumps(payload, sort_keys=True))
        require(payload["model"] == info["model_requested"] and messages[1]["role"] == "user",
                "Different model or input roles")
        if record["state"] == "ok":
            require(record["returned"] == info["models_returned"][0], "Unexpected model reply")
        question = json.loads(messages[1]["content"])["request"]
        calls[uid] = (record["task"], _hash(question), record["state"])
    require(len(settings) == 1 and len(calls) == info["calls"], "Mixed budgets or incomplete calls")
    require(sum(state != "ok" for _, _, state in calls.values()) == info["missing_receipts"],
            "Unaccounted missing receipts")
    return calls, settings.pop()


def _score(rows):
    """Rows map (dataset, query) to per-position 0/1s. Average within each domain first."""
    domains = {}
    for d in sorted({d for d, _ in rows}):
        domains[d] = mean(mean(bits) for (name, _), bits in rows.items() if name == d)
    return mean(domains.values()), domains


def _trial(root, seen, catalog_audit=None):
    require(not root.with_name(root.name + "-nonofficial.json").exists(),
            "Keep diagnostic interventions separate from primary trials")
    status = verify(root, "investigate")
    require(status["mode"] == "live" and status["checked_transcripts"] and status["case"] == "evidence",
            "Need a full, sealed live evidence run")
    report = read(root/"score.json")
    seal = read(root/"seal.json")
    info = seal["result"]
    require(info["commit"] == COMMIT and info["inventory_sha256"] == INVENTORY and
            info["source_kind"] == "native" and info["source_preparation"] == "evidence" and
            info["hints"] and info["tuned"] and len(info["models_returned"]) == 1,
            "Unexpected dataset, mode or model history")
    calls, options = _calls(root, info, seen)
    verdicts = read(root/report["scoring_dir"]/"verdicts.json")
    answers = [json.loads(line) for line in (root/"predictions/answers.jsonl").read_text("utf8").splitlines()]
    cohort = cases("evidence")
    require(len(cohort) == info["queries"] == report["result"]["queries"] == len(answers) == len(verdicts),
            "Incomplete task roster")
    rows, fingerprint, stats, profiles = {}, {}, Counter(), set()
    for (d, q), answer, judge in zip(cohort, answers, verdicts, strict=True):
        trace = read(pinned(root/"predictions"/f"{d}-{q}.json", answer["trace_sha256"]))
        require(all((item["dataset"], int(item["query"])) == (d, q) for item in (trace, answer, judge)) and
                judge["official_commit"] == trace["commit"] == COMMIT and
                judge["trace_sha256"] == answer["trace_sha256"] and
                answer["answer"] == trace["answer"] and judge["answer_sha256"] == _hash(answer["answer"]),
                "Wrong order, trace or judged answer")
        require(trace["native"] and trace["hints"] and trace["tuned"] and
                1 <= len(trace["steps"]) <= info["max_per_query"], "Invalid trial configuration")
        # R14 predates named source preparation profiles.
        profiles.add(trace["source_preparation"]["library"].get("profile", "legacy"))
        require("controlled-without-facts" not in profiles and len(profiles) == 1,
                "Disabled-fact intervention in primary trials")
        requests = [calls.pop(step["request_id"]) for step in trace["steps"]]
        require(len({(key, body) for key, body, _ in requests}) == 1 and
                requests[0][0] == f"{d}:{q}", "Inconsistent question text")
        chosen = selection(trace)
        require(chosen is None or requests[chosen][2] == "ok", "Unreceipted chosen query")
        require(type(judge["pass"]) is bool and (not judge["pass"] or chosen is not None),
                "Invalid verdict")
        rows[d, q] = [int(judge["pass"])]
        if catalog_audit is not None:
            catalog_audit.observe((d, q), trace, chosen, judge["pass"])
        fingerprint[d, q] = (requests[0][1], tuple(trace["snapshot"]), judge["validator_sha256"],
                             judge["scoring_manifest_sha256"])
        stats["correct" if judge["pass"] else "empty" if chosen is None else "incorrect"] += 1
    require(not calls and stats["correct"] == report["result"]["passes"] and
            stats["empty"] == len(rows)-info["answers"] and
            isclose(_score(rows)[0], report["result"]["stratified_pass_at_1"]),
            "Unmatched calls or inconsistent score")
    stats.update({k: info[k] for k in ("calls", "prompt_tokens", "completion_tokens", "missing_receipts")})
    protocol = (seal["python"], seal["max_calls"], info["max_per_query"], info["models_returned"][0], options)
    identity = (seal["engine"], report["engine"], info["session_sha256"], profiles.pop())
    return rows, fingerprint, stats, protocol, identity, report["seal_sha256"]


class CatalogAudit:
    """Compare authorized relation names, not values or judgments about alternative plans."""

    def __init__(self):
        self.tables = {}
        self.statements = {}

    def observe(self, key, trace, chosen, correct):
        from nexus.algorithms.sql_checks import checked_select

        catalog = trace["source_preparation"]["observed_catalog"]
        names = frozenset(name.casefold() for name in catalog)
        require(names == self.tables.setdefault(key, names), "Unstable relation catalog within cohort")
        rows = self.statements.setdefault(key, [])
        if chosen is not None:
            # Parse the submitted SELECT only. No replay, no result substitution.
            sql = trace["steps"][chosen]["action"]["sql"]
            sources = {name.casefold() for name in checked_select(sql, "duckdb", catalog)}
            rows.append((sources, correct))

    def compare(self, later):
        require(self.tables.keys() == later.tables.keys(), "Unmatched catalog audit")
        changed = []
        for key, names in self.tables.items():
            removed = names - later.tables[key]
            added = later.tables[key] - names
            if not (removed or added):
                continue
            affected = [(refs & removed, ok) for refs, ok in self.statements[key] if refs & removed]
            changed.append(dict(dataset=key[0], query=key[1], hidden=sorted(removed), added=sorted(added),
                                hidden_used=sorted(set().union(*(r for r, _ in affected))),
                                affected=len(affected), affected_correct=sum(ok for _, ok in affected)))
        return dict(check="relation_names_only", changed_questions=len(changed),
                    affected=sum(x["affected"] for x in changed),
                    affected_correct=sum(x["affected_correct"] for x in changed), changes=changed)


def _cohort(roots, seen, catalog_audit=None):
    require(len(roots) == 5, "Pass five separate trial folders for each version")
    runs = [_trial(root, seen, catalog_audit) for root in roots]
    _, source, _, protocol, version, _ = runs[0]
    require(len({run[-1] for run in runs}) == len(runs), "Reused trial")
    require(all(run[1] == source and run[3] == protocol and run[4] == version for run in runs),
            "Mixed inputs, models or code versions in cohort")
    rows = {key: [run[0][key][0] for run in runs] for key in source}
    rate, domains = _score(rows)
    result = dict(engine=version[0], seal_sha256=[run[-1] for run in runs],
                  stratified_pass_at_1=rate, domains=domains,
                  all_five=sum(sum(v) == 5 for v in rows.values()), all_missed=sum(not any(v) for v in rows.values()),
                  per_run=[_score(run[0])[0] for run in runs], totals=dict(sum((run[2] for run in runs), Counter())))
    return rows, source, protocol, result


def compare(before, after, *, check_catalog=False):
    seen = set()
    prior_catalog = CatalogAudit() if check_catalog else None
    new_catalog = CatalogAudit() if check_catalog else None
    old, source, protocol, previous = _cohort(before, seen, prior_catalog)
    new, other, next_protocol, current = _cohort(after, seen, new_catalog)
    require(set(previous["seal_sha256"]).isdisjoint(current["seal_sha256"]), "Reused trial across cohorts")
    require(source == other and protocol == next_protocol, "Question, snapshot, judge or model settings differ")
    changes = [dict(dataset=d, query=q, before=sum(old[d, q]), after=sum(new[d, q]),
                    delta=sum(new[d, q])-sum(old[d, q])) for d, q in old]
    extra = {"catalog": prior_catalog.compare(new_catalog)} if check_catalog else {}
    return dict(scope="local_diagnostic_only", submitted=False, commit=COMMIT, model=protocol[3],
                options=json.loads(protocol[4]), positions_each=len(old)*5, before=previous, after=current,
                delta_pp=100*(current["stratified_pass_at_1"]-previous["stratified_pass_at_1"]),
                improved=sum(c["delta"] > 0 for c in changes), regressed=sum(c["delta"] < 0 for c in changes),
                unchanged=sum(c["delta"] == 0 for c in changes), changes=changes, **extra)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after"):
        parser.add_argument("--"+name, required=True, type=Path, nargs=5, metavar="RUN")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--check-catalog", action="store_true",
                        help="Check for table names removed from previously valid queries, without executing them")
    args = parser.parse_args()
    roots = [root.resolve(strict=True) for root in args.before+args.after]
    require(not args.out.exists() and not any(args.out.resolve().is_relative_to(p) for p in roots),
            "Use a new report outside the trial directories")
    result = compare(args.before, args.after, check_catalog=args.check_catalog)
    write(args.out, result)
    print(f"Local only. Change {result['delta_pp']:+.2f} pp. "
          f"Improved {result['improved']}, regressed {result['regressed']}, unchanged {result['unchanged']}.")
    print("Missing receipts (before / after):",
          *(result[k]["totals"].get("missing_receipts", 0) for k in ("before","after")))
    if args.check_catalog:
        print("Previously correct queries depending on hidden names:", result["catalog"]["affected_correct"])


if __name__ == "__main__":
    main()
