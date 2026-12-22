"""Optional local source roles. Never reads a previous answer or model trace."""
import re

from .sql_checks import quote
from .evidence import literal


# Public exchange/ticker geography used by our pre-existing index metadata reader.
# This maps names, not daily metrics, dates or rankings. Only attach to a current
# ticker when an actual Exchange label in the permitted source also corroborates it.
EXCHANGE_LINKS = {
    "000001.SS": ("Shanghai Stock Exchange", "Shanghai Composite", "China", "Asia"),
    "399001.SZ": ("Shenzhen Stock Exchange", "Shenzhen Component", "China", "Asia"),
    "GDAXI": ("Frankfurt Stock Exchange", "DAX", "Germany", "Europe"),
    "GSPTSE": ("Toronto Stock Exchange", "S&P/TSX Composite", "Canada", "North America"),
    "HSI": ("Hong Kong Stock Exchange", "Hang Seng Index", "Hong Kong", "Asia"),
    "IXIC": ("NASDAQ", "NASDAQ Composite", "United States", "North America"),
    "J203.JO": ("Johannesburg Stock Exchange", "FTSE/JSE All Share", "South Africa", "Africa"),
    "N100": ("Euronext", "Euronext 100", "Europe", "Europe"),
    "N225": ("Tokyo Stock Exchange", "Nikkei 225", "Japan", "Asia"),
    "NSEI": ("National Stock Exchange of India", "Nifty 50", "India", "Asia"),
    "NYA": ("New York Stock Exchange", "NYSE Composite", "United States", "North America"),
    "SSMI": ("SIX Swiss Exchange", "Swiss Market Index", "Switzerland", "Europe"),
    "TWII": ("Taiwan Stock Exchange", "Taiwan Weighted Index", "Taiwan", "Asia"),
}



def glossary(terms, fields):
    """Bind literal definitions in a source's own documentation to free-text columns."""
    names = [t for t in fields if t.casefold().endswith(("description","details","note","notes"))]
    if not names:
        return {}
    aliases = re.findall(r"\b([A-Z][A-Z0-9_]{1,16})\s+means\s+([A-Za-z][A-Za-z -]{2,55})(?=[.,;\n]|$)",terms)
    if not aliases or len(aliases)>16 or len(aliases)!=len(dict(aliases)):
        return {}
    results = {}
    for field in names:
        parts = [f"CASE WHEN contains(lower({quote(field)}), {literal(label.strip().lower())}) "
                 f"THEN {literal(code)} END" for code,label in aliases]
        results["documented_tags_"+field] = "list_filter([" + ",".join(parts) + "], x -> x IS NOT NULL)"
    return results


def measured_roles(db, observed, log):
    """Test relationships by role and exact intersection, with no question or row samples."""
    signatures = (("participant_token","ParticipantBarcode"),("repository","ProjectName"))
    for left_name,right_name in signatures:
        left=[t for t,m in observed.items() if left_name in m["columns"]]
        right=[t for t,m in observed.items() if right_name in m["columns"]]
        if len(left)!=1 or not right or len(right)>6:
            continue
        a=left[0]
        left_expr=f"SELECT {quote(left_name)} AS val FROM {quote(a)} WHERE {quote(left_name)} IS NOT NULL"
        n,unique=db.execute(f"SELECT count(*), count(distinct val) FROM ({left_expr})").fetchone()
        if n==0 or unique!=n:
            continue
        for b in sorted(right):
            if a==b:
                continue
            right_expr=f"SELECT {quote(right_name)} AS val FROM {quote(b)} WHERE {quote(right_name)} IS NOT NULL"
            overlap=db.execute(f"SELECT count(*) FROM ({left_expr} INTERSECT {right_expr})").fetchone()[0]
            if overlap<2:
                continue
            log["edges"].append(dict(columns=[[a,left_name],[b,right_name]],matched=overlap,
                                       left_unique=True,verified="technical_overlap_only"))
            observed[a]["description"] = observed[a].get("description","") + (
                f" Source probe: {a}.{left_name} is unique among known values and overlaps "
                f"{b}.{right_name} by direct equality. Check role before use.")


def market_roles(db, catalog):
    tables = [k for k,m in catalog.items() if {"Exchange","Currency"} <= m["columns"].keys()]
    if len(tables)!=1:
        return {}
    labels = {x[0] for x in db.execute("SELECT DISTINCT Exchange FROM " + quote(tables[0]) + " LIMIT 1000").fetchall()}
    supported = {k:v for k,v in EXCHANGE_LINKS.items() if v[0] in labels}
    if not supported:
        return {}
    out = {}
    for table,meta in catalog.items():
        if {"Index","Open","High","Low","Close","Date"} <= meta["columns"].keys():
            out[table] = {key:"CASE " + quote("Index") + " " +
                " ".join("WHEN "+literal(k)+" THEN "+literal(v[i]) for k,v in supported.items())+" END"
                for i,key in enumerate(("exchange_name","index_name","market_country","market_region"))}
    return out


def repository_roles(db, catalog):
    """SQL counterpart of github_repository_facts; no all-row Python regex UDF."""
    if not all(t in catalog and set(cols) <= catalog[t]["columns"].keys() for t,cols in {
            "contents":("id","sample_repo_name","sample_path","repo_data_description","content"),
            "files":("repo_name","path","id","ref","symlink_target"),"languages":("repo_name","language_description")}.items()):
        return {}
    views = {
        "nx_repository_files": (r"""
            SELECT f.repo_name, f.path, f.id AS file_id, f.ref, f.symlink_target,
                   lower(regexp_extract(replace(f.path,chr(92),'/'),'[^/]+$')) AS file_name,
                   lower(nullif(regexp_extract(f.path,'(\.[a-zA-Z0-9]+)$',1),'')) AS extension,
                   CASE WHEN regexp_matches(c.repo_data_description,'(?i)\bnon[- ]binary\b') THEN false
                        WHEN regexp_matches(c.repo_data_description,'(?i)\bbinary\b') THEN true END AS is_binary,
                   try_cast(replace(regexp_extract(c.repo_data_description,'(?i)\b([0-9][0-9,]*)\s+(?:times|copies)\b',1),
                                    ',','') as bigint) AS copy_count,
                   c.content, c.repo_data_description
              FROM files f LEFT JOIN contents c ON f.id=c.id""",
            "Every original file occurrence with blob metadata, lowercase extension and file name. "
            "Distinct from the arbitrary sample path on contents. Null means the source was inconclusive."),
        "nx_repository_languages": (r"""
            WITH prose AS (
                SELECT repo_name, regexp_replace(regexp_replace(regexp_replace(language_description,
                 '^(The codebase includes: |This repository is mainly written in |The majority of the code is in |While most of the project is built in |This project is built entirely in |Nearly all of the code is in )',''),
                 ', (with additional code in |followed by |it also incorporates )',', ','g'),
                 ', totaling ([0-9,]+) bytes\.', ' (\1 bytes)') AS body FROM languages),
            tags AS (SELECT repo_name, unnest(regexp_extract_all(body,
                  '(?:^|, )([^,]+?) \(([0-9,]+) bytes(?: of code)?\)', ['language','amount'])) AS kv FROM prose)
            SELECT repo_name, lower(trim(kv.language)) AS language,
                 try_cast(replace(kv.amount,',','') as bigint) AS byte_count FROM tags""",
            "One allocation per repository language and measured byte count. Case-folded language names.")
    }
    import hashlib
    results={}
    for t,(sql,details) in views.items():
        if t.casefold() in {name.casefold() for name in catalog}:
            raise ValueError("reserved_source_name")
        db.execute("CREATE TEMP VIEW "+quote(t)+" AS "+sql)
        results[t] = dict(description=details, columns={x[0]:x[1] for x in db.execute("DESCRIBE "+quote(t)).fetchall()},
                          sql_sha256=hashlib.sha256(sql.encode()).hexdigest())
    return results
