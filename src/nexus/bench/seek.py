"""OpenData Join. Run the original trained ranker, not saved rankings."""
import gzip
import json
import sys
from . import pinned, protect_solver, read, require, sha, source_hash, write


def _paths(job):
    here = job.delivery/"full-join-20261203"
    old = job.delivery/"full-join-20261202"
    for folder, expected in ((here, "313de9caf0fe4c3d15bfd332b3352e40fcaf9b334d73f0919be4d33acda05ad1"),
                             (old, "eaf1d302d4a3220eda346e331340d6689894e5f7b3f355e76ac7e2b00727fda0")):
        require(source_hash(folder.glob("*.py"), folder) == expected, "Restore the frozen OpenData ranker")
    sys.path[:0] = [str(here), str(old)]
    return here, old


def solve(job):
    here, old = _paths(job)
    protect_solver("/opendata_join_ground_truth.csv", "/predictions.gz", "/score-paired-fast.json",
                   "/judge/opendata", "/control-w.gz")
    model = pinned(here/"nexus-v2/model.json", "92e09144daa61ba8d89736a10ecdc8c743d495fe60fca1cb5e13fed26c03b5c7")
    pinned(here/"nexus-v2/incumbent.joblib", read(model)["incumbent"])
    index = pinned(old/"input.json", "d354d52676e423cde958288a71f8060538cd93920f63b38badb4a69f447f9dfe")
    inputs = read(index)
    n = len(inputs["queries"])
    batch = range(n) if job.case in {"default", "all"} else [int(job.case)]
    require(all(0 <= i < n for i in batch), "Bad OpenData query index")
    import nexus_v2 as core
    core.authored.cutoff(1000)
    ranker = core.Nexus()
    from ..algorithms.discovery import retriever
    with gzip.open(job.pred/"ranking.jsonl.gz", "xt", encoding="utf-8") as out:
        for i in batch:
            ids = retriever(ranker, i, core.fast_head)
            require(len(ids) == len(set(ids)) == 50, "Expected 50 distinct candidates")
            print(json.dumps(dict(i=i, ranking=ids, query=inputs["queries"][i],
                                  tables=[inputs["tables"][k] for k in ids]), ensure_ascii=False), file=out)
    return dict(queries=len(batch), candidates=len(inputs["tables"]), calls=0,
                model=sha(model), index=sha(index), source=sha(here/"nexus_v2.py"))


def grade(job, seal):
    _, old = _paths(job)
    import judgefull as j
    meta, queries, ids, truth, splits, _ = j.setup()
    expected = list(range(len(queries))) if job.case in {"default", "all"} else [int(job.case)]
    rows = [[] for _ in queries]
    with gzip.open(job.pred/"ranking.jsonl.gz", "rt", encoding="utf-8") as stream:
        for i, obj in zip(expected, map(json.loads, stream), strict=True):
            ranks = obj["ranking"]
            require(obj["i"] == i and tuple(obj["query"]) == queries[i] and len(ranks) == len(set(ranks)) == 50
                    and ids[queries[i][0]] not in ranks and all(0 <= k < len(ids) for k in ranks)
                    and obj["tables"] == [meta["tables"][k] for k in ranks], "Invalid retrieval or query")
            rows[i] = ranks
    scores = {str(k): j.calc(expected, truth, rows, k)[0] for k in (1, 5, 10, 50)}
    write(job.score/"metrics.json", scores)
    if len(expected) == len(queries):
        write(job.score/"slices.json", {s: j.calc(ix, truth, rows, 10)[0] for s, ix in splits.items()})
    return dict(queries=len(expected), precision_at_10=scores["10"]["fixed_p"], hits=scores["10"]["hits"],
                recall_at_10=scores["10"]["r"], judge=sha(old/"judgefull.py"), labels=sha(j.src))
