"""Rebuild the R47 decision stage from four frozen, pre-selection SQL candidate pools.

This is an exposed Dev policy. It has no access to final decisions, reference SQL or
scoring outputs. It is not a new language-model run.
"""
from collections import Counter
import sys

from . import pinned, protect_solver, read, require, source_hash, write

POOLS = {
    "BASELINE": "5e095f0cf4315415bd8fbd91dc2406580728d27a35b0e2299d3d96dfaa145137",
    "NUMERIC": "744c0b305b1dececdf7569ffb21f38f05432f0393d2c3f0f0527756efc817d36",
    "TERMINAL": "9dd34b776cabde5652a913a5eccc47e3c42348b1c5fa3d49bccf5ca5af031bad",
    "LONG_SPEED": "9a8faf00d96d806687d45df1b032f03c2510851e629ef7657df01a2fb48b1cf3",
}


def selector(job):
    from .query import checked_select
    home = job.delivery/"bird-r47-full-dev-sprint"
    for root, expected in ((home, "e7b06a72a94c09ab2b887dcb0e183e587ae171ad96712bdfa2b2fdd03d1fa2fe"),
                           (job.delivery/"bird-r45-typed-plan-transfer",
                            "ee4bdc404a384aa4f12d35dfcd2a1c10c2001b434e8f1be317800f8fc38b90ce")):
        require(source_hash(root.glob("*.py"), root) == expected, "Unexpected BIRD solver code")
    sys.path.insert(0, str(home))
    import identity47

    def protect(task, incumbent, candidate, db, frozen=False):
        from sqlglot.errors import SqlglotError
        if not candidate or incumbent == candidate:
            return candidate, {}
        checked_select(candidate, "sqlite", db["tables"], schema="main", frozen_sqlite=frozen)
        try:
            checked_select(incumbent, "sqlite", db["tables"], schema="main", frozen_sqlite=frozen)
        except (SqlglotError, ValueError) as exc:
            # An empty/truncated alternative cannot overrule a valid proposal.
            # Never execute it, including through the identity guards.
            if not frozen:
                raise
            return candidate, dict(skipped_prior=type(exc).__name__)
        from .identity_adapter import repair_key, repair_count
        key = repair_key(task, incumbent, candidate, db, identity47)
        count = repair_count(task, incumbent, candidate, db, identity47)
        if key or count:
            return incumbent, dict(lookup_identity=key, count_identity=count)
        return candidate, {}
    return protect


def merge(old, typed, terminal, faster):
    """R47 physical_complete_speed. No selection by score."""
    require(typed == old or terminal == old, "Conflicting typed and execution corrections")
    if faster != typed:
        require(terminal == old, "Competing execution corrections")
        return faster
    return typed if terminal == old else terminal


def solve(job):
    from .query import tasks, catalog, SEPARATOR, write_predictions
    require(not job.live and job.case == "r47", "R47 uses frozen upstream candidates")
    protect_solver("/gold/", "/dev_gold", "/validation/", "/verdicts/", "/per_question", "_scores.json",
                   "/r47_final_", "/r47_release_joint_", "/r47_entity_identity_", "/r47_frozen_best_",
                   "/local-official-dev-format/", "/r47_exported_", "/official-train-annotation")
    home = job.delivery/"bird-r47-full-dev-sprint"
    source = job.delivery/"bird-r27-ds-four-hour-v1"
    roster, databases = tasks("all", source), catalog(source)
    select = selector(job)
    pools = {}
    for kind, expected in POOLS.items():
        rows = read(pinned(home/f"R47_{kind}_PREDICTIONS.json", expected))["rows"]
        data = {item["key"]: item for item in rows}
        require(len(rows) == len(data) == 1534, "Incomplete candidate pool")
        pools[kind] = data
    out, evidence, verified = {}, {}, set()
    counts = Counter()
    for row in roster:
        name, key = row["db"], row["key"]
        db = databases["dev/"+name]
        if name not in verified:
            pinned(db["path"], db["sha256"])
            verified.add(name)
        choices = {}
        for kind in pools:
            record = pools[kind][key]
            require((record["db"], record["db_sha"], record["qid"]) == (name, db["sha256"], row["qid"]),
                    "Query and candidate databases do not match")
            choices[kind] = record["choices"]
        incumbent = choices["BASELINE"]["r45"]
        typed = choices["NUMERIC"]
        candidate = merge(typed["incumbent"], typed["format_and_numeric"],
                          choices["TERMINAL"]["terminal"], choices["LONG_SPEED"]["optimized"])
        chosen, proof = select(row, incumbent, candidate, db, frozen=True)
        require(chosen and SEPARATOR not in chosen, "Invalid BIRD candidate")
        counts.update(compared=int(incumbent != candidate), skipped_prior=int(bool(proof.get("skipped_prior"))),
                      kept_distinct=int(bool(proof.get("count_identity"))),
                      retained_key=int(bool(proof.get("lookup_identity"))), final_changes=int(chosen != incumbent))
        if proof:
            evidence[key] = proof
        out[str(row["qid"])] = chosen+SEPARATOR+name
    write_predictions(job.pred/"predict_dev.json", out)
    write(job.pred/"guard.json", dict(counts=counts, evidence=evidence))
    return dict(calls=0, tasks=len(out), full=True, split="dev", candidate_pools=POOLS, **counts,
                conditions="R47 tuned Dev policy. Frozen upstream model candidates, fresh selection and validation.")
