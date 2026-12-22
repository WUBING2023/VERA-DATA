"""Compile declared column rules and validate a materialized SELECT independently.

All inputs are declared schema, user descriptions and aggregate diagnostics. No
reference data, score, dataset name or stored query is needed for this planner.
"""
from collections import defaultdict
import difflib
import re

from .sql_checks import quote, require


def words(s):
    split = re.sub(r"([a-z\d])([A-Z])", r"\1 \2", str(s))
    return re.findall(r"[a-z\d]+|[\u4e00-\u9fff]", split.lower())


def _normalized(s):
    return " ".join(words(s))


def _declared_fields(text, columns):
    result = []
    clause = re.split(r"\bcoalesc\w*\b|优先", text.lower(), maxsplit=1)[-1]
    for token in re.findall(r"\b[a-z][a-z0-9_]*\b", re.split(r"[.;]",clause)[0]):
        if token in columns:
            match = token
        elif "_" in token and len(token)>6:
            candidates = difflib.get_close_matches(token, columns, n=2, cutoff=.93)
            if len(candidates) != 1:
                continue
            match = candidates[0]
        else:
            continue
        if match not in result:
            result.append(match)
    return result


def _dbt_fields(text):
    clause = re.search(r"\bfrom\s+(.+?)(?:[.;]|$)", text, re.I)
    if not clause:
        return []
    labels = re.findall(r"\b\w+_\w+\b", clause[1])
    return labels if len(labels) >= 1 else []


def dbt_surrogate_key(columns):
    """dbt_utils.generate_surrogate_key, default NULL sentinel, in DuckDB."""
    require(columns and len(columns) <= 32, "missing_surrogate_inputs")
    pieces = [f"coalesce(cast({quote(col)} as varchar), '_dbt_utils_surrogate_key_null_')" for col in columns]
    return "md5(" + " || '-' || ".join(pieces) + ")"


def semantic_plan(public):
    by_description, names, locations = defaultdict(list), set(), defaultdict(list)
    for t, meta in public["tables"].items():
        for column, item in meta["columns"].items():
            names.add(column.casefold())
            locations[column.casefold()].append(t)
            desc = _normalized(item.get("description") or "")
            if len(desc) >= 14:
                by_description[desc].append(t+"."+column)
    result = []
    for field in public["model"]["columns"]:
        label = field["name"].strip()
        desc = field.get("description") or ""
        detail = desc.casefold()
        key = _normalized(detail)
        planned = {"name":label}
        choices = by_description.get(key, ())
        if len(choices) == 1:
            planned["exact_documentation"] = choices[0]
        if "coalesc" in detail or "优先" in detail:
            bindings = _declared_fields(detail, names)
            if len(bindings) >= 2:
                planned["coalesce_in_order"] = bindings
                alternatives = {t:[c for c in bindings if t in locations[c]] for t in locations[bindings[0]]}
                partial = {t:cs for t,cs in alternatives.items() if len(cs)<len(bindings)}
                if partial:
                    planned["only_these_operands_exist_here"] = partial
        if "dbt" in detail and "surrogate" in detail:
            labels = _dbt_fields(desc)
            if labels:
                planned.update(surrogate_inputs=labels, dbt_expression=dbt_surrogate_key(labels))
        if field.get("format") and str(field["format"]).endswith(" UTC"):
            planned["clock"] = "UTC; in a UTC session return an explicit TIMESTAMPTZ, not a naive text date"
        if re.search(r"(\b(?:set to |default(?:s to)? |be )0 if|\bnull\b.{0,14}\bzero\b|缺失.{0,4}0)",detail):
            planned["no_null"] = True
        if re.search(r"\b(?:percentage|percent of|proportion|ratio of)\b|占比|百分比",detail):
            planned["fraction"] = "separate numerator and denominator cohort; verify scale, zero population and unit"
        if re.search(r"\bties (?:broken|resolved) (?:by|in)\b|并列",detail):
            planned["winner"] = "group at the ranked entity before ordering; use the documented tie rule"
        if len(planned)>1:
            result.append(planned)
    return result


def ordered_projection(sql, actual, required):
    """Reorder only a lossless declared subset with unambiguous names."""
    folded = [c.casefold() for c in actual]
    if not required or len(set(folded)) != len(folded) or len({x.casefold() for x in required}) != len(required):
        return None
    if not {x.casefold() for x in required} <= set(folded):
        return None
    return "SELECT " + ", ".join(quote(x) for x in required) + " FROM (" + sql.strip().rstrip(";") + ") AS nx_ordered"


def check_output(names, rows, expected, *, grain=(), required_values=(), domain=None):
    """The caller decides whether missing business rules can be reviewed or must block."""
    shape = [x.casefold() for x in names]
    required = [x.casefold() for x in expected]
    require(expected and len(required) == len(set(required)), "invalid_column_contract")
    result = {"rows":len(rows), "shape_matches_target":shape == required, "violations":[]}
    violations = result["violations"]
    if shape != required or any(len(row) != len(required) for row in rows):
        violations.append("column_contract")
        return result
    indices = [required.index(x.casefold()) for x in grain]
    if indices:
        keys = [tuple(row[i] for i in indices) for row in rows]
        if any(None in key for key in keys):
            violations.append("null_key")
        if len(set(keys)) != len(keys):
            violations.append("duplicate_key")
        if domain is not None and set(keys) != set(domain):
            violations.append("key_population")
    for name in required_values:
        pos = required.index(name.casefold())
        if any(row[pos] is None for row in rows):
            violations.append("null_value."+name)
    return result


def audit_select(db, sql, columns, plan, *, timeout=5):
    """Aggregate counterexamples. Never put a source cell into the feedback."""
    from threading import Timer
    tests = [f"count({quote(c)})" for c in columns]
    ordered = {c.casefold(): i for i, c in enumerate(columns)}
    expression = sql.strip().rstrip(";")
    query = "SELECT count(*), " + ", ".join(tests) + " FROM (" + expression + ") AS nx_verification"
    statement, = db.extract_statements(query)
    require(str(statement.type).endswith("SELECT"), "expected_select")
    timer = Timer(timeout, db.interrupt)
    timer.daemon = True
    timer.start()
    try:
        row = db.execute(query).fetchone()
    finally:
        timer.cancel()
        timer.join()
    count = row[0]
    violations = []
    concerns = []
    if count == 0:
        concerns.append("empty_output")
    for c, n in zip(columns, row[1:]):
        if count and not n:
            concerns.append("all_null."+c)
    tokens = {x.casefold() for x in re.findall(r"\w+", sql)}
    for item in plan:
        name = item["name"]
        i = ordered[name.casefold()]
        if item.get("no_null") and row[i+1] < count:
            violations.append("required_fallback."+name)
        if "coalesce_in_order" in item:
            if any(c.casefold() not in tokens for c in item["coalesce_in_order"]):
                concerns.append("missing_coalesce_operand."+name)
        if "exact_documentation" in item and item["exact_documentation"].split(".")[-1].casefold() not in tokens:
            concerns.append("identical_description_not_used."+name)
        if "dbt_expression" in item and ("md5" not in tokens or "_dbt_utils_surrogate_key_null_" not in tokens):
            concerns.append("surrogate_convention."+name)
        if item.get("clock") and not ({"timestamptz","utc"} & tokens):
            concerns.append("timezone_missing."+name)
    return {"rows":count, "violations":violations, "review":concerns, "checked":len(columns)}


def verify_contract_candidate(original, revised):
    """Never replace a valid input with a partial, empty or more contradictory edit."""
    if not revised or revised["violations"] or not revised["rows"]:
        return False
    if not original:
        return True
    return set(revised["review"]) <= set(original["review"]) and not (
        original["rows"] > 0 and revised["rows"] == 0)


def measure_strings(db, public, schema="sources", limit=24):
    """Look for numeric text, currency punctuation and percentages, no value samples."""
    variables = []
    for t, meta in public["tables"].items():
        for name, field in meta["columns"].items():
            if (str(field.get("type","")).lower() in ("varchar","text","string") and
                    re.search(r"price|pay|salary|amount|revenue|balance|cost|income|rate|percent|quantity|duration|"
                              r"金额|数量|费用|工资|单价|税率|比例|时长",name,re.I)):
                variables.append((t,name))
    selects, diagnostics = [], []
    for i, (t,c) in enumerate(variables[:limit]):
        q = quote(c)
        col = f"trim(cast({q} as varchar))"
        qualified = (quote(schema)+"." if schema else "") + quote(t)
        selects.append(f"""SELECT {i},count({q}),count(try_cast({col} AS double)),
            count(try_cast(regexp_replace(regexp_replace({col}, '^(?:[A-Za-z]{{3}}|[A-Za-z]{{1,2}}[$])[ ]*', ''), '[,$€¥£% ]', '', 'g') AS double)),
            count(*) FILTER (WHERE ends_with({col},'%')) FROM {qualified}""")
    if selects:
        for i,n,direct,clean,percent in db.execute(" UNION ALL ".join(selects)).fetchall():
            if n:
                item = dict(column=".".join(variables[i]), present=n, numeric=direct,
                            after_removing_currency_grouping_percent=clean, percent_suffix=percent)
                if direct<n and clean==n and not percent:
                    item["numeric_parse"] = ("TRY_CAST(regexp_replace(regexp_replace(trim(" +
                        quote(variables[i][1]) + "), '^(?:[A-Za-z]{3}|[A-Za-z]{1,2}[$])[ ]*', ''), '[,$€¥£ ]', '', 'g') AS DOUBLE)")
                diagnostics.append(item)
    return diagnostics


def declared_rollup(db, public, schema="sources"):
    """Infer the date + dimension projection when stated explicitly in a daily contract.

    The signal is source cardinality before and after grouping, not a required
    answer count. Missing dimension lineage inhibits automatic rewriting.
    """
    model = public["model"]
    text = model.get("description","") or ""
    match = re.search(r"\bdaily\b[^.]{1,240}\bby (.+?)(?:\.|$)", text, re.I)
    if not match:
        return None
    dims = set()
    for item in re.split(r",\s*(?:and\s+)?|\s+and\s+",match[1]):
        tokens = "_".join(words(item))
        if tokens:
            dims.add(tokens)
    fields = [x["name"].strip() for x in model["columns"]]
    candidates=[]
    for t,meta in public["tables"].items():
        available = {c.casefold():c for c in meta["columns"]}
        day = next((n for n in ("date","date_day","day") if n in available),None)
        if not day:
            continue
        projected = {}
        for dimension in sorted(dims):
            col = next((c for c in (dimension+"_id",dimension) if c in available and c in fields),None)
            if col:
                projected[col]=available[col]
        if not projected:
            continue
        terms = set(words(t))
        affinity = (len(projected), len(terms & set(words(model.get("name","")))), -len(terms))
        candidates.append((affinity,t,day,projected,available))
    candidates.sort(reverse=True)
    if not candidates or (len(candidates)>1 and candidates[0][0] == candidates[1][0]):
        return None
    _,table,day,projection,available = candidates[0]
    date_label = next((c for c in fields if c in ("date","day","date_day")),None)
    if date_label is None:
        return None
    projection = {date_label:day,**projection}
    expressions = [quote(available[c]) for c in projection.values()]
    relation = (quote(schema)+"." if schema else "")+quote(table)
    count,n = db.execute(f"SELECT count(*), count(distinct ({','.join(expressions)})) FROM {relation}").fetchone()
    return dict(source=table, rows=count, output_to_source=projection, distinct_groups=n,
                extra_physical_rows=count-n, description_dimensions=sorted(dims))


def check_grain(db, sql, keys):
    """Count groups at the declared output grain independently of the producing plan."""
    keys = list(keys)
    require(keys and len(keys)==len(set(keys)), "invalid_group_identity")
    fields = ",".join(quote(x) for x in keys)
    probe = f"SELECT count(*),count(distinct row({fields})) FROM ({sql.strip().rstrip(';')}) nx_grain"
    row = db.execute(probe).fetchone()
    return {"rows":row[0], "groups":row[1], "repeated":row[0]-row[1]}
