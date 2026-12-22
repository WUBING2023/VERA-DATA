"""Source-only evidence used by the ordinary analyst and by benchmark sessions.

All functions work in the caller's private connection, on an explicit allowlist.
There is no task ID, gold file, output cache, or cross-request state.
"""
from collections import defaultdict
import hashlib
import itertools
import re

from .sql_checks import quote, require


def literal(text):
    return "'" + text.replace("'", "''") + "'"


def mixed_time(value):
    """Unambiguous ISO, named months and the published multi-format event clock.

    Ambiguous MM/DD/YYYY and DD/MM/YYYY are left null rather than guessed.
    """
    field = f"trim(cast({value} as varchar))"
    return (f"coalesce(try_cast({field} as timestamp), try_strptime({field},"
            "['%d %b %Y, %H:%M','%B %d, %Y at %I:%M %p','%Y%m%d','%d %B %Y','%b %d, %Y',"
            "'%B %d, %Y','%d %b %Y','%Y/%m/%d','%Y/%m/%d %H:%M:%S']))")


def source_keys(db, catalog, statement, *, max_fields=10):
    """Only expose a suffix when namespaces are constant, lossless and overlap.

    Evidence of a technically possible key, *not* a recommendation to merge.
    Identity is case-sensitive and leading zeroes survive. The business meaning
    of a key must still be stated by the request or the source documentation.
    """
    fields = sorted((table, c) for table, meta in catalog.items() for c in meta["columns"]
                    if re.search(r"_(?:id|ref)$", c, re.I) and
                    re.search(r"(?<!\w)" + re.escape(c) + r"(?!\w)", statement, re.I))
    additions, evidence, profiles = defaultdict(dict), [], {}
    if not 2 <= len(fields) <= max_fields:
        return additions, evidence
    for t, c in fields:
        field = f"trim(cast({quote(c)} as varchar))"
        token = f"nullif(regexp_extract({field}, '^[a-zA-Z][a-zA-Z0-9]*[_-]([0-9]+)$', 1),'')"
        query = (f"SELECT count({quote(c)}),count({token}),count(distinct {quote(c)}),"
                 f"count(distinct {token}),count(distinct regexp_replace({field}, '[0-9]+$', '')) "
                 f"FROM {quote(t)}")
        n, parsed, count, after, prefixes = db.execute(query).fetchone()
        if n == parsed and count == after and prefixes == 1 and after >= 2:
            profiles[t, c] = (n, count, token)
    for left, right in itertools.combinations(profiles, 2):
        if left[0] == right[0] or left[1] == right[1]:
            continue
        pair = (left, right)
        if all(profiles[p][0] != profiles[p][1] for p in pair):
            continue
        def overlap(prepared):
            branches = []
            for t, c in pair:
                key = profiles[t, c][2] if prepared else f"cast({quote(c)} as varchar)"
                branches.append(f"SELECT {key} AS token FROM {quote(t)} WHERE {quote(c)} IS NOT NULL")
            return db.execute("SELECT count(*) FROM (" + " INTERSECT ".join(branches) + ")").fetchone()[0]
        after = overlap(True)
        if after < 2 or after * 2 < min(profiles[p][1] for p in pair):
            continue
        before = overlap(False)
        if after <= before:
            continue
        for t, c in pair:
            additions[t]["token_" + c] = profiles[t, c][2]
        evidence.append(dict(columns=[list(left), list(right)], distinct=[profiles[p][1] for p in pair],
                             raw_overlap=before, matched=after, collisions=0, verified="technical_overlap_only"))
    return additions, evidence


def one(column, pattern, group=0):
    found = f"list_distinct(regexp_extract_all({quote(column)}, {literal(pattern)}, {group}))"
    return f"CASE WHEN len({found}) = 1 THEN list_extract({found}, 1) END"


def _role_fields(cols, fn):
    """Typed extractors depend only on field signatures. No query-dependent views."""
    from . import prose
    fields, notes = {}, []
    if "Patient_description" in cols:
        c = "Patient_description"
        fields["participant_token"] = "upper(" + one(c, r"(?i)\bTCGA-[A-Z0-9]{2}-[A-Z0-9]{4}\b") + ")"
        fields["vital_status_text"] = "lower(" + one(c, r"(?i)vital[ _-]status[^.;]{0,25}\b(alive|dead)\b", 1) + ")"
        fields["sex_text"] = "lower(" + one(c, r"(?i)\b(?:male|female)\b") + ")"
        notes.append("participant_token extracts the participant barcode. Patient_description is narrative, "
                     "never an equality key. sex_text and vital_status_text are lowercase. "
                     "A diagnosis name and a documented cohort abbreviation are distinct fields.")
    if "Project_Information" in cols:
        types = {"repository": "VARCHAR", "reported_stars": "BIGINT", "reported_forks": "BIGINT",
                 "reported_open_issues": "BIGINT"}
        fn("nx_repository", prose.repository, ["VARCHAR"], types)
        for name in types:
            fields[name] = f'(nx_repository("Project_Information")).{name}'
        notes.append("Repository and counters extracted only when mentions agree. Use repository for name joins.")
    if "Licenses" in cols:
        fields["license_tags"]='try_cast(try_cast("Licenses" as JSON) AS VARCHAR[])'
        owner="project" if "Project_Information" in cols else "package version" if "VersionInfo" in cols else "record"
        notes.append("license_tags is a list of licenses belonging to the "+owner+" only.")
    if "VersionInfo" in cols:
        fields["is_release"] = "try_cast(json_extract(try_cast(\"VersionInfo\" as json),'$.IsRelease') as boolean)"
        fields["version_ordinal"] = "try_cast(json_extract(try_cast(\"VersionInfo\" as json),'$.Ordinal') as bigint)"
        notes.append("Version ordinal is the source ordering within a package, not lexical version text.")
    if {"review_id","business_ref","rating"} <= set(cols):
        notes.append("The source provides one rating observation per review, not a stored business score. "
                     "Use the mean of the eligible rating observations for an overall average rating. "
                     "A mean of means weights businesses equally; use it only for a request for that grain. "
                     "Do not multiply observations by joining extra categories before averaging.")
    if {"CaseId__c","NewValue__c","Field__c","OldValue__c"} <= set(cols):
        notes.append("This is event history, not one row per case. Choose the documented event type; "
                     "old/new values refer to different owners when an assignment changes. "
                     "For a handling-volume threshold, count distinct assigned cases across the entire "
                     "eligible workload. Do not restrict this population by filters only needed to compute "
                     "an outcome (for example whether a closing time is measurable).")
    if "description" in cols and {"gmap_id", "business_id"}.intersection(cols):
        types = {"location_city": "VARCHAR", "location_state": "VARCHAR", "category_labels": "VARCHAR[]",
                 "takes_credit_cards": "BOOLEAN", "has_bike_parking": "BOOLEAN",
                 "has_business_parking": "BOOLEAN", "has_wifi": "BOOLEAN"}
        fn("nx_directory", prose.directory, ["VARCHAR", "VARCHAR"], types, include_nulls=True)
        attrs = 'cast("attributes" AS VARCHAR)' if "attributes" in cols else "NULL"
        for name in types if "attributes" in cols else ("location_city", "location_state"):
            fields[name] = f'(nx_directory("description", {attrs})).{name}'
        notes.append("City and two-letter state parsed from prose. Missing values stay NULL.")
        if "attributes" in cols:
            notes.append("category_labels is a list. Service flags decode embedded dictionaries and strings.")
        if {"hours", "gmap_id"} <= set(cols):
            fn("nx_close", prose.weekday_close, ["VARCHAR"], "INTEGER")
            fields["weekday_latest_close_minutes"] = 'nx_close(cast("hours" as varchar))'
            notes.append("Latest weekday closing time in minutes since midnight. Overnight ends exceed 1440.")
    if {"details", "book_id"} <= set(cols):
        year = one("details", r"(?i)\b(?:released in|published in|issued in|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?: [0-9]{1,2},)?)\s+((?:18|19|20)[0-9]{2})\b", 1)
        fields["publication_year"] = f"try_cast({year} as integer)"
        fields["language_text"] = one("details",r"(?i)\b(?:language(?: is)?|written in|published in|in)\s*:?\s*(English|Spanish|German|French|Italian|Chinese|Japanese)\b",1)
        notes.append("Derived textual publication year and language may be null. Raw details preserved.")
    if {"title", "description", "article_id"} <= set(cols):
        fn("nx_topic", prose.topic, ["VARCHAR", "VARCHAR"], "VARCHAR", include_nulls=True)
        fields["estimated_category"] = 'nx_topic("title","description")'
        notes.append("Estimated category is a local title/body classifier, fallible, not a source label. "
                     "The field uses the category names and spelling from the supplied taxonomy.")
    if "Company Description" in cols:
        fn("nx_company", prose.company, ["VARCHAR"], "VARCHAR")
        fields["company_name"] = 'nx_company("Company Description")'
        notes.append("Company name from introductory prose, unmatched labels remain NULL.")
    return fields, notes


def _tracks(db, table):
    from .track_aliases import aliases
    rows = db.execute(f'SELECT track_id, title, artist, album FROM {quote(table)} ORDER BY track_id LIMIT 200001').fetchall()
    if not rows or len(rows) > 200000 or any(r[0] is None for r in rows) or len({r[0] for r in rows}) != len(rows):
        return None
    records, report = aliases(rows)
    import pyarrow as pa
    db.register("nx_track_identity_map", pa.Table.from_pylist(records))
    return report


def _shards(db, catalog):
    """Reassemble ALL sibling shards, including minorities with different storage types."""
    groups = defaultdict(list)
    for t, meta in catalog.items():
        cols = meta["columns"]
        if {"Date", "Open", "High", "Low", "Close", "Adj Close", "Volume"} <= set(cols):
            groups[meta.get("source", "")].append(t)
    views, superseded = {}, set()
    for tables in groups.values():
        if len(tables) < 2 or not any("__source_table" in catalog[t]["columns"] for t in tables):
            continue
        parts = []
        for t in sorted(tables):
            cols = catalog[t]["columns"]
            require(set(cols) <= {"Date", "Open", "High", "Low", "Close", "Adj Close", "Volume", "__source_table"},
                    "unrecognized_shard")
            key = '"__source_table"' if "__source_table" in cols else literal(t)
            fields = [f'{key} AS "Symbol"', 'try_cast("Date" AS DATE) AS "Date"']
            fields.extend(f"try_cast({quote(c)} as double) AS {quote(c)}" for c in
                          ("Open", "High", "Low", "Close", "Adj Close", "Volume"))
            parts.append("SELECT " + ", ".join(fields) + " FROM " + quote(t))
        name = "nx_all_shards"
        require(name not in views and name not in catalog, "shard_name_conflict")
        statement = " UNION ALL ".join(parts)
        db.execute(f"CREATE TEMP VIEW {quote(name)} AS " + statement)
        views[name] = dict(columns={"Symbol": "VARCHAR", "Date": "DATE", **{c:"DOUBLE" for c in
                           ("Open", "High", "Low", "Close", "Adj Close", "Volume")}},
                           description="All source partitions including minority column types. Symbol=original shard.",
                           tables=sorted(tables), sql_sha256=hashlib.sha256(statement.encode()).hexdigest())
        superseded.update(tables)
    return views, superseded


def prepare_relations(db, catalog, description="", *, roles=False, existing=()):
    """Return model-visible catalog + private lineage. Raw relations are never replaced."""
    require(db.execute("SELECT current_setting('enable_external_access'),current_setting('lock_configuration')"
                       ).fetchone() == (False, True), "source_session_not_locked")
    fn_created = set()
    def fn(name, function, args, returns, include_nulls=False):
        if name not in fn_created:
            if not include_nulls:
                function = _null_safe(function)
            db.create_function(name, function, args, returns, null_handling="special")
            fn_created.add(name)
    from .role_dictionary import glossary, market_roles, repository_roles
    market = {}
    if roles:
        from . import publication_roles
        shards, superseded = _shards(db, catalog)
        shards.update(repository_roles(db, catalog))
        shards.update(publication_roles.from_catalog(db, catalog))
        market = market_roles(db, catalog)
    else:
        shards, superseded = {}, set()
    plans, edges = source_keys(db, {t:c for t,c in catalog.items() if t not in superseded}, description)
    observed = {t: {k:m[k] for k in ("columns","description","aggregation") if k in m}
                for t,m in shards.items()}
    log = dict(edges=edges, views=shards, exclusions=sorted(superseded))
    declared = {n.casefold() for n in catalog}
    clean_ids = roles and "leading #" in description and "whitespace" in description
    for table in sorted(catalog):
        if table in superseded:
            continue
        meta = catalog[table]
        cols = meta["columns"]
        if table in existing:
            observed[table] = {k: meta[k] for k in ("columns", "description") if k in meta}
            continue
        additions = dict(plans.get(table, {}))
        notes = [meta["description"]] if meta.get("description") else []
        if additions:
            notes.append("token_ fields preserve digit suffix including zeros. Suffixes overlap and are "
                         "collision-free within each column. Check scope against documentation before joining.")
        if roles:
            extras, note = _role_fields(cols, fn)
            additions.update(extras)
            notes.extend(note)
            tags = glossary(description,cols)
            if tags:
                additions.update(tags)
                notes.append("documented_tags_ contains codes whose documented meaning occurs in "
                             "the free text; use list_contains on this list.")
                for c,expr in tags.items():
                    # Scalar code is absent if two definitions may apply. Never choose the first match.
                    additions["unambiguous_"+c.removeprefix("documented_tags_")+"_code"]=(
                        f"CASE WHEN len({expr})=1 THEN list_extract({expr},1) END")
                notes.append("unambiguous_*_code is the single documented abbreviation when exactly "
                             "one glossary phrase occurs; unmatched and ambiguous descriptions stay NULL.")
            if table in market:
                additions.update(market[table])
                notes.append("Exchange metadata joined to a local geographic dictionary; "
                             "Index is the source identifier for an index. index_name is only an inferred "
                             "display alias; preserve the source identifier unless display names are requested.")
        source = quote(table)
        selected, replacements = [], {}
        if (roles and "estimated_category" in additions and "nx_private_topics" not in declared
                and "local_topic" not in cols):
            from .text_topics import fit_source
            from .editorial import CLASSES
            use_editorial = all(name.casefold() in description.casefold() for name in CLASSES)
            facts=fit_source(db,table,editorial=use_editorial)
            if facts:
                declared.add("nx_private_topics")
                source+=" LEFT JOIN nx_private_topics USING(article_id)"
                additions["estimated_category"]="local_topic"
                if facts.get("method") == "editorial_source_refit":
                    notes.append("Category estimates use a local text model fitted on this corpus. "
                                 "These are estimates, not recorded labels." +
                                 (" Approximately balanced initial predictions use a symmetric prior."
                                  if facts["symmetric_prior"] else ""))
                else:
                    notes.append("Category estimates use source-local headline and body topic clusters.")
                log["views"].setdefault("nx_private_topics",dict(table=table,**facts))
        if roles and {"track_id", "title", "artist", "album"} <= set(cols) and "nx_track_identity_map" not in declared:
            facts = _tracks(db, table)
            if facts:
                declared.add("nx_track_identity_map")
                source += " LEFT JOIN nx_track_identity_map USING(track_id)"
                additions.update({x:quote(x) for x in ("song_id", "title_key", "artist_keys", "song_title", "song_display")})
                notes.append("One row per original track. song_id groups candidates by title, artist aliases "
                             "and album evidence. Normalized artist_keys list, title_key has no spaces. "
                             "Keep original sale grain. Display labels never use revenue.")
                log["alias_evidence"] = facts
        for c, typ in cols.items():
            field = quote(c)
            kind = str(typ).upper()
            if "VARCHAR" in kind or kind == "TEXT":
                if re.search(r"(?:^date$|^time$|_since$|(?:^|_)(?:created|ended|updated)_at$|(?:date|time)(?:__c)?$)", c, re.I):
                    if not (c.lower().endswith("_date") and "Patents_info" in cols):
                        additions["parsed_" + c] = mixed_time(field)
                if clean_ids:
                    simple = f"trim({field})"
                    if re.search(r"(?:id|ref)(?:__c)?$", c, re.I):
                        simple = f"ltrim({simple}, '#')"
                    replacements[c] = simple
            selected.append(f"{replacements.get(c,field)} AS {field}")
        if any(c.startswith("parsed_") for c in additions):
            notes.append("Use parsed_ timestamps for calendar filters and time math; original strings retained.")
        if replacements:
            notes.append("This text view trims whitespace, strips documented leading # on IDs. Compare directly.")
        if not additions and not replacements:
            observed[table] = {k:meta[k] for k in ("columns", "description") if k in meta}
            continue
        alias = "nx_" + table
        require(alias.casefold() not in declared and len(set(c.casefold() for c in [*cols,*additions]))
                == len(cols)+len(additions), "feature_name_collision")
        declared.add(alias.casefold())
        selected.extend(f"{expr} AS {quote(c)}" for c, expr in additions.items())
        stmt = f"CREATE TEMP VIEW {quote(alias)} AS SELECT " + ", ".join(selected) + " FROM " + source
        db.execute(stmt)
        observed[alias] = dict(columns={x[0]:x[1] for x in db.execute("DESCRIBE " + quote(alias)).fetchall()},
                               description="Current rows from " + table + ". " + " ".join(notes))
        log["views"][alias] = dict(table=table, expressions=additions, normalized=replacements,
                                   sql_sha256=hashlib.sha256(stmt.encode()).hexdigest())
    if roles:
        from .role_dictionary import measured_roles
        measured_roles(db,observed,log)
    return observed, log


def _null_safe(function):
    def wrapped(value):
        return None if value is None else function(value)
    return wrapped
