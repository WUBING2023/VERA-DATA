"""Build typed projections in *this* read session, from the sanctioned stores.

The transformations depend on the observed schema and published source description.
No task ID, question, answers, external facts or prior trial data are inputs. Views
preserve raw columns. Any ambiguity in an extracted identifier stays null.
"""
from collections import defaultdict
import hashlib
import importlib.util
import itertools
import re

from . import pinned, require
from .query_engine import quote

TYPED = "76d514a0e73adcac9cd303452c0763f81165b1538dc85237e19db78ef3040852"
PREFIX = r"^[a-zA-Z][a-zA-Z0-9]*[_-]([0-9]+)$"


def _key(column):
    # Never cast to an integer: 001 and 1 can denote separate identifiers.
    return f"nullif(regexp_extract(trim(cast({quote(column)} as varchar)), '{PREFIX}', 1),'')"


def _nodes(db, hints):
    """Only investigate named fields mentioned in source-level documentation."""
    for table, meta in db.catalog.items():
        for col in meta["columns"]:
            if re.search(r"_(?:id|ref)$", col, re.I) and re.search(
                    r"(?<!\w)" + re.escape(col) + r"(?!\w)", hints, re.I):
                yield table, col


def _keys(db, hints):
    """Look for a collision-free lexical decomposition on each side of a relation."""
    fields = sorted(_nodes(db, hints))
    if not 2 <= len(fields) <= 8:
        return {}, []
    profiles, plans, proof = {}, defaultdict(dict), []
    for table, column in fields:
        col = quote(column)
        statement = f"""SELECT count({col}),count({_key(column)}),
            count(distinct {col}),count(distinct {_key(column)}),
            count(distinct regexp_replace(trim(cast({col} as varchar)), '[0-9]+$', ''))
            FROM {quote(table)}"""
        rows, parsed, original, keys, prefixes = db.db.execute(statement).fetchone()
        if rows != parsed or keys != original or prefixes != 1 or keys < 2:
            continue
        profiles[table, column] = (keys, rows)
    for left, right in itertools.combinations(profiles, 2):
        if left[0] == right[0] or left[1] == right[1]:
            continue
        if all(profiles[f][0] != profiles[f][1] for f in (left, right)):
            continue
        parts = [f"SELECT {_key(c)} AS token FROM {quote(t)} WHERE {quote(c)} IS NOT NULL" for t, c in (left, right)]
        overlap = db.db.execute("SELECT count(*) FROM (" + " INTERSECT ".join(parts) + ")").fetchone()[0]
        if overlap < 2 or overlap * 2 < min(profiles[f][0] for f in (left, right)):
            continue
        raw = [f"SELECT {quote(c)} AS token FROM {quote(t)} WHERE {quote(c)} IS NOT NULL" for t, c in (left, right)]
        before = db.db.execute("SELECT count(*) FROM (" + " INTERSECT ".join(raw) + ")").fetchone()[0]
        if before >= overlap:
            continue
        for table, col in (left, right):
            plans[table]["token_" + col] = _key(col)
        proof.append(dict(columns=[list(left), list(right)], distinct=[profiles[f][0] for f in (left, right)],
                          raw_overlap=before, matched=overlap, collisions=0, verified="technical_overlap_only"))
    return plans, proof


def _one(column, pattern, group=0):
    found = f"list_distinct(regexp_extract_all({quote(column)}, '{pattern}', {group}))"
    return f"CASE WHEN len({found}) = 1 THEN list_extract({found}, 1) END"


def _text(columns):
    """Port the project's clinical barcode, repository and location parsers to raw views."""
    out = {}
    if "Patient_description" in columns:
        out["participant_token"] = "upper(" + _one(
            "Patient_description", r"(?i)\bTCGA-[A-Z0-9]{2}-[A-Z0-9]{4}\b") + ")"
    if "Project_Information" in columns:
        out["repo_token"] = _one(
            "Project_Information",
            r'(?i)\b(?:project|repository|repo|name)\s+(?:(?:named|called)\s+)?["]?([a-z0-9][a-z0-9_.-]*/[a-z0-9][a-z0-9_.-]*)',
            1)
        for name, term in (("stars", "stars?"), ("forks", "forks?"), ("open_issues", "open issues?")):
            n = _one("Project_Information", rf"(?i)\b([0-9][0-9,]*)\s+{term}\b", 1)
            out["reported_" + name] = f"try_cast(replace({n}, ',', '') as bigint)"
    if "description" in columns and {"gmap_id", "business_id"}.intersection(columns):
        pattern = r"\b(?:in|at)\s+([A-Z][A-Za-z .''-]{1,42}),\s+([A-Z]{2})\b"
        out.update(location_city=_one("description", pattern, 1), location_state=_one("description", pattern, 2))
    if {"details", "book_id"} <= set(columns):
        year = _one("details", r"(?i)\b(?:released in|published in|issued in|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?: [0-9]{1,2},)?)\s+((?:18|19|20)[0-9]{2})\b", 1)
        out["publication_year"] = f"try_cast({year} as integer)"
    return out


def setup(job, database, dataset, hints):
    """Install additional views in one locked DuckDB workspace before the model runs."""
    target = database.db
    require(target.execute("SELECT current_setting('enable_external_access'), "
                           "current_setting('lock_configuration')").fetchone() == (False, True),
            "Analysis requires a locked, private session")
    original = set(database.catalog)
    plans, edges = _keys(database, hints["db_description_withhint"])
    detail = dict(views={}, edges=edges)
    for table in sorted(original):
        cols = database.catalog[table]["columns"]
        additions = dict(plans.get(table, {}))
        additions.update(_text(cols))
        if not additions:
            continue
        derived = "typed_" + table
        require(derived.casefold() not in database.names and
                {c.casefold() for c in additions}.isdisjoint(c.casefold() for c in cols), "View name conflict")
        fields = ",".join(f"{expr} AS {quote(name)}" for name, expr in additions.items())
        stmt = f"CREATE TEMP VIEW {quote(derived)} AS SELECT *, {fields} FROM {quote(table)}"
        target.execute(stmt)
        types = {r[0]: r[1] for r in target.execute("DESCRIBE " + quote(derived)).fetchall()}
        require(set(types) == set(cols).union(additions), "Unexpected columns in a typed view")
        description = f"All original rows and columns of {table}. Derived fields retain ambiguity as NULL."
        if table in plans:
            description += (" token_ fields retain the digit suffix of documented identifiers after shape, "
                            "collision and overlap measurements. Tokens only indicate candidate joins.")
        database.catalog[derived] = dict(columns=types, source=database.catalog[table]["source"],
                                         description=description)
        detail["views"][derived] = dict(table=table, expressions=additions,
                                        sql_sha256=hashlib.sha256(stmt.encode()).hexdigest())
    # The existing typed GitHub/patent parser builds views from these exact live relations.
    # Its pinned source has no task dispatch or dependencies on a previous trial.
    if dataset in {"GITHUB_REPOS", "PATENTS"}:
        source = pinned(job.delivery/"nexus-dab-adaptive-20261203/strict_dab_semantics.py", TYPED)
        spec = importlib.util.spec_from_file_location("nexus_source_types", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        installed = set(database.catalog)
        module.add_typed_views(target, database.catalog, dataset)
        for name in sorted(set(database.catalog) - installed):
            detail["views"][name] = dict(parser_sha256=TYPED)
    database.names = {name.casefold() for name in database.catalog}
    return detail
