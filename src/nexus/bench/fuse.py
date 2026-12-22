"""MaDI 062058d. Recompute fusion from frozen pre-fusion artifacts, never saved answers.

Each use case gets a separate interpreter: the original packages have module caches,
CPU-affinity settings and independently trained policies. No test feedback is consumed.
"""
import csv
import gc
import gzip
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic

from . import pinned, protect_solver, read, require, sha, source_hash, write


DOMAINS = ("games", "companies", "music", "products", "papers")
TIERS = ("base", "easy", "medium", "hard")
REVISION = "062058d09c8abd97026e6d4e9908b433753f58d3"
CODE = "a2030017c95866ece3b4fd4ca4ec05dacc00c33fc8c393a82f4b13852f7341ac"
GRAPH = {"games": "e06bed9af0252ccda6ff39e4472c17d0c7d04bbdd336c484659d157a8087c332",
         "companies": "0d9c99f0bc13673ba460cfb6e45cd31409d6ceeb836d4c5b375867cbe36d3783"}
MAPPING = dict(zip(TIERS, (
    "c2e49133a3c0a8a24f11cb6f9d241d0cfda1de77347ba31f1ba01b88cfe9568e",
    "73035db417be71a314d164a37fc5ee2b179be1dfd106ec103952b19b565fcf24",
    "11ad10156bf7abb7103f823a06e67b7ad44ae65f231a51895fd31df5821b20bd",
    "8d21c6125701cb0ea275dece4920bb18fda0f58ce5dd05750b0aad66aa24326c",
), strict=True))


def cases(selector):
    selected = "games/base" if selector == "default" else selector
    items = [f"{d}/{t}" for d in DOMAINS for t in TIERS if selected in ("all", d, f"{d}/{t}")]
    require(bool(items), "Choose all, a domain or domain/tier")
    return items


def _init(project):
    source = project/"deliverables/frozen-author-pair-20261123"
    require(source_hash(source.glob("*.py"), source) == CODE, "Restore the frozen MaDI research programs")
    sys.path.insert(0, str(source))
    import run_pydi_cpu_comparison as runner
    require(runner.pair.MADI == REVISION, "MaDI revision mismatch")
    sys.path[:0] = [str(runner.STUDY), *(str(runner.pair.UP/x/"scoring") for x in ("madi", "pydi")),
                    *[str(p) for p in runner.pair.RUNTIME if p.name in ("public-eval", "native-eval", "python")]]
    sys.modules["numexpr"] = sys.modules["bottleneck"] = None
    sys.addaudithook(runner.pair.guard_network)
    return runner


def _company_records(case, root):
    """Use the original country and currency parsers on the inferred raw columns."""
    import pandas as pd
    from source_only_pair_1202 import native, check
    plan = read(pinned(root/"numeric-fusion-1202/plan.json",
                       "1d3fcd25451141ae7e3f28b873c1b39517c34c83d28d4ab605b2ccde98ffbb10"))
    sources = read(pinned(root/"companies-source-1202-v1/plan.json",
                          "9e1027e941ee2418014b51019c948e6f8e16896c15923f7a37c083256be1fa84"))
    tax = read(check(plan["evidence"]))["cases"][case]
    nums = read(check(plan["numbers"]))["cases"][case]
    records, mods, ptr = native(case, sources)
    binding = read(check(ptr))["role_binding"]
    for pool in (tax["added"], nums["added"]):
        for source, fields in pool.items():
            raw = pd.read_csv(check(tax["inputs"][source]), dtype=str, keep_default_na=False)
            for role, spec in fields.items():
                require(role in {"country", "revenue", "assets"} and role not in binding[source],
                        "Unexpected supplementary role")
                for rid, text in raw[[binding[source]["id"], spec["column"]]].itertuples(index=False, name=None):
                    record = records[rid]
                    require(record.source == source, "Source mismatch")
                    setattr(record, "raw_"+role, text or None)
                    if role == "country":
                        record.country, record.country_method = mods["country"].resolve(text or None)[:2]
                    else:
                        value = mods["s2_normalize"].money_value(text or None, role, source)
                        for suffix, key in (("", "v"), ("_tier", "tier"), ("_cands", "cands")):
                            setattr(record, role+suffix, value[key])
    return records, mods


def _relink(case, root, folder, runner):
    import pandas as pd
    import companies_graph_pair_1202 as company
    from itertools import combinations
    domain, tier = case.split("/")
    plan = read(pinned(root/(domain+"-graph-matched-1202-v1")/"plan.json", GRAPH[domain]))
    refs = plan["cases"][case]
    table = pd.read_csv(runner.check(refs["nexus"]["members"]), dtype=str)
    own, _ = company.B.index_clusters(table)
    base, p4 = [company.pairs(refs[x]["relations"]) for x in ("nexus", "p4")]
    if domain == "games":
        import games_graph_pair_1202 as games
        task = read(pinned(root/"games-source-1202-v1/plan.json",
                           "d3cf669504825c895fb4aebe8928e2f81c0504af1276e56aa7092c71a6ddd8e2"))["cases"][case]
        mapping = pinned(root/f"example-fusion-1202/games-{tier}-sm.csv", MAPPING[tier])
        task["task"]["donor"] = {"mapping": {str(mapping): MAPPING[tier]}}
        evidence = games.Typed(case, task)
        groups = games.graph(own, base, p4, evidence)
        sources = {rid: row["source"] for rid, row in evidence.rows.items()}

        def fuse(ids):
            return games.fuse(ids, evidence)
    else:
        records, mods = _company_records(case, root)
        from ..algorithms.fusion import partition
        groups = partition(own, base, p4, records, "author_first")
        sources = {rid: record.source for rid, record in records.items()}

        def fuse(ids):
            ordered = sorted((records[x] for x in ids), key=lambda r: (r.source, not r.native_dup, r.rid))
            votes = company.candidate(company.Members(ordered), {}, mods)
            fields = dict(votes["p4"])
            if votes["source"].get("name"):
                fields["name"] = votes["source"]["name"]
            return fields
    members = pd.DataFrame([(r, sources[r], str(i)) for i, group in enumerate(groups) for r in group],
                           columns=["record_id", "source", "cluster_id"])
    require(set(members.record_id) == set(sources), "Incomplete partition")
    with gzip.open(folder/"correspondences.csv.gz", "xt", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["id1", "id2", "score"])
        for group in groups:
            for a, b in combinations(group, 2):
                writer.writerow([a, b, max(.5, base.get((a, b), 0), p4.get((a, b), 0))])
    frame = pd.DataFrame([{"_id": str(i), **fuse(group)} for i, group in enumerate(groups)])
    return frame, members


def _music(case, folder, runner):
    import music_p4first1202 as music
    import pandas as pd
    config = read(pinned(music.SPLANS["confirm"],
                         "cb04dcbf8e65ba5a7ed8b5cc02512dfd37ca0a151e151576f3fee776fcf8f52a"))
    policy = music.Policy(case)
    graphs = {k: pd.read_csv(runner.check(v), dtype=str) for k, v in config["members"][case].items()}
    members, edges, stats = music.project(policy, graphs["p4"], graphs["nexus"])
    write(folder/"graph.json", stats)
    with gzip.open(folder/"correspondences.csv.gz", "xt", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["id1", "id2", "score"])
        writer.writerows((a, b, 1.) for a, b in edges)
    rows = []
    for group, ids in music.grouped(members).items():
        options = music.options(policy, ids)
        rows.append([group] + [music.clean(options[f][config["selected"][f]]) for f in music.FIELDS])
    return pd.DataFrame(rows, columns=["_id", *music.FIELDS]), members


def _papers(case, root, runner):
    """Rebuild the selected partition and fuse each cluster once, without reading other arms' output."""
    import papers_joint1202 as paper
    import pandas as pd
    tier = case.split("/")[1]
    lock = read(pinned(root/"papers-research-1202/joint/plan.json",
                       "71dbb8c1ba445d51211ba2cdccb484216b2c7e36a8fd361088ffd41c62e4f601"))
    transfer = read(runner.check(lock["transfer"]))
    item, selected = transfer["items"][tier], transfer["selected"]
    src = item["p4"]["sources"]
    reference = pd.read_csv(runner.check(src["membership"]), dtype=str)
    own = pd.read_csv(runner.check(item["nexus"]["sources"]["membership"]), dtype=str)
    require(reference.record_id.is_unique and set(own.record_id) == set(reference.record_id),
            "Inconsistent bibliographic source universe")
    p4 = paper.member_dict(reference)
    compatible, collisions = paper.clean_partition(p4, src["relations"])
    merged, _ = paper.attach(compatible, paper.edges(item["nexus"]["sources"]["relations"]))
    mapping = src["mapping"]
    paper.PROOFS[tier]["mapping"] = {mapping["path"]: mapping["sha256"]}
    groups, _ = paper.role_rows(tier, None, paper.member_table(compatible))
    raw = {rid: groups[c][paper.source_key(rid)] for c, ids in compatible.items() for rid in ids}
    shared = {k: groups[k] for k in p4 if k not in collisions}
    ctx = paper.make_context(shared, selected)
    idx = paper.build_index(shared, ctx)
    joined, _ = paper.supplement(merged, raw, ctx)
    rows = [[str(i)] + paper.raw_fusion(paper.packed(group, raw), ctx, idx, selected)
            for i, group in enumerate(joined.values())]
    members = paper.member_table({str(i): group for i, group in enumerate(joined.values())})
    return pd.DataFrame(rows, columns=["_id"] + paper.FIELDS), members


def _products(case, folder, runner):
    from tempfile import TemporaryDirectory
    from unittest.mock import patch
    import products_whole_control_1202 as whole
    import pandas as pd
    config = read(pinned(whole.PLAN, "739157e9ce6829118291d8e111d3c701f47cd1e923392306fe879750f75d53cd"))
    item = config["cases"][case]
    task = whole.cohort.pilot.approved_job(case, item["source_inputs"])
    normalized, origin, inputs = {}, {}, {}
    view = folder/"virtual"
    for name, ref in item["normalized"].items():
        source = Path(name).name.removesuffix(".csv.gz")
        with gzip.open(runner.check(ref), "rt", encoding="utf-8-sig", newline="") as stream:
            records = list(csv.DictReader(stream))
        inputs[view/(source+".csv")] = records
        for row in records:
            rid = row["record_id"]
            require(rid not in normalized, "Duplicate product")
            normalized[rid], origin[rid] = row, source
    members = pd.read_csv(runner.check(item["memberships"]["nexus"]), dtype=str, keep_default_na=False)
    require(set(zip(members.record_id, members.source)) == set(origin.items()), "Product universe changed")
    members = members.sort_values(["source", "record_id"])
    # Adapt compressed inputs to the research engine's in-memory table contract.
    reader = whole.engine.fuse.__globals__["rows"]
    with TemporaryDirectory(dir=folder) as staging:
        staging = Path(staging)
        members.to_csv(staging/"membership.csv", index=False)
        with patch.dict(whole.engine.fuse.__globals__, {"rows": lambda p: inputs[p] if p in inputs else reader(p)}):
            whole.engine.fuse(task, staging, view, True)
        fresh = pd.read_csv(staging/"fused.csv", dtype={"_id": str}, low_memory=False)
    with patch.object(whole.h.text, "index_clusters", whole.h.matched.unpack):
        options = whole.h.text.Options(config["author"], item["evidence"], normalized, origin, fresh, members)
    voted, _ = whole.h.vote(options, fresh)
    return voted, members


def _worker(project, root, case, folder):
    require(cases(case) == [case] and not sys.flags.optimize, "Single-case worker only")
    protect_solver("/scoring/use cases/", "/fusion/test/", "/test-gold/", "/result.json",
                   "/madi-final-candidate-20-", "/judge/", "/test_gold/")
    runner = _init(project)
    folder.mkdir(parents=True)
    start = monotonic()
    domain = case.split("/")[0]
    if domain == "music":
        frame, members = _music(case, folder, runner)
    elif domain == "papers":
        frame, members = _papers(case, root, runner)
    elif domain == "products":
        frame, members = _products(case, folder, runner)
    else:
        frame, members = _relink(case, root, folder, runner)
    require(frame._id.is_unique and members.record_id.is_unique
            and not members.duplicated(["source", "cluster_id"]).any()
            and set(frame._id.astype(str)) == set(members.cluster_id.astype(str)), "Invalid partition")
    for name, table in (("membership", members), ("fused", frame)):
        table.to_csv(folder/(name+".csv.gz"), index=False, compression={"method": "gzip", "compresslevel": 3})
    write(folder/"generation.json", dict(case=case, rows=len(members), clusters=len(frame),
                                        seconds=round(monotonic()-start, 3)))


def solve(job):
    require(job.data is not None, "Pass the pinned MaDI feature root with --data")
    active = cases(job.case)
    for case in active:
        folder = job.pred/case
        print("Generating", case, flush=True)
        with (job.out/(case.replace("/", "-")+".log")).open("xb") as log:
            subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "nexus.bench.fuse",
                            str(job.project), str(job.data), case, str(folder)], stdout=log,
                           stderr=subprocess.STDOUT, check=True, timeout=1500)
    return dict(cases=active, calls=0, code=CODE, revision=REVISION,
                inputs="frozen development policies, pre-fusion mappings, normalization and link proposals")


def grade(job, seal):
    runner = _init(job.project)
    from madi_bench.evaluation import score_fusion
    import pandas as pd
    scores = {}
    require(seal["result"]["cases"] == cases(job.case), "Incomplete run")
    for case in cases(job.case):
        folder = job.pred/case
        members = pd.read_csv(folder/"membership.csv.gz", dtype=str, low_memory=False)
        frame = pd.read_csv(folder/"fused.csv.gz", dtype={"_id": str}, low_memory=False)
        require(members.record_id.is_unique and frame._id.is_unique, "Invalid partition")
        result = score_fusion(runner.UP/"scoring/use cases"/case, frame, members, split="test")
        require((result["n_gold"], result["gold_version"], result["rules"]) == (100, "v2", "strict"),
                "Unexpected MaDI grading rules")
        scores[case] = {key: result[key] for key in (
            "total_correct", "gold_cells_total", "overall_accuracy_all_gold", "n_gold_aligned", "n_gold")}
        write(job.score/(case.replace("/", "-")+".json"), scores[case])
        del members, frame, result
        gc.collect()
    correct = sum(row["total_correct"] for row in scores.values())
    cells = sum(row["gold_cells_total"] for row in scores.values())
    return dict(tasks=len(scores), split="test", gold="v2", correct=correct, cells=cells,
                cell_weighted=correct/cells,
                strict_macro=sum(row["overall_accuracy_all_gold"] for row in scores.values())/len(scores),
                domains={k: sum(row["overall_accuracy_all_gold"] for c, row in scores.items() if c.startswith(k+"/")) /
                         sum(c.startswith(k+"/") for c in scores) for k in {c.split("/")[0] for c in scores}})


if __name__ == "__main__":
    _worker(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
