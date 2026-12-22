"""Recompute the originally selected DataPrep Quality panels. Graders are never imported here."""
import gzip
import json
import math
import sys
from contextlib import chdir
from functools import lru_cache

from . import pinned, read, require, source_hash, write

# Frozen, pre-selected variants. Selection must not depend on the more recent score file.
PANELS = {
    "science": ("seedscore", "rule", "8e86575729b452c68527e47b74d1ee7ff261547f40a47a4ac69f04b85bea43ff",
                "1af457f80a93a4c8a59d3e795124b3f94c6abaf50de733b7815d44321d70a788"),
    "math": ("math42", "rule", "ef4e2093f8a3e7b5442601e6cc42bfefe63bf60b5a07967f03f471e0608290e2",
             "7d10009aff95cc700666eb2954ea4638ba7e014cfc889fa90928d6495628f39d"),
    "medicine": ("near5000", "adaptive", "cdc8e22850ca33d929e469c413db947b0b96b0877c71679960f1c7eabc6d7a3d",
                 "dfd119ed207ae68bffcd99b04e4ee25c04f2947d2763d02653d2797bfe6951ea"),
}


def predict(job):
    import numpy as np
    from ..algorithms.curation import panel_score

    require(source_hash(job.delivery.glob("*.py"), job.delivery) ==
            "f55ed41c2bc4699070131bf74288da71f57b73c87af68a57b5944294551c9ab9", "Changed Quality runtime")
    sys.path.insert(0, str(job.delivery))
    root = job.project/"receipts/round2-20261202"
    with chdir(job.project):
        import round2_seedscore as alg

        @lru_cache(maxsize=16)
        def records(source):
            if source not in {"openr1", "scale", "synthetic_1"}:
                return alg.get(source)
            base = job.project/"receipts/utility2/exact-math"
            meta = read(base/(source+".json"))
            filename = source+".jsonl.gz"
            data = alg.jsonl(pinned(base/filename, meta["pins"][filename]))
            return [(r["prompt_sha256"], r["pair_sha256"], r["metrics"]) for r in data]

        def negative_mmd(x, y):
            return -math.sqrt(max(0, alg.mean(x, x)+alg.mean(y, y)-2*alg.mean(x, y)))

        pools = {}
        methods = {name: {} for name in ("nexus", "das", "das_selected_features")}
        for domain, (folder, choice, plan_sha, feature_sha) in PANELS.items():
            plan = read(pinned(root/folder/"plan.json", plan_sha))
            for location, digest in plan["pins"].items():
                path = (job.project/location).resolve(strict=True)
                require(path.is_relative_to(job.project), "Unexpected external source")
                pinned(path, digest)
            # Counts and Bernoulli-root embeddings of the reference examples only.
            proto = pinned(root/folder/"audit-input.gz", feature_sha)
            points, weights = json.loads(gzip.decompress(proto.read_bytes()))[domain]["ref"]
            require(sum(weights) == 5000, "Expected 5,000 frozen references")
            ref = np.asarray(points), np.asarray(weights)/sum(weights)
            pools[domain] = sorted(alg.POOLS[domain])
            for values in methods.values():
                values[domain] = {}
            for name in pools[domain]:
                rows = records(name)
                contract = plan["counts"][name]
                pair_hash = alg.sha(alg.pack([v[1] for v in rows]))
                require(len(rows) == 5000 and pair_hash == contract.get("pairs", contract.get("ordered_pair_hashes")),
                        "Changed QA selection or ordering")
                z = np.array([r[2][domain] for r in rows], float)
                coefficients = plan["coefficients"] if domain == "math" else plan["models"][domain]
                signal = alg.vals(z, domain, dict(t=coefficients, degenerate=False))[choice]
                candidate = panel_score(z, domain, coefficients)
                require(math.isclose(candidate, float(np.sqrt(signal.mean())), rel_tol=1e-12, abs_tol=1e-14),
                        "Workspace panel diverged from the frozen selector")
                methods["nexus"][domain][name] = candidate
                vec = alg.embed(alg.feat(z, domain))
                distance = negative_mmd(alg.dist(vec), ref)
                methods["das"][domain][name] = distance
                if choice == "adaptive":
                    # The published local comparison also used the active topic coordinate only.
                    active = np.asarray(coefficients[1:]) > 0
                    mask = np.tile(active, 2)
                    scale = math.sqrt(len(active)/int(active.sum()))
                    selected = alg.dist(vec[:, mask]*scale)
                    ref_active = ref[0][:, mask]*scale, ref[1]
                    distance = negative_mmd(selected, ref_active)
                methods["das_selected_features"][domain][name] = distance
            print(domain, len(pools[domain]), "sources", flush=True)
    if job.case == "shortlist":
        # Pre-existing, development-exposed research candidate. Keep the adopted
        # V2 as the primary method, and explicitly score the sparse variant beside it.
        extra = _shortlist(job, methods["nexus"]["medicine"])
        methods = {name: {"medicine": values["medicine"]} for name, values in methods.items()}
        methods["shortlist_sparse_v2"] = {"medicine": extra}
        pools = {"medicine": pools["medicine"]}
    write(job.pred/"subset.json", pools)
    write(job.pred/"specialist.json", {"methods": methods})
    return dict(calls=0, pairs_per_view=sum(map(len, pools.values())), views=["specialist"],
                primary="nexus", scope={d: PANELS[d][1] for d in pools}, examples_per_source=5000,
                exposed_alternative="shortlist_sparse_v2" if job.case == "shortlist" else None,
                conditions="Seed42 ordered features; fixed medicine coefficients; OpenHermes restricted to five tags. "
                           "DAS uses all dimensions; selected-feature ablation restricts medicine only.")


def _shortlist(job, adopted):
    """Rebuild lexical retrieval from the original public training panel, not stored predictions."""
    from scipy.special import expit
    from unittest.mock import patch
    import medicine_qwen_retrieval as original
    root = job.project/"receipts/medicine-target-20261203"
    pinned(original.PANEL, "fabc78c218b308c9ec0b9d6e6e4788b949f954b24e8247e96486e4c9dc5125bf")
    pinned(root/"sft-transfer/proxy-items.json", "e17b59f539dfb5d670223637772fe6656ae317e3a667cb826e832419f194a220")
    folder = job.pred/"retrieval"
    with chdir(job.project), patch.object(original, "OUT", folder):
        # prepare() runs the original sparse three-neighbour source selection.
        # No dense model, archived answer file or benchmark target is loaded.
        original.prepare()
        probes = [row for group in original.evaluation_questions(original.pick_panel()) for row in group]
    evidence = read(folder/"sparse-evidence.json")["matrix"]
    require(len(probes) == 128 and set(evidence) == set(adopted) | {"coherent", "swap"},
            "Reference split or source universe changed")

    def signal(name):
        groups = original.measure(evidence[name], probes)
        return math.fsum(v["mean_margin"] for v in groups)/2

    good, bad = signal("coherent"), signal("swap")
    center, width = (good+bad)/2, max(1e-5, abs(good-bad))
    return {source: .75*score + .25*float(expit((signal(source)-center)/width))
            for source, score in adopted.items()}
