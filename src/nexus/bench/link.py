"""MovieKG RDF. Freeze predicate choices; recompute links and complete incremental graphs."""
from collections import defaultdict
import gc
import gzip
import hashlib
import json
import os
import sys
from tempfile import TemporaryDirectory

from . import one_tool, pinned, protect_solver, read, require, sha, write

RULES = (
    "c7187aa1d216bcd9a91144221212d40571f24c61986900c25e0b51904efaa4f0",
    "d63b9889a510a030dc896e441d4d2fc21317d12aceae2ffc7d2eaa715d92ef19",
    "a235ed6dbb0a2375daf4cf82e509ee10d02a1c1f68b1dd2634649f01ec8e4830",
)


def _sources(job):
    package = job.project/"data/zenodo-20591150/official-film_10k"
    manifest = read(pinned(package/"manifest.json",
                           "b320501935833fb17a952f31326e70ba1094cfd5437997835c1674c6676a0897"))
    pinned(package/"ontology.ttl", "a645fb81297f5a3c08e9b7981eb293b84ad594ee2d48064817cdb7f49b44d3ea")
    sys.path.insert(0, str(job.delivery))
    return package, manifest["members"]


def _project(name, graph):
    from rdflib import RDFS, RDF, URIRef
    from ..contracts import Snapshot, SourceField
    labels, kinds = defaultdict(set), defaultdict(set)
    for s, p, o in graph:
        if isinstance(s, URIRef):
            if p == RDFS.label:
                labels[s].add(str(o))
            elif p == RDF.type:
                kinds[s].add(str(o))
    rows = [dict(data=dict(id=str(s), label=label, kind=kind))
            for s, entries in labels.items() for label in sorted(entries) for kind in sorted(kinds.get(s, ()))]
    return Snapshot(source=name, connector="ndjson", resource="rdf",
                    fields={key: SourceField(path=(key,), type="text") for key in ("id", "label", "kind")},
                    records=rows)


def _links(incoming, prior):
    from rdflib import URIRef
    tables = {"incoming": _project("incoming", incoming), "prior": _project("prior", prior)}
    bindings = {side+"_"+role: key for side in ("left", "right")
                for role, key in (("id", "id"), ("label", "label"), ("type", "kind"))}
    result = one_tool("link_entities", tables, bindings, "按名称和类型做知识图谱实体链接，只保留双向唯一匹配。")
    links = {URIRef(row["left"]): URIRef(row["right"]) for row in result.value}
    require(len(links) == len(result.value) == len(set(links.values())), "Non-unique entity link")
    return links, result.trace[-1]["counts"]


def _canonical(folder, prior, links):
    from rdflib.plugins.serializers.nt import _nt_row
    digest = hashlib.sha256()
    with gzip.open(folder/"result.nt.gz", "xb", compresslevel=3) as out:
        for line in sorted(_nt_row(t).encode("utf-8") for t in prior):
            digest.update(line)
            out.write(line)
    matches = {str(a): {"target": str(b), "rule": "unique_label_type"} for a, b in links.items()}
    raw = (json.dumps(matches, indent=2, sort_keys=True)+"\n").encode("utf-8")
    with gzip.open(folder/"matches.json.gz", "xb") as out:
        out.write(raw)
    return digest.hexdigest(), hashlib.sha256(raw).hexdigest()


def _memory_check():
    """The upstream Python evaluator builds multiple in-memory RDF graphs."""
    from pathlib import Path
    try:
        import psutil
        available = psutil.virtual_memory().available
    except ImportError:
        info = Path("/proc/meminfo")
        if not info.is_file():
            raise ValueError("Cannot size the RDF judge. Install psutil or use the dedicated Linux judge.")
        available = next(int(x.split()[1])*1024 for x in info.read_text().splitlines()
                         if x.startswith("MemAvailable:"))
    require(available >= 16*2**30, "Upstream RDF scoring needs RAM headroom. Use default graph comparison "
                                  "and research/recheck_movie_host.py on a provisioned host.")


def solve(job):
    require(job.case in ("default", "rdf", "upstream", "ontology", "ontology-upstream"),
            "Supported track: film_10k RDF")
    ontology_only = job.case in ("ontology", "ontology-upstream")
    if job.case in ("upstream", "ontology-upstream"):
        _memory_check()
    protect_solver("/judge/", "/server15-artifacts", "/packy-migration-verified", "/reference/")
    if ontology_only:
        protect_solver("/trials/", "/server15-generation/", "/controller/", "/reply.json")
    package, manifest = _sources(job)
    sys.path.append(str(job.project/"runtime/site"))
    pinned(job.delivery/"merge_rdf_cpu.py", "1274a77f74b8b0ed6ec89511922b621db3f3a9684961b17a9c7155aab4544b31")
    from rdflib import Graph, RDF, RDFS, URIRef, OWL
    import merge_rdf_cpu as base

    def source(name):
        return pinned(package/"solver/film_10k"/name, manifest[name]["sha256"])

    ontology = Graph().parse(package/"ontology.ttl", format="turtle")
    classes = base.vocabulary(ontology, (OWL.Class, RDFS.Class), OWL.equivalentClass)
    props = base.vocabulary(ontology, (OWL.ObjectProperty, OWL.DatatypeProperty, RDF.Property),
                            OWL.equivalentProperty)
    seed = source("split_0/kg/seed/data.nt")
    prior, before = set(base.read_graph(seed, "seed")), sha(seed)
    controller = job.project/"trials/movie10k-rdf-v12-packy-pair-01/controller/nexus"
    summaries = []
    for i, pin in enumerate(RULES, 1):
        path = source(f"split_{i}/sources/rdf/data.nt")
        folder = job.pred/f"stage_{i}"
        folder.mkdir()
        rules = {}
        if not ontology_only:
            stage = controller/f"stage_{i}"
            reply = read(pinned(stage/"reply.json", pin))
            prompt = read(pinned(stage/"prompt.json", reply["prompt_sha256"]))
            require(prompt["raw_source_sha256"] == sha(path) and prompt["prior_sha256"] == before,
                    "Frozen relation mapping does not apply to this input or previous graph")
            rules = {p["id_1"]: p["id_2"] for p in reply["matched_relations"]}
            require(len(rules) == len(reply["matched_relations"]) > 0, "Invalid predicate map")
        reverse = {b: a for a, b in rules.items()}
        skip = {str(RDFS.label), str(RDF.type)}

        def remap(p):
            key = str(p)
            for mapping in (rules, reverse):
                if key in mapping and mapping[key] not in skip:
                    return URIRef(mapping[key])
            return p

        source_graph = base.read_graph(path, "source")
        incoming = base.normalize_schema(((s, remap(p), o) for s, p, o in source_graph),
                                         base.add_movie_namespace(props, i), base.add_movie_namespace(classes, i))
        del source_graph
        typed = base.complete_untyped(incoming, ontology, classes)
        links, counts = _links(incoming, prior)
        prior.update((links.get(s, s), p, links.get(o, o)) for s, p, o in incoming)
        after, matched = _canonical(folder, prior, links)
        write(folder/"lineage.json", dict(stage=i, source=sha(path), prior=before,
                                        mapping=None if ontology_only else pin, ontology=sha(package/"ontology.ttl"),
                                        counts=counts,
                                        typed=typed, result_sha256=after, matches_sha256=matched))
        summaries.append(dict(stage=i, links=len(links), triples=len(prior), result_sha256=after))
        before = after
        del links, incoming
        gc.collect()
    return dict(stages=summaries, frozen_predicate_maps=0 if ontology_only else len(RULES), calls=0,
                predicate_policy="ontology_only" if ontology_only else "archived_model_and_ontology")


def _upstream(job, seal):
    """Use upstream movie configuration, seed subtraction and triple matching, not saved scores."""
    package, manifest = _sources(job)
    dataset = package/"judge/film_10k"
    for name, info in manifest.items():
        if name.startswith("split_") and ("/reference/" in name or "/meta/" in name):
            pinned(dataset/name, info["sha256"])
    runtime = job.project/"runtime"
    runner = pinned(job.delivery/"judge_movie_rdf.py",
                    "7b1d2649d263c534a7129d5013619ecec1b362417d94a341f7f2859f02748af1")
    import judge_movie_rdf as wrapper
    pinned(runtime/wrapper.KGI/"src/kgibench/utils/prepare.py",
           "906260da6ebf11288701c3ab1af8529e28f71e0dbea27c6d85fe08567b951710")
    os.chdir(job.score)
    judge = wrapper.make_judge(runtime, dataset, package/"ontology.ttl", job.pred, wrapper.KGPIPE_UPSTREAM, 2)
    from kgibench.cli.main import _movie_confs
    from kgibench.utils.prepare import substract_graph_from_graph_keep_labels_and_types
    from rdflib import Graph
    seed_path = "split_0/kg/seed/data.nt"
    seed = Graph().parse(pinned(package/"solver/film_10k"/seed_path, manifest[seed_path]["sha256"]), format="nt")
    data = judge.KgBenchData.from_path(dataset)
    results = []
    for stage in seal["result"]["stages"]:
        i = stage["stage"]
        with TemporaryDirectory(dir=job.score) as temp:
            from pathlib import Path
            target = Path(temp)/"result_eval.nt"
            with gzip.open(job.pred/f"stage_{i}"/"result.nt.gz", "rb") as stream:
                full = Graph().parse(stream, format="nt")
            require(len(full) == stage["triples"], "Lost triples in serialization")
            delta = substract_graph_from_graph_keep_labels_and_types(full, seed)
            del full
            with target.open("xb") as out:
                for line in sorted(delta.serialize(format="nt", encoding="utf-8").split(b"\n")):
                    if line:
                        out.write(line + b"\n")
            del delta
            tg = judge.KgManager.load_kg(target)
            metrics = judge.Evaluator().run(tg, [judge.TripleAlignmentMetric()], _movie_confs(data.dataset, i))
            metric, = judge._metric_results_to_jsonable(metrics)
            write(job.score/f"stage_{i}.json", metric)
            results.append({"stage": i, "summary": metric["summary"], "eval_input": sha(target)})
            del tg
            gc.collect()
    return dict(stages=results, judge=sha(runner), metric="TripleAlignmentMetric", seed_subtracted=True)


def _compare_ontology(job, seal):
    """Bind a previous measurement only if every link and every graph is byte-identical."""
    root = job.project/"trials/movie10k-rdf-v12-official-01"
    release = read(pinned(root/"freeze.json", "186029aeaf7c8204c016adf21a8fbed40e27f0edfbab7060a391c4780a513a78"))
    archive = read(pinned(root/"server15-generation/generation-receipt.json",
                          "d5260234d8f31349c80a2d101cc44970d57325f87067e95dd8df237572a6cf80"))
    scores = read(pinned(root/"movie10k-comparison-verified.json",
                         "e5a5b1d1846fe5c06ff1aa1456ddcc560448590dfff2d42a67742f8d0dfd829c"))
    package, _ = _sources(job)
    require(sha(package/"manifest.json") == release["staged_manifest_sha256"] == scores["dataset_manifest_sha256"]
            and seal["result"]["frozen_predicate_maps"] == 0 and len(seal["result"]["stages"]) == 3,
            "Mixed MovieKG source or policy")
    records = []
    for i in (1, 2, 3):
        stage = f"stage_{i}"
        folder = job.pred/stage
        lineage = read(folder/"lineage.json")
        require(lineage["mapping"] is None, "Unexpected extra relation mapping")
        actual = {}
        for key in ("matches.json", "result.nt"):
            with gzip.open(folder/(key+".gz"), "rb") as stream:
                actual[key] = hashlib.file_digest(stream, "sha256").hexdigest()
            require(actual[key] == archive[f"candidate/{stage}/{key}"]["sha256"],
                    f"Changed {key} at {stage}, new upstream scoring required")
        historical = scores["same_cpu_trials"]["candidate"]["stages"][stage]
        records.append(dict(stage=i, graph_sha256=actual["result.nt"], links_sha256=actual["matches.json"],
                            identical_graph=True, identical_links=True, archived_f1=historical["fact"]["f1_score"],
                            archived_entity_f1=historical["entity"]["f1_score"]))
    write(job.score/"verified.json", records)
    return dict(stages=records, fresh_judge=False, policy="ontology_only")


def grade(job, seal):
    if job.case in ("upstream", "ontology-upstream"):
        _memory_check()
        return _upstream(job, seal)
    if job.case == "ontology":
        return _compare_ontology(job, seal)
    # No fresh metric is claimed. Prove an exact match of both produced graphs and
    # individual identity links before associating any previously measured score.
    import tarfile
    package, manifest = _sources(job)
    pinned(job.delivery/"verify_movie10k_packy_pair.py",
           "f827d2a41566ec69a8d9f2d4badff0e8078c144c18538cfecc8ab8e670f29b99")
    import verify_movie10k_packy_pair as original
    home = job.project/"trials"/original.TRIAL
    freeze = read(job.project/"trials/movie10k-rdf-v12-official-01/freeze-author-context.json")
    require(sha(package/"manifest.json") == freeze["staged_manifest_sha256"], "Dataset changed")
    archive = pinned(home/"server15-artifacts.tar.gz",
                     "9a2ce741895472a5dc5a0317cc8850679bb310a492023f136be39ec3526f0855")
    records = original.read_bundle(archive)
    outcome = original.verify_arm(records, home, "nexus", manifest, freeze["reference_denominators"])
    original_links = {}
    with tarfile.open(archive, "r|gz") as stream:
        for member in stream:
            if member.name.startswith("nexus/") and member.name.endswith("/matches.json"):
                original_links[member.name] = json.load(stream.extractfile(member))
    matches = []
    for i in (1, 2, 3):
        stage = f"stage_{i}"
        with gzip.open(job.pred/stage/"result.nt.gz", "rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        with gzip.open(job.pred/stage/"matches.json.gz", "rb") as stream:
            links = json.load(stream)
        same_links = links == original_links[f"nexus/{stage}/matches.json"]
        same_graph = actual == original.archive_digest(records, f"nexus/{stage}/result.nt")
        item = dict(stage=i, identical_graph=same_graph, identical_links=same_links, graph_sha256=actual)
        if same_graph and same_links:
            counts = outcome["stages"][stage]["TripleAlignmentMetric"]
            item["archived_f1"] = 2*counts["tp"]/(2*counts["tp"] + counts["fp"] + counts["fn"])
            item["archived_counts"] = counts
        matches.append(item)
    write(job.score/"verified.json", matches)
    return dict(stages=matches, fresh_judge=False, verification="exact archived graph and link equivalence")
