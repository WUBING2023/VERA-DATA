"""DAB source declarations. These maps are at dataset grain, never at question grain.

The derived files here are relation projections built from public sources, not prior
answers. They do not contain every field in the original databases. No grading code
or trial directories are consulted by the solver.
"""
from contextlib import closing
import sqlite3

from . import pinned, read, require
from .query_engine import quote

COMMIT = "f13e270845c63525a52a0d35536fb0cda93cdb00"
ROSTER = {"DEPS_DEV_V1": 2, "GITHUB_REPOS": 4, "PANCANCER_ATLAS": 3, "PATENTS": 3, "agnews": 4,
          "bookreview": 3, "crmarenapro": 13, "googlelocal": 4, "music_brainz_20k": 3,
          "stockindex": 3, "stockmarket": 5, "yelp": 7}
EXTRA = {
    "googlelocal": ("nexus-sota-20261121/dab-input/dab",
                    "3f319f6f2687be66d1e2fe517f43ae362412cc7194c354d03fcfee1cb3c95d29"),
    **{d: ("nexus-external-20261121/upstream/dab",
           "e298939376f01c97a7f6a21ae0ab9e804a7375dbd7c6b516ae6fad1b7a38a866")
       for d in ("music_brainz_20k", "stockindex")}}
VIEWS = {
    "DEPS_DEV_V1": ("depsdev-package-facts-f13e2708-v1",
                    "a4e65f6a61f89fa8331f9bb4f73c05df6ae357265551899e19c502535bb3a6d7", "facts"),
    "bookreview": ("bookreview-typed-facts-v2",
                   "4fbf6a826203fbe13b046e108765a5f73375fe64c9e6c364a8f6264211b1e925", "review_facts"),
    "music_brainz_20k": ("musicbrainz-shared-sales-v1",
                         "a9964e7568abfa976bcab3ef2684aaab75b1db9f1818a07bdbc0caf088f70f83", "sales"),
    "stockmarket": ("stockmarket-annual-facts-v1",
                    "6219ce30832b79a74eee3d7146a045cb66e5939161ca4629bbbb73181ee50cb0", "security_year_facts"),
    "GITHUB_REPOS": ("github-repository-facts-v1",
                     "2141018f859f3deced3ec1a8b0dcbd8881aef2c27dad3e4394c2581f2a621e4e", None),
    "googlelocal": ("googlelocal-shared-facts-v1",
                    "5cdcb57612247ccf786c457869ba045a5a85eec7607e7a4fdac3429de19c47f0", None),
    "stockindex": ("stockindex-shared-facts-v1",
                   "dafbe0383036985a8abe04f70d34838897af6eb994ed2430efae6cbcc347c6bf", None)}
PARQUET = {
    "GITHUB_REPOS": ("strict-github-language-bytes-f13e2708-v1",
                     "14adc608ea431b19676dc183a7082b0307310399a83fa7f2bf35879c4e503d6f",
                     "language-bytes.parquet", "language_bytes"),
    "PATENTS": ("strict-patent-cpc-entries-f13e2708-v1",
                "ea58f21797363e3de99eeb9c2b5dedbd46998a7fc1e0308c9c6f9992a83217cd",
                "cpc-entries.parquet", "cpc_entries")}
HINTS = "c64beb99326eb0006b28cbd8a6da21a727d984141533ac35fbf9ca15ea855d15"


def hints(job, name):
    root = job.project/"data/official-hints-f13e2708"
    spec = read(pinned(root/"manifest.json", HINTS))
    require(spec["commit"] == COMMIT, "Wrong DAB hint revision")
    item, = (x for x in spec["datasets"] if x["dataset"] == name)
    return pinned(root/(name+".txt"), item["sha256"]).read_text(encoding="utf-8")


def original(job, dataset):
    return job.delivery/"official-f13e2708-remaining-originals-v1"/("query_"+dataset)/"query_dataset"


def prepare_views(job, dataset):
    root = job.project/"data"
    files, attached = {}, {}
    if dataset in VIEWS:
        folder, seal, stem = VIEWS[dataset]
        spec = read(pinned(root/folder/"manifest.json", seal))
        require(spec.get("official_commit", spec.get("commit")) == COMMIT, "Wrong DAB view revision")
        if stem:
            files[stem] = pinned(root/folder/(stem+".arrow"), spec.get("snapshot_sha256", spec.get("arrow_sha256")))
        else:
            for table, info in spec.get("dimensions", spec.get("material")).items():
                files[table] = pinned(root/folder/(table+".arrow"), info["sha256"])
        if dataset == "GITHUB_REPOS":
            path, = original(job, dataset).rglob("repo_artifacts.db")
            attached["artifacts"] = (pinned(path, spec["sources"][path.name]), ["commits", "contents", "files"])
            raw_sha = spec["sources"]["repo_metadata.db"]
    else:
        require(dataset == "PATENTS", "No typed projection for this dataset")
        folder = "full-official-native-f13e2708-v1/PATENTS"
        seal = "098ebfc6b466133d216e25659c598ce814cc7ffb91496e7dcfcaedf758d380d1"
        spec = read(pinned(root/folder/"manifest.json", seal))
        require(spec["dataset"] == dataset and spec["official_commit"] == COMMIT, "Wrong patent revision")
        files["cpc_definition"] = pinned(root/folder/"cpc_definition.sqlite",
                                         spec["material"]["cpc_definition.sqlite"]["sha256"])
        raw_sha = spec["source_sha256"]["patent_publication.db"]
    extra = None
    if dataset in PARQUET:
        folder, extra, name, table = PARQUET[dataset]
        metadata = read(pinned(root/folder/"manifest.json", extra))
        require(metadata["official_commit"] == COMMIT and metadata["source_sha256"] == raw_sha,
                "Projection and source differ")
        files[table] = pinned(root/folder/name, metadata["sha256"])
    return dict(files=files, attached=attached, snapshot=[x for x in [seal, extra] if x])


def _cpc(path):
    """Stream only the useful multilingual taxonomy columns out of a read-only pinned database."""
    import pyarrow as pa
    cols = ["symbol", "titleFull", "level", "parents", "status"]
    result = []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        cursor = db.execute("SELECT symbol,titleFull,level,parents,status FROM cpc_definition")
        while batch := cursor.fetchmany(8192):
            result.append(pa.RecordBatch.from_arrays(
                [pa.array(v, type=pa.string()) for v in zip(*[[None if c is None else str(c) for c in row]
                                                              for row in batch])], names=cols))
    return pa.Table.from_batches(result)


def install_views(db, bundle):
    import pyarrow.feather as feather
    import pyarrow.parquet as parquet
    names = []
    for name, path in bundle["files"].items():
        if path.suffix == ".arrow":
            data = feather.read_table(path, memory_map=True, use_threads=False)
        elif path.suffix == ".parquet":
            data = parquet.read_table(path, memory_map=True, use_threads=False)
        else:
            require(name == "cpc_definition", "Unsupported projection type")
            data = _cpc(path)
        db.register(name, data)
        names.append(name)
    for alias, (path, relations) in bundle["attached"].items():
        location = str(path).replace("'", "''")
        db.execute(f"ATTACH '{location}' AS {quote(alias)} (READ_ONLY)")
        for name in relations:
            db.execute(f"CREATE TEMP VIEW {quote(name)} AS SELECT * FROM {quote(alias)}.main.{quote(name)}")
            names.append(name)
    db.execute("SET enable_external_access=false")
    db.execute("SET lock_configuration=true")
    schema = {}
    for name in names:
        desc = db.execute("SELECT * FROM "+quote(name)+" LIMIT 0").description
        schema[name] = dict(columns={x[0]: str(x[1]) for x in desc}, source="local projection")
    return schema
