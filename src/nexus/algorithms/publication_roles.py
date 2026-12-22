"""Typed text, directed references and hierarchical classifications from live source tables.

Ported from Nexus' patents_relational_material reader. Reconstruct inside every
permitted session, with no precomputed tables, task inputs or external lookups.
"""
from datetime import date
from functools import lru_cache
from hashlib import sha256
import json
import re

from .sql_checks import quote, require

_APPLICATION = re.compile(r"\((?:app(?:lication)?\.?\s+)?(?:id|no\.?|number)\s+([A-Z]{2}-[A-Z0-9][A-Z0-9-]*)\)", re.I)
_PUBLICATION = re.compile(r"\b(?:publication|pub\.?)\s+(?:number|no\.?)\s+([A-Z]{2}-[A-Z0-9][A-Z0-9-]*)\b", re.I)
_AFTER = re.compile(r"\b(?:held by|owned by|assigned to|belonging to|belongs to)\s+(.+)$", re.I)
_BEFORE = re.compile(r"^(.+?)\s+(?:holds|owns|filed|is the owner of)\s+(?:(?:the|an?)\s+)?"
                     r"(?:[A-Z]{2}\s+)?(?:patent\s+)?(?:application|filing)\s*$", re.I)
_END = re.compile(r"(?:,?\s+with|\s+and\s+has|\s+has)\s*$", re.I)
_MONTHS = {}
for i, month in enumerate("january february march april may june july august september october november december".split(), 1):
    _MONTHS[month[:3]] = _MONTHS[month] = i
_MONTHS["sept"] = 9


def identity(text):
    if not text or len(text) > 2000:
        return None, None, None
    apps, pubs = list(_APPLICATION.finditer(text)), list(_PUBLICATION.finditer(text))
    actor = None
    app = apps[0] if len(apps) == 1 else None
    pub = pubs[0] if len(pubs) == 1 else None
    if pub and app and app.end() <= pub.start():
        between = _AFTER.search(text[app.end():pub.start()])
        leading = _BEFORE.fullmatch(text[:app.start()])
        if between and not leading:
            actor = _END.sub("", between[1]).strip(" ,.")
        elif leading and not between:
            actor = leading[1].strip()
    return (pub[1].upper() if pub else None, app[1][:2].upper() if app else None,
            actor if actor and actor != "[]" else None)


def event_date(raw):
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str) or len(raw)>80:
        return None
    raw = raw.strip().casefold()
    if re.fullmatch(r"(?:\d{4}-\d\d-\d\d|\d{8})", raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None
    raw = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", raw)
    raw = re.sub(r"\b(?:dated|on|the|of|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|[,.]", " ", raw)
    parts = raw.split()
    if len(parts) != 3:
        return None
    months = [_MONTHS[t] for t in parts if t in _MONTHS]
    years = [int(t) for t in parts if re.fullmatch("[0-9]{4}", t)]
    days = [int(t) for t in parts if re.fullmatch("[0-9]{1,2}", t)]
    if len(months) == len(years) == len(days) == 1:
        try:
            return date(years[0], months[0], days[0])
        except ValueError:
            pass
    return None


def _objects(text):
    if not text:
        return ()
    require(isinstance(text, str) and len(text) <= 4000000, "document_array_size")
    objects = json.loads(text)
    require(isinstance(objects,list) and all(isinstance(x,dict) for x in objects), "document_array_shape")
    return objects


def _bind(db, name, types, columns):
    import pyarrow as pa
    arrays = [pa.array(v, type=tp) for tp,v in zip(types.values(),columns,strict=True)]
    db.register(name, pa.Table.from_arrays(arrays,names=list(types)))


def from_catalog(db, catalog):
    """Primary classifications can be many-to-many at each depth. Never join a leaf straight to a level."""
    sources = [t for t,c in catalog.items() if
               {"Patents_info","filing_date","grant_date","publication_date","cpc","citation"}<=set(c["columns"])]
    dimensions = [t for t,c in catalog.items() if {"symbol","level","parents","titleFull"}<=set(c["columns"])]
    if len(sources)!=1 or len(dimensions)!=1:
        return {}
    import pyarrow as pa
    require(db.execute("SELECT current_setting('enable_external_access'),current_setting('lock_configuration')"
                       ).fetchone() == (False, True), "source_session_not_locked")
    src, dim = sources[0], dimensions[0]
    outputs = {"nx_documents", "nx_doc_class", "nx_doc_refs", "nx_primary_groups", "nx_citations",
               "nx_class_activity"}
    require(not {t.casefold() for t in catalog} & outputs, "reserved_source_name")
    parse = lru_cache(maxsize=65536)(event_date)
    row_types = dict(record_key=pa.string(),publication_number=pa.string(),country_code=pa.string(),
                     assignee=pa.string(),filing_on=pa.date32(),grant_on=pa.date32(),publication_on=pa.date32())
    columns = [[] for _ in row_types]
    doc_keys = set()
    codes,refs = ([],[]),([],[])
    statement = ("SELECT Patents_info, filing_date, grant_date, publication_date, cpc, citation "
                 "FROM "+quote(src))
    cursor = db.execute(statement)
    while batch:=cursor.fetchmany(1024):
        for text, filed, granted, published, cpc, citation in batch:
            require(isinstance(text,str) and text and len(doc_keys)<400000, "publication_scope")
            key = sha256(text.encode()).hexdigest()[:24]
            require(key not in doc_keys, "ambiguous_publication")
            doc_keys.add(key)
            record = (key,*identity(text),parse(filed),parse(granted),parse(published))
            for column,value in zip(columns,record,strict=True):
                column.append(value)
            primary = {x["code"].strip() for x in _objects(cpc)
                       if x.get("first") in (True,"true","1") and isinstance(x.get("code"),str)}
            links = {x["publication_number"].strip().upper() for x in _objects(citation)
                     if isinstance(x.get("publication_number"),str)}
            for group,items in [(codes,primary),(refs,links)]:
                valid = sorted(items-{""})
                group[0].extend([key]*len(valid))
                group[1].extend(valid)
            require(len(refs[0])<=3000000 and len(codes[0])<=1500000,"publication_edge_count")
    parse.cache_clear()
    _bind(db,"nx_documents",row_types,columns)
    _bind(db,"nx_doc_class",dict(record_key=pa.string(),leaf=pa.string()),codes)
    _bind(db,"nx_doc_refs",dict(source_key=pa.string(),target_no=pa.string()),refs)
    proof = dict(records=len(doc_keys),id_parsed=len(columns[1])-columns[1].count(None),
                 actor_parsed=len(columns[3])-columns[3].count(None),primary=len(codes[0]),references=len(refs[0]))
    del columns, doc_keys, refs, codes
    dimension = quote(dim)
    # A nomenclature level is an attribute of this dictionary, not a code length.
    # Re-derive the equivalence on every source. Mixed or partial levels do not certify it.
    subclass = "regexp_full_match(symbol, '[A-Z][0-9]{2}[A-Z]')"
    levels = db.execute(f"""SELECT level::INTEGER,count(*),countif({subclass})
        FROM {dimension} GROUP BY 1 ORDER BY 1""").fetchall()
    matches = [(l,n,m) for l,n,m in levels if m]
    level_note = ""
    if len(matches)==1 and matches[0][0] is not None and matches[0][1]==matches[0][2]:
        proof["subclass_level"], proof["subclass_codes"], _ = matches[0]
        level_note = (" All four-character CPC subclasses and only these have group_level="
                      +str(proof["subclass_level"])+" in the supplied dictionary. Code length is not a level.")
    # Keep all levels declared by the authority. A document with two primary
    # leaves sharing an ancestor contributes only once to that ancestor.
    groups = f"""
        WITH tree AS (
          SELECT symbol AS leaf, unnest(list_prepend(symbol, coalesce(CAST(CAST(parents AS JSON) AS VARCHAR[]), []))) AS ancestor
          FROM {dimension} WHERE symbol IN (SELECT leaf FROM nx_doc_class)
        ), membership AS (
          SELECT DISTINCT c.record_key,t.ancestor FROM nx_doc_class c JOIN tree t USING(leaf)
        )
        SELECT m.record_key, d.symbol AS group_code, d.level::INTEGER AS group_level, d.titleFull AS full_title,
               regexp_full_match(d.symbol, '[A-Z][0-9]{{2}}[A-Z]') AS is_subclass,
               p.country_code, p.assignee, p.filing_on, p.grant_on, p.publication_on
        FROM membership m JOIN {dimension} d ON d.symbol=m.ancestor JOIN nx_documents p USING(record_key)"""
    links = """WITH targets AS (
          SELECT publication_number, min(record_key) AS target_key FROM nx_documents
          WHERE publication_number IS NOT NULL GROUP BY 1 HAVING count(*)=1
        )
        SELECT r.source_key AS citing_key, t.target_key AS cited_key,
               a.assignee AS citing_assignee, b.assignee AS cited_assignee
        FROM nx_doc_refs r JOIN targets t ON t.publication_number=r.target_no
        JOIN nx_documents a ON a.record_key=r.source_key JOIN nx_documents b ON b.record_key=t.target_key"""
    annual = """SELECT group_code,group_level, full_title, year(filing_on) AS filing_year,
                       count(DISTINCT record_key) AS filing_count
                FROM nx_primary_groups WHERE filing_on IS NOT NULL GROUP BY 1,2,3,4"""
    for name,sql in [("nx_primary_groups",groups),("nx_citations",links),("nx_class_activity",annual)]:
        db.execute("CREATE TEMP VIEW "+name+" AS "+sql)
    result = {}
    for name,sql,desc in [
        ("nx_documents",statement,"One publication per record_key. Source text parsed into application country "
            "and assignee; dates are distinct roles. Missing information stays NULL."),
        ("nx_primary_groups",groups,"Each publication's primary CPC membership expanded to every documented ancestor "
            "and itself. One row per (record_key,group_code). Filter group_level for the requested depth. "
            "is_subclass identifies CPC subclasses. full_title comes from the matching definition. "
            "country_code uses two-letter codes, filing_on and grant_on are distinct dates. "
            "Count distinct record_key for volume. Do not reduce an entire year to a single event."+level_note),
        ("nx_class_activity",annual,"Yearly activity of all primary groups at all levels. filing_count is the "
            "number of distinct documents per group per filing year. Years with no filings are omitted. "
            "Unfiltered totals only. For a country, assignee or grant interval aggregate nx_primary_groups instead."),
        ("nx_citations",links,"One directed link per citing_key to cited_key with an unambiguous local publication "
            "number. Use the appropriate endpoint as record_key to look up document classifications.")]:
        result[name]=dict(description=desc,columns={r[0]:r[1] for r in db.execute("DESCRIBE "+name).fetchall()},
                          tables=[src,dim] if name in {"nx_primary_groups","nx_class_activity"} else [src],
                          counts=proof,sql_sha256=sha256(sql.encode()).hexdigest())
    # These totals are usable at the listed class/year grain only. Joining
    # them to the list of classified records cannot recover a filtered count.
    result["nx_class_activity"]["aggregation"]=activity_grain()
    return result


def activity_grain():
    return dict(
        relations=["nx_documents","nx_primary_groups"],
        omitted=["record_key","country_code","assignee","grant_on","publication_on","filing_on"])
