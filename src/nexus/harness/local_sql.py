"""Private analytical projection for ordinary requests.

Only authorized, already-read cells enter DuckDB. No database handles, live
connection strings, raw rows, client-side errors or result cells go to a model.
"""
from contextlib import contextmanager, closing
from datetime import date, time, datetime
from decimal import Decimal
from threading import Timer
import json
import math
import re

from sqlglot import exp, parse_one

from ..algorithms import analyst, contracts_sql, inquiry, probe_feedback, temporal_series
from ..algorithms.query_identity import inspect_counts, verify_revision
from ..algorithms.relation_proof import decimal_scale, missing_identities, probe_join, scope_facts
from ..algorithms.schema_retrieval import compact_schema
from ..algorithms.sql_checks import checked_select, quote, require
from ..store import digest, canonical
from .measure_guard import (calendar_contract, calendar_scope, check_inclusion, inclusion_anchor, join_role, number_quarters,
                            retain_unmatched, scope_guard, scoped_pairs, verify_calendar_scope)

TYPES = {"text":"VARCHAR", "boolean":"BOOLEAN", "integer":"BIGINT", "number":"DOUBLE"}
FUNCTIONS = frozenset("""
abs avg case cast ceil ceiling char_length coalesce concat concat_ws count count_if date date_add
date_diff date_part date_trunc day dense_rank div end_of_month extract first_value floor greatest
if ifnull lag last_day last_value lead least length lower ltrim max median min mod month nullif
pow power quantile_cont quantile_disc rank regexp_extract regexp_like regexp_replace replace round
row_number rtrim sqrt stddev stddev_pop stddev_samp strftime strptime substring sum time_to_str
timestamp timestamp_trunc timestampdiff timestamp_diff trim try_cast try_strptime upper variance
year quarter trunc timestamp_add timestamp_sub date_sub weekday is_null starts_with ends_with time_str_to_time
str_to_time str_to_date ts_or_ds_to_timestamp ts_or_ds_to_date ts_or_ds_add ts_or_ds_diff
to_char md5 monthname week dayofweek dayofmonth dayofyear yearofweek bool_or bool_and
any_value filter and or like between contains split_part arg_max arg_min nx_ema_peak
""".split())
LIMIT = 10000


@contextmanager
def private_session():
    import duckdb
    with closing(duckdb.connect(":memory:", config={
            "memory_limit":"256MB", "threads":"2", "enable_external_access":"false",
            "allow_community_extensions":"false", "allow_unsigned_extensions":"false",
            "python_enable_replacements":"false", "max_temp_directory_size":"0B",
            "autoload_known_extensions":"false", "autoinstall_known_extensions":"false"})) as db:
        db.execute("SET lock_configuration=true")
        require(db.execute("SELECT current_setting('enable_external_access'),"
                           "current_setting('python_enable_replacements'),current_setting('lock_configuration')"
                           ).fetchone() == (False, False, True), "not_isolated")
        yield db


@contextmanager
def bound(db, seconds=6):
    require(type(seconds) is int and 1 <= seconds <= 38, "invalid_read_timeout")
    timer = Timer(seconds, db.interrupt)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


_PHYSICAL_UNITS = frozenset((
    "ms sec second min minute hr hour day week mm cm meter metre km mile ft inch "
    "mg kg gram tonne ml liter litre watt kwh byte kb mb gb"
).split())


def _projection_type(data,field,approved,identity):
    """Honor the measured precision of an approved physical quantity for this snapshot only.

    Canonicalization preserved input scale. A single '42.0', fractional
    reading, currency or unrecognized unit retains exact DECIMAL arithmetic.
    Never infer an integer identifier or reinterpret a leading zero.
    """
    if approved is None:
        return TYPES[data.fields[field].type]
    if (field not in identity and not data.fields[field].namespace and
            approved.get("unit") in _PHYSICAL_UNITS):
        observed=False
        for record in data.records:
            value=record["data"][field]
            if value is None:
                continue
            if not isinstance(value,str) or not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,14})",value):
                break
            observed=True
        else:
            if observed:
                # Even multiplication of two eligible integers keeps headroom.
                return "HUGEINT"
    return "DECIMAL(38,8)"


def materialize(db, tables, applied, workspace, *, document=None):
    from .event_counts import projection
    catalog = {}
    numeric = {(a["source"], a["field"]):a for a in applied if a["kind"] == "decimal"}
    for name, data in tables.items():
        cols = {c:_projection_type(data,c,numeric.get((name,c)),workspace.sources[name].primary)
                for c in data.fields}
        use_flags=document is not None and document.table==name
        if use_flags:
            cols.update({c:"INTEGER" for c in document.flags})
        schema = ", ".join(f"{quote(c)} {t}" for c,t in cols.items())
        db.execute(f"CREATE TEMP TABLE {quote(name)} ({schema})")
        # Bind one homogeneous batch. Scalar bindings can cause the Python driver
        # to probe for optional array packages once for *each* cell. Preserve
        # nulls, text identities and exact decimals as their original JSON type.
        insert = (f"INSERT INTO {quote(name)} SELECT v.* FROM "
                  f"(SELECT unnest(CAST(? AS JSON)::STRUCT({schema})[]) AS v)")
        for start in range(0,len(data.records),200):
            rows = data.records[start:start+200]
            data_batch=[{c:r["data"][c] for c in data.fields} for r in rows]
            if use_flags:
                for values in data_batch:
                    values.update(document.columns(values))
            payload = json.dumps(data_batch,allow_nan=False, ensure_ascii=False, separators=(",", ":"))
            db.execute(insert, [payload])
        if use_flags:
            document.validate(db)
        facts = {"verified_keys":list(workspace.sources[name].primary),
                 **projection(workspace.sources[name]),
                 "declared_namespaces":{c:f.namespace for c,f in data.fields.items() if f.namespace}}
        if getattr(workspace.sources[name],"labels",None):
            facts["business_labels"] = workspace.sources[name].labels
        if getattr(workspace.sources[name],"label",None):
            facts["business_label"] = workspace.sources[name].label
        catalog[name] = {"columns":cols, "description":canonical(facts)}
    return catalog


def display(value):
    if isinstance(value, (date, time, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if type(value) is int and abs(value) >= 2**53:
        return str(value)
    if value is None or type(value) in (str, bool, int) or type(value) is float and math.isfinite(value):
        return value
    raise ValueError("unsupported_result_type")


def guarded(db, statement, catalog, *, aggregate_only=False, documented_lists=False):
    from . import registered_sql
    checked_select(statement, "duckdb", catalog)
    tree = parse_one(statement, read="duckdb")
    require(not any(node.key in {"pivot", "sample", "tablesample", "lateral", "unnest", "into",
                                 "copy", "command", "placeholder", "parameter", "dot", "hint"}
                    for node in tree.walk()), "unsafe_query")
    for fn in tree.find_all(exp.Func):
        name = (fn.name if isinstance(fn, exp.Anonymous) else fn.sql_name()).lower()
        # Trusted documented views can produce a list of languages or tags.
        # No user expressions in the needle, unnesting or dynamic table access.
        membership = (documented_lists and isinstance(fn, exp.ArrayContains)
                      and isinstance(fn.this, exp.Column) and isinstance(fn.expression, exp.Literal)
                      and fn.expression.is_string and any(
                          col.casefold() == fn.this.name.casefold() and str(kind).upper() == "VARCHAR[]"
                          for table in catalog.values() for col, kind in table["columns"].items()))
        require(name in FUNCTIONS or membership or (documented_lists and registered_sql.allowed(fn)),
                "unsupported_function")
    require(all(len(lit.this) <= 512 for lit in tree.find_all(exp.Literal)), "oversized_literal")
    require(all(isinstance(x.parent,exp.Count) or
                (documented_lists and registered_sql.internal_projection(x,catalog))
                for x in tree.find_all(exp.Star)), "explicit_columns_required")
    if aggregate_only:
        # A scalar subquery or a windowed SUM alongside a raw detail row is
        # not a summary. Require a reducing aggregation in the outer SELECT.
        require(isinstance(tree,exp.Select) and any(
            agg.find_ancestor(exp.Query) is tree and not agg.find_ancestor(exp.Window)
            for col in tree.selects for agg in col.find_all(exp.AggFunc)
        ) and not any(win.find_ancestor(exp.Query) is tree for win in tree.find_all(exp.Window)),
            "summary_required")
    # Run only the same dialect's serialized AST, then check the engine parser.
    sql = tree.sql(dialect="duckdb", comments=False)
    sources = checked_select(sql, "duckdb", catalog)
    statements = db.extract_statements(sql)
    require(len(statements) == 1 and str(statements[0].type).endswith("SELECT"), "expected_select")
    return sql, sources


def _run(db, statement, *, seconds=6):
    with bound(db,seconds):
        cursor = db.execute(statement)
        names = [col[0] for col in cursor.description]
        require(0 < len(names) <= 96 and len(set(x.casefold() for x in names)) == len(names),
                "duplicate_output_names")
        require(all(0 < len(n) <= 180 for n in names), "oversized_alias")
        fetched, size = [], 0
        while chunk := cursor.fetchmany(128):
            for row in chunk:
                converted = tuple(display(x) for x in row)
                size += len(canonical(converted).encode())
                require(size <= 4*1024**2 and len(fetched) < LIMIT, "result_limit")
                fetched.append(converted)
        return names, fetched


def unconfirmed_dates(tables, aliases, applied):
    """Find day columns whose text order can silently exclude eligible rows."""
    from .rulebook import _CALENDAR
    certified={(a["source"],a["field"]) for a in applied if a["kind"]=="calendar"}
    suspect=set()
    for source,table in tables.items():
        for name,field in table.fields.items():
            if field.type!="text" or field.namespace or (source,name) in certified:
                continue
            vals={r["data"][name] for r in table.records if isinstance(r["data"][name],str)}
            if not any(_CALENDAR.fullmatch(v.strip()) for v in vals):
                continue
            for value in vals:
                try:
                    if len(value)!=10 or date.fromisoformat(value).isoformat()!=value:
                        raise ValueError
                except ValueError:
                    suspect.add((aliases.get(source,source).casefold(),name.casefold()))
                    break
    return suspect


def check_date_filter(sql, fields, refs):
    """Do not pass a filter over a mixed day field without an approved normalization.

    Restrict to actually referenced columns and calendar use. Alias propagation
    in a CTE still references the input column in the source scope.
    """
    if not fields:
        return
    from sqlglot.optimizer.scope import traverse_scope
    registry={t.casefold():{c for alias,c in fields if alias==t.casefold()} for t in refs}
    if not any(registry.values()):
        return
    projected={}
    for scope in traverse_scope(parse_one(sql,read="duckdb")):
        node=scope.expression
        if isinstance(node,exp.SetOperation):
            inherited=set().union(*(projected.get(id(s),set()) for s in scope.set_operation_scopes))
            projected[id(scope)]=inherited
            continue
        mapping={alias.casefold():(registry.get(t.name.casefold(),set())
                    if isinstance(t,exp.Table) else projected.get(id(t),set()))
                 for alias,(_,t) in scope.selected_sources.items()}
        marked=set()
        for col in scope.columns:
            if not any(col.name.casefold() in cols and (not col.table or col.table.casefold()==t)
                       for t,cols in mapping.items()):
                continue
            parent=col.parent
            while parent is not None and parent is not node:
                temporal=(isinstance(parent,(exp.LT,exp.GT,exp.LTE,exp.GTE,exp.Between,exp.Ordered))
                    or isinstance(parent,exp.Cast) and isinstance(parent.to,exp.DataType)
                       and parent.to.this in exp.DataType.TEMPORAL_TYPES
                    or isinstance(parent,exp.Func) and parent.sql_name().lower() in {
                       "min","max","month","year","day","quarter","extract","strptime","date_trunc",
                       "try_strptime","time_to_str","str_to_time","ts_or_ds_to_date","ts_or_ds_to_timestamp"}
                    or isinstance(parent,(exp.EQ,exp.NEQ,exp.In,exp.Like,exp.ILike)) and any(
                        v.is_string and re.match(r"^(?:[0-9]{4}[-/]|[0-9]{1,2}[-/][0-9]{1,2}[-/])",v.this)
                        for v in parent.find_all(exp.Literal)))
                require(not temporal,"unsafe_calendar")
                if isinstance(parent,exp.Count):
                    break
                parent=parent.parent
            else:
                marked.add(id(col))
        projected[id(scope)]={str(scope.outer_columns[i] if i<len(scope.outer_columns)
                        else term.alias_or_name).casefold() for i,term in enumerate(node.selects)
                        if any(id(c) in marked for c in term.find_all(exp.Column))}


def check_numeric_casts(db, statement, catalog):
    """Do not accept totals or counts silently dropping non-numeric input.

    A failed TRY_CAST becomes NULL and a SUM can look plausible even if
    half its input disappeared. Re-execute a strict shadow in the same
    private snapshot. NULL input and unselected bad rows remain valid.
    """
    if "TRY_CAST" not in statement.upper():
        return
    import duckdb
    tree = parse_one(statement, read="duckdb")
    grouped = tree.find(exp.AggFunc) is not None
    casts = [node for node in tree.find_all(exp.TryCast)
             if isinstance(node.to, exp.DataType) and
             (node.to.this in exp.DataType.TEMPORAL_TYPES or grouped and node.to.this in exp.DataType.NUMERIC_TYPES)]
    if not casts:
        return
    # Check the two families separately so that a malformed number in a
    # date-filtered query will still be reported as a number problem.
    for types,issue in [(exp.DataType.TEMPORAL_TYPES,"unsafe_calendar"),
                        (exp.DataType.NUMERIC_TYPES,"unsafe_numeric_cast")]:
        if not any(node.to.this in types for node in casts):
            continue
        shadow=tree.copy()
        for node in reversed(list(shadow.find_all(exp.TryCast))):
            if isinstance(node.to,exp.DataType) and node.to.this in types:
                node.replace(exp.Cast(this=node.this.copy(),to=node.to.copy()))
        strict, _ = guarded(db,shadow.sql(dialect="duckdb",comments=False),catalog)
        try:
            _run(db, strict)
        except (duckdb.ConversionException, duckdb.OutOfRangeException) as exc:
            raise ValueError(issue) from exc


def _scoped_exists(scope, contracts):
    """Accept a direct membership test of an explicitly declared compound key.

    The outer and inner sources must both be physical, scoped relations.
    Every external reference must be one of the required equalities. Refuse
    hidden projections, missing keys, alternate paths and aggregate subqueries.
    """
    node = scope.expression
    if (not contracts or not isinstance(node, exp.Select) or not isinstance(node.parent, exp.Exists)
            or scope.parent is None or len(scope.selected_sources) != 1
            or len(node.selects) != 1 or node.selects[0] != exp.Literal.number(1)
            or not node.args.get("where") or node.find(exp.Or, exp.Subquery, exp.Exists, exp.AggFunc)
            or any(v for k,v in node.args.items() if k not in ("expressions","from_","where"))):
        return False
    predicate = node.parent
    while isinstance(predicate.parent, (exp.Not, exp.Paren, exp.And)):
        predicate = predicate.parent
    if not isinstance(predicate.parent, exp.Where):
        return False
    inner, (_, detail) = next(iter(scope.selected_sources.items()))
    if not isinstance(detail, exp.Table) or detail.alias_column_names:
        return False
    inner = inner.casefold()
    if any(not col.table for col in scope.columns):
        return False
    outside = {col.table.casefold() for col in scope.external_columns}
    if len(outside) != 1 or inner in outside:
        return False
    owner = next(iter(outside))
    physical = [table for key, (_,table) in scope.parent.selected_sources.items()
                if key.casefold() == owner and isinstance(table,exp.Table) and not table.alias_column_names]
    if len(physical) != 1:
        return False
    parent, child = physical[0].name.casefold(), detail.name.casefold()
    choices = [{k.casefold(): cols for k,cols in rel.items()} for rel in contracts
               if {k.casefold() for k in rel} == {parent, child}]
    if len(choices) != 1:
        return False
    pair = choices[0]
    required = {(p.casefold(), d.casefold()) for p,d in zip(pair[parent], pair[child])}
    if len(required) < 2:
        return False
    condition = node.args["where"].this.unnest()
    found = set()
    for part in condition.flatten() if isinstance(condition, exp.And) else [condition]:
        test = part.unnest()
        if all(c.table.casefold() == inner for c in test.find_all(exp.Column)):
            continue
        if not isinstance(test, exp.EQ):
            return False
        left, right = test.this, test.expression
        if not all(isinstance(c, exp.Column) and not (c.db or c.catalog) for c in (left, right)):
            return False
        if left.table.casefold() == inner:
            left, right = right, left
        if (left.table.casefold(), right.table.casefold()) != (owner,inner):
            return False
        found.add((left.name.casefold(), right.name.casefold()))
    return found == required


def validate_join_scope(sql, metadata, observer=None, *, failures=None, membership=()):
    """Test positive equalities, never a predicate hidden on the other side of an OR.

    Propagate identity through unmodified CTE projections. Only a conjunction
    of all shared namespace parts proves a scoped lookup. Avoid guessing
    identity from a shared display name, an arbitrary cast or a lossy suffix.
    """
    from sqlglot.optimizer.scope import traverse_scope
    registry = {t.casefold(): {c.casefold(): v for c,v in fields.items() if v}
                for t,fields in metadata.items()}
    projected = {}
    def explain(reason, missing=()):
        if failures is not None:
            # Only replay allowed column references from the host. Never echo
            # generated aliases, literals, caught driver errors or result cells.
            hints = [[t,c] for t, cols in registry.items() for c,role in cols.items()
                     if role in missing]
            failures.append({"reason":reason,"required_input_columns":hints[:24]})
        raise ValueError("identity_scope")
    for scope in traverse_scope(parse_one(sql,read="duckdb")):
        node = scope.expression
        aliases = {name.casefold(): (registry.get(ref.name.casefold(),{})
                                   if isinstance(ref,exp.Table) else projected.get(id(ref),{}))
                   for name,(_,ref) in scope.selected_sources.items()}
        def resolve(col, names):
            if not isinstance(col,exp.Column):
                return None
            key = col.name.casefold()
            owner = [a for a in names if key in aliases[a] and
                     (not col.table or col.table.casefold()==a)]
            if len(owner)==1:
                return (owner[0],aliases[owner[0]][key])
            return None
        # A correlated subquery or set operation could otherwise bypass
        # validation by hiding a missing namespace in an implicit join.
        if scope.is_correlated_subquery and any(aliases.values()) and not _scoped_exists(scope, membership):
            explain("correlated_subquery")
        if isinstance(node,exp.SetOperation):
            left, right = (projected.get(id(part), {}) for part in scope.set_operation_scopes)
            if left != right:
                explain("different_set_roles")
            projected[id(scope)] = left
            continue
        seen = set(aliases)
        for join in node.args.get("joins", []):
            seen.discard(join.this.alias_or_name.casefold())
        for index,join in enumerate(node.args.get("joins", [])):
            target = join.this.alias_or_name.casefold()
            if not (target in aliases and seen):
                explain("unknown_input")
            common = {a:set(aliases[a].values()) & set(aliases[target].values()) for a in seen}
            common = {a:v for a,v in common.items() if v}
            on = join.args.get("on")
            using = join.args.get("using") or []
            if not (on or using):
                explain("missing_predicate")
            matched = {a:set() for a in common}
            for column in using:
                k = column.name.casefold()
                for a in common:
                    if k in aliases[a] and aliases[a][k]==aliases[target].get(k):
                        matched[a].add(aliases[a][k])
            for item in ([on] if on is not None and not isinstance(on,exp.And) else
                         list(on.flatten()) if on is not None else []):
                pred = item.unnest()
                if not isinstance(pred,exp.EQ):
                    continue
                left, right = resolve(pred.this,seen|{target}),resolve(pred.expression,seen|{target})
                if common and isinstance(pred.this,exp.Column) and isinstance(pred.expression,exp.Column):
                    # A new identity matched to an unrelated detail sequence
                    # must not silently turn every optional match into NULL.
                    require(bool(left)==bool(right),"extraneous_identity")
                if not (left and right):
                    continue
                if left[1]!=right[1]:
                    explain("different_identities",{left[1],right[1]})
                if left[0]==target:
                    left,right=right,left
                if right[0]==target and left[0] in matched:
                    matched[left[0]].add(left[1])
            if common:
                # A third table can share just the site component. Its presence
                # cannot discharge a missing receipt ID from the originating
                # table. Collect the required dimensions for this entire join
                # and accept only positive, projected equalities for each one.
                shared = set().union(*common.values())
                missing=shared-set().union(*matched.values())
                if missing:
                    explain("missing_key_components",missing)
                if observer:
                    key = next(k for k,n in aliases[target].items() if n in shared and not k.startswith("\x00"))
                    observer(node,index,seen,target,key,shared)
            seen.add(target)
        mapping = {}
        for e in node.selects:
            binding = resolve(e.unalias(), set(aliases))
            if binding:
                mapping[e.alias_or_name.casefold()] = binding[1]
        for fields in aliases.values():
            for namespace in fields.values():
                if namespace not in mapping.values():
                    # A CTE that discarded the scope key must not turn a
                    # composite identity into an apparent single-column key.
                    mapping["\x00"+namespace] = namespace
        projected[id(scope)] = mapping


def _feedback(item):
    return {k:item[k] for k in ("shape", "finish", "request_id", "selected", "measure_warnings",
                               "metric_scope","applied_repairs","prior_check","rank_probe","projection",
                               "answer_grain","repeated_filter") if k in item}


def _schema(observed, primary, request):
    meta = {"tables":{t:{"cols":[(c,field, (t.casefold(),c.casefold()) in primary)
                                    for c,field in item["columns"].items()], "fk":[]}
                       for t,item in observed.items()}}
    return compact_schema(meta,request,limit=16000)


def _table_needs(workspace, request, task):
    """Distinguish the binding shortlist from an explicit requirement to join.

    Keep the original multi-source guard on investigations. For a materialized
    answer starting from a named table an extra inferred candidate need not be
    joined just to satisfy the planner. Users can demand strict single-source use.
    """
    tables=set(task.sources)
    if len(tables)<2 or task.action!="build":
        return tables,False
    anchors=set()
    exclusive=False
    for t in tables:
        for name in (t,getattr(workspace.sources[t],"label",None)):
            if not name:
                continue
            token=r"(?<![A-Za-z0-9_])"+re.escape(name)+r"(?![A-Za-z0-9_])"
            if re.search(token,request,re.I):
                anchors.add(t)
                if re.search(r"(?:仅使用|只用|只使用|仅从|只从|限用|only (?:use|from))\s*[\x60'\"“]?"
                             +token,request,re.I):
                    exclusive=True
    if not anchors or re.search(
            r"跨[库表源]|多[库表源]|联[查结接]|关联|另一张表|合并|对应的|匹配|查找|所在区域|分别来自|"
            r"\b(?:join|merge|link|match|across|enrich|combine|lookup)\b",request,re.I):
        return tables,False
    return anchors,exclusive and len(anchors)==1


def execute(workspace, tables, applied, request, task, ask, *, attempts, aggregate_only=False,
            date_choice=None, contract_for_rollup=False, category_choice=None,event_measures=None,population=None):
    from .clock_roles import binding,window_probe,typed_window
    from .role_evidence import code_locations
    from .scoped_groups import local_numbers,inspect_groups,detail_paths,projected_numbers
    from . import asof,business_filters,cohort,measure_claims,path_evidence,category_roles,nested_counts
    from . import distinct_rollups,member_counts,population_filter,document_membership,paired_events
    from . import output_grain,repair_context,validity_window
    from ..algorithms import coded_categories
    require(workspace.allow_row_tables, "row_table_denied")
    is_build = task.action == "build" or contract_for_rollup
    singleton = nested_counts.single_total(request)
    if is_build:
        require(task.columns and (task.grain or singleton) and set(task.grain) <= set(task.columns)
                and set(task.required) <= set(task.columns)
                and len(set(task.columns)) == len(task.columns), "target_contract_required")
    with private_session() as db:
        document=None
        if (not applied and not is_build and not population and not date_choice and not category_choice
                and not event_measures and getattr(ask,"local_compiler",False) is not True):
            document=document_membership.bind(workspace,tables,request)
        catalog = materialize(db,tables,applied,workspace,document=document)
        measure_storage=[dict(source=a["source"],field=a["field"],unit=a.get("unit"),
                              sql_type=catalog[a["source"]]["columns"][a["field"]])
                         for a in applied if a["kind"]=="decimal" and a["source"] in catalog]
        observed, evidence_log = inquiry.prepare_catalog(db, catalog, request)
        require(len(canonical(observed).encode()) <= 24000, "schema_budget")
        def actual(t):
            return evidence_log["views"].get(t, {}).get("table", t)
        primary = {(t.casefold(), c.casefold()) for t in observed
                   for c in workspace.sources[actual(t)].primary
                   if len(workspace.sources[actual(t)].primary) == 1}
        evidence_text = _schema(observed, primary, request)
        needed,exclusive = _table_needs(workspace,request,task)
        optional=measure_claims.supporting_lookups(workspace,tables,task,request,applied)
        if not exclusive and len(needed)==len(task.sources):
            needed=needed-optional.keys()
        else:
            optional={}
        claims=measure_claims.requested_measures(request)
        measure_issues=[]
        source_issues=[]
        facts = scope_facts(tables)
        scoped = scoped_pairs(workspace,tables)
        aliases = {actual(t):t for t in observed}
        conditions=[]
        for qualifier in population_filter.conditions(population):
            owner=qualifier["source"]
            require(owner in aliases and qualifier["field"] in observed[aliases[owner]]["columns"]
                    and not any(a["source"]==owner and a["field"]==qualifier["field"] for a in applied),
                    "population_filter_unverified")
            conditions.append(dict(qualifier,source=aliases[owner]))
            needed.add(owner)
        dimensions = nested_counts.group_evidence(tables,aliases,request)
        subject = None if applied else member_counts.claim(request,workspace,tables)
        absence = None if applied else nested_counts.whole_absence(workspace,tables,request)
        window=asof.find(request,tables,workspace,aliases,observed)
        validity=None if applied else validity_window.locate(request,tables,workspace,aliases,observed)
        from . import validity_absence
        gap=validity_absence.prepare(request,validity,conditions,workspace,tables,aliases)
        same_cohort=not applied and len(tables)>1 and cohort.requested(request)
        identities=local_numbers(workspace,tables,aliases,request)
        carries=projected_numbers(workspace,tables,aliases,identities)
        scoped = [dict(x,parent=aliases[x["parent"]],detail=aliases[x["detail"]]) for x in scoped]
        additional=detail_paths(workspace,tables,aliases,identities,scoped)
        vetoes=[scope_guard({t:{} for t in observed},[p]) for p in additional]
        metadata = scope_guard({t:{c:f.namespace for c,f in tables[actual(t)].fields.items()}
                                for t in observed},scoped)
        dates=unconfirmed_dates(tables,aliases,applied)
        preserve=retain_unmatched(request)
        from . import negative_membership
        # A grouped investigation may carry the model's two-column build
        # contract. Still prove every excluded key and the complete grouped sum;
        # the output, grain and nullability checks below remain mandatory.
        anti_rollup = (is_build and len(task.columns)==2
                       and tuple(task.grain)==tuple(task.columns[:1]))
        denied_set=(negative_membership.bind(request,workspace,tables,aliases)
                    if preserve and not applied and (not is_build or anti_rollup) else None)
        chain=None
        if (preserve and not applied and not exclusive and not optional and not scoped and not facts
                and len(tables)==3 and needed==set(tables)):
            chain=path_evidence.retained_chain(workspace,tables,aliases,request)
        quarter_keys = number_quarters(request,task.columns) if is_build else []
        documentation = "PK marks a measured unique identifier. Preserve explicit identifiers. " + evidence_text
        if document:
            documentation+="\n"+document.guide()
        if dimensions:
            documentation+="\n"+nested_counts.GUIDE+" Measured on this snapshot: "+canonical(dimensions)
        if absence:
            documentation+="\n"+nested_counts.ABSENCE
        if singleton:
            documentation+="\nOne overall row. Use an outer reducing aggregate for every total. No final grouping or LIMIT."
        category_checks=[]
        heading_pair=category_roles.requested_headings(category_choice,request)
        if category_choice:
            if any(r["source"]==category_choice["source"] and r["field"] in category_choice["row_key"]
                   for r in applied):
                category_choice=dict(category_choice,row_key=[])
            documentation+="\n"+category_roles.instructions(category_choice,aliases)
            if heading_pair:
                documentation+="\nUse these exact output aliases in this order: "+canonical(heading_pair)
        if identities:
            documentation+=("\nLocally repeated identifiers in declared compound row keys: "+
                canonical(identities+carries)+". For a count of occurrences keep the scope together with its number "
                "through intermediate projections. If joined input is one row per occurrence use COUNT(*), "
                "otherwise count distinct complete keys. Separate counts of projects, people or other "
                "business entities must instead use their requested identifiers.")
        for claim in claims:
            documentation+="\n"+measure_claims.ADVICE[claim]
        if window:
            documentation+="\nMovement cutoff from requested balance and authorized labels: "+canonical(window)+". "+asof.ADVICE
        if validity:
            documentation+="\n"+validity_window.ADVICE+" "+canonical(validity)
        if denied_set:
            documentation+="\n"+negative_membership.ADVICE
        if isinstance(gap,validity_absence.Reconciled):
            documentation+="\n"+gap.guidance()+canonical(gap.roles)
        elif gap:
            documentation+=("\nThis is a count of events with no applicable interval. Use the event table "
                            "as the preserved side. COUNT(*) after checking a non-nullable right key IS NULL.")
        if same_cohort:
            documentation+="\n"+cohort.ADVICE
        if additional:
            documentation+=("\nPossible document references, independently checked for each detail: "+
                canonical(additional)+". Keep BOTH parts in each detail GROUP BY, projection and join. "
                "For separate sets of items aggregate each set per complete document BEFORE joining "
                "totals to documents. Never infer that the two item tables identify one another.")
        if optional:
            documentation+=("\nFully covered single-attribute lookup tables in the initial shortlist: "+
                           canonical([aliases[t] for t in optional])+
                           ". Use only if their attributes supply a required filter, output or grouping. "
                           "Do not include an unrelated lookup for the sake of table coverage.")
        if applied:
            roles={actual(t):t for t in observed}
            documentation+="\nApproved transformations already applied in the data you see: "+canonical(
                [[roles.get(a["source"],a["source"]),a["field"],a["kind"]] for a in applied])
            documentation+=(". A lookup column contains the standard meaning, not the original code. "
                            "Use it directly. Do not look up the converted value again. "
                            "A calendar column is ISO YYYY-MM-DD. Decimals are in their original units.")
        labels={t:{"table":getattr(workspace.sources[actual(t)],"label",None),
                   "columns":getattr(workspace.sources[actual(t)],"labels",{})} for t in observed}
        if any(v["columns"] or v["table"] for v in labels.values()):
            documentation+="\nUser-authorized descriptive labels only, use aliases in SQL: "+canonical(labels)
        from . import month_encoding
        month=None if applied else month_encoding.profile(request,workspace,tables,aliases,observed)
        if month:
            documentation+=("\nStandalone month encoding verified on this source: "+canonical(month)+
                            ". M uses unpadded digits, MM uses two digits. Include a suffix only if present in "
                            "the format. Filter before summarizing. List every projected field in each CTE.")
        from . import group_membership
        counted=None if applied or is_build else group_membership.verify(request,workspace,tables,aliases)
        if counted:
            if counted.verified_lookup and not exclusive and not conditions:
                needed=set(tables)-{counted.verified_lookup}
            documentation+=("\nIndependent grouping check. Each event identity is [scope,local number]. "
                            "Use both in identity joins. For distinct_number count only different local numbers "
                            "within the final group. For distinct_scoped_document deduplicate complete pairs. "
                            "Project the requested group then its count, one row per group. "+canonical(counted.roles))
        if conditions:
            document_scope=conditions[0] if len(conditions)==1 else dict(require_all=conditions)
            documentation+="\n"+population_filter.INSTRUCTION+" "+canonical(document_scope)
        documentation, names_in_request, tested = inquiry.ground(db, observed, request, documentation)
        codes=code_locations(request,tables,workspace,aliases,observed)
        categories=business_filters.category_terms(request,tables,workspace,aliases,observed)
        paired=None
        if (not applied and not is_build and task.action=="investigate" and not document
                and not event_measures and not population and not date_choice and not category_choice):
            paired=paired_events.bind(request,workspace,tables,aliases,observed)
            if paired:
                documentation+=("\nTwo event conditions from the request, registered labels and exact "
                    "user-supplied terms present on the authorized sources: "+canonical(paired.binding)+
                    ". "+paired_events.ADVICE)
        signs=[] if applied else business_filters.signed_terms(request,tables,workspace,aliases,observed)
        if signs:
            documentation+=("\nThe user's explicit positive and negative terms both occur verbatim "
                "on this authorized field. Preserve them exactly when summing that flow: "+
                canonical(business_filters.sign_evidence(request,signs[0])))
        if categories:
            documentation+=("\nFilter evidence for text from the request. The full phrase has no exact "
                "match on that column. The listed part does. Recheck the role before filtering. "
                "No equivalence has been certified: "+canonical(business_filters.metadata(request,categories)))
        if codes:
            found=[[request[a:b],item["source"],item["field"]] for item in codes for a,b in [item["request_range"]]]
            documentation+=("\nCategory codes already present in the request and locally found in authorized "
                            "fields (user phrase, table, column), case and spaces ignored. "
                            "Check the right business role before filtering. Do not assume a unique meaning. "
                            "These are evidence, not further requirements. "+canonical(found))
        clock=binding(date_choice,aliases,observed,calendar_scope(request,labels,observed))
        anchor=inclusion_anchor(scoped,clock,preserve)
        clock_issues=[]
        clock_rule=""
        if clock:
            documentation+="\nRequested calendar filter: "+canonical(clock["requested"])+(
                ". Apply the requested period to that clock only. Do not also limit the detail-side clock.")
            if clock.get("order_only"):
                documentation+=" Use "+canonical(clock["order_only"])+" to rank events, not to filter by that period."
            if date_choice:
                lo,hi=clock["window"]
                clock_rule=(f" In the source SELECT, add a separate WHERE conjunct on the qualified "
                            f"column {clock['requested'][1]} of {clock['requested'][0]}, cast the ISO text as DATE "
                            f"with dates >= DATE '{lo}' AND < DATE '{hi}'. "
                            "Filter this source once before joining or aggregating. Do not drop other user filters.")
                documentation+=clock_rule
        if facts:
            for item in facts:
                for side in ("left","right"):
                    item[side] = aliases.get(item[side],item[side])
            documentation += ("\nDeclared shared identity, exact component pairs and measured multiplicities: "
                      + canonical(facts) + ". Use the listed pairs together. Do not append unrelated row IDs. "
                      "Pre-aggregate the repeating side by the shared keys before summing parent amounts.")
        if scoped:
            documentation += ("\nScoped candidate relationships, based on approved labels, repeated local "
                "IDs and child key containment: "+canonical(scoped)+". Reconcile eligible parent records "
                "and details at the whole composite key BEFORE rolling up. Filtering the parent and "
                "independently totaling all children can include unrelated details. These are structural "
                "checks only. Abstain if business semantics are not supported.")
        optional_grain=None
        if (scoped and preserve and len(observed)==2 and not is_build and not applied and
                not (clock or exclusive or optional or additional or window or same_cohort) and
                set(tables)==set(needed)):
            from .optional_facts import measure_optional
            sizes={t:len(tables[actual(t)].records) for t in observed}
            optional_grain=measure_optional(db,observed,scoped,metadata,sizes,
                                            validate=validate_join_scope,guard=guarded,run=_run)
            if optional_grain:
                documentation+=optional_grain.description()
        if chain:
            documentation+=("\nMeasured candidate chain over the authorized unfiltered tables: "+canonical(chain)+
                ". For each step, fields are [source column, target column] of a complete key. No other "
                "complete composite path was observed. Check these roles against the user and source "
                "descriptions. If justified, start with eligible records of the middle table and join its "
                "directory on the second pair of fields. Aggregate qualifying detail rows by the first "
                "full key and LEFT JOIN those amounts to retained records; keep distinct transactions "
                "even when amounts are equal. No direct detail to directory match has been established. "
                "Filtering may change all counts. A structural possibility never certifies meaning.")
        membership=None
        if (singleton and not (applied or clock or category_choice or window or categories)
                and len(tables)==1 and set(observed)==set(tables)):
            with bound(db):
                membership=nested_counts.prepare_memberships(db,workspace,tables,request)
        if membership:
            view=nested_counts.MEMBERSHIPS
            description=(f"Optional independently verified view. One row per global identifier "
                         f"{membership['group_by']} in {membership['table']}. Its only field, dimension_count, "
                         f"counts distinct {membership['distinct']} for that identifier across the full snapshot. "
                         "If this matches the request, use only this view in one aggregate SELECT. Apply "
                         "the requested threshold to dimension_count. No joins or subqueries. Use the original "
                         "source if any other filter or grouping is needed.")
            observed[view]={"columns":{"dimension_count":"BIGINT"},"description":description}
            require(len(canonical(observed).encode())<=24000,"schema_budget")
            evidence_log["views"][view]=membership
            metadata[view]={}
            documentation+="\n"+view+": "+description
            evidence_text=_schema(observed,primary,request)
        contract = []
        if is_build:
            public = {"tables":{t:{"columns":{k:{"type":v} for k,v in meta["columns"].items()}}
                                for t,meta in observed.items()},
                      "model":{"columns":[{"name":c, "description":request if len(task.columns)==1 else c}
                                           for c in task.columns]}}
            contract = contracts_sql.semantic_plan(public)
            documentation += "\nOutput contract: " + canonical(dict(columns=task.columns,
                        unique_non_null_key=task.grain, not_null=task.required, signals=contract))
        best = {}
        failures = []
        lost_parents=[]
        group_checks=[]
        def read_collision_count(stmt):
            probe,_=guarded(db,stmt,observed,aggregate_only=True)
            return _run(db,probe)[1][0][0]
        def implicit(sql):
            statement, _ = guarded(db, sql, observed)
            return set(_run(db,statement)[1])
        def reader(sql):
            stmt, refs = guarded(db,sql,observed,aggregate_only=aggregate_only)
            month_proof=None
            if month:
                aligned,edits=month_encoding.align(stmt,month)
                if edits:
                    month_proof=dict(**month,before=digest(stmt),normalized_literals=edits)
                    stmt,physical=guarded(db,aligned,observed,aggregate_only=aggregate_only)
                    require(set(physical)==set(refs),"source_coverage")
            clock_before=None
            if date_choice:
                aligned=typed_window(stmt,clock,observed)
                if aligned!=stmt:
                    clock_before=digest(stmt)
                    stmt,physical=guarded(db,aligned,observed,aggregate_only=aggregate_only)
                    require(set(physical)==set(refs),"source_coverage")
            via_membership=bool(membership and nested_counts.membership_read(stmt,refs))
            if membership and not via_membership:
                used={c.name.casefold() for c in parse_one(stmt,read="duckdb").find_all(exp.Column)}
                if not {membership[k].casefold() for k in ("group_by","distinct")}<=used:
                    return None,dict(shape={"status":"source_coverage"})
            check_date_filter(stmt,dates,refs)
            if document and not document.covers(stmt,aliases[document.table]):
                problem=dict(check="document_membership",**document.describe())
                measure_issues.append(problem)
                return None,dict(shape={"status":"measurement_conflict"},checks=problem)
            equivalent_join=None
            for condition in conditions:
                if population_filter.covers(stmt,condition):
                    continue
                retry_join=population_filter.optional_rollup(stmt,condition,read_collision_count,
                                                              negative=denied_set)
                if retry_join and retry_join[0]:
                    replacement,unmatched=retry_join
                    equivalent_join=dict(before=digest(stmt),unmatched=unmatched,method="filtered_groups_cover_left")
                    stmt,physical=guarded(db,replacement,observed,aggregate_only=aggregate_only)
                    require(set(physical)==set(refs) and population_filter.covers(stmt,condition),
                            "population_filter_unverified")
                else:
                    problem=dict(check="population_scope",**condition)
                    if retry_join:
                        problem["optional_groups_outside_scope"]=True
                    measure_issues.append(problem)
                    return None,dict(shape={"status":"measurement_conflict"},checks=problem)
            if validity and not validity_window.covers(stmt,validity):
                problem=dict(check="validity_bounds",**validity)
                measure_issues.append(problem)
                return None,dict(shape={"status":"measurement_conflict"},checks=problem)
            conflict=business_filters.contradiction(stmt,request,categories,observed,signed=signs,
                required=paired.binding["events"] if paired else ())
            if conflict:
                measure_issues.append(conflict)
                return None,dict(shape={"status":"measurement_conflict"},checks=conflict)
            try:
                verify_calendar_scope(stmt,clock)
            except ValueError as exc:
                if date_choice and str(exc)=="additional_calendar_window":
                    clock_issues.append("unrequested_calendar")
                raise
            if date_choice:
                probe=window_probe(stmt,clock)
                if not probe:
                    clock_issues.append("no_independent_source_filter")
                    raise ValueError("invalid_plan")
                verified,_=guarded(db,probe,observed,aggregate_only=True)
                if _run(db,verified)[1][0][0]:
                    clock_issues.append("calendar_membership_mismatch")
                    raise ValueError("invalid_plan")
            stmt, scales = decimal_scale(stmt)
            if scales:
                stmt,refs = guarded(db,stmt,observed,aggregate_only=aggregate_only)
            measured = []
            def observe(node,index,left,right,key,shared):
                probe_join(db,node,index,left,right,key,shared,measured)
                role=join_role(node,index,anchor)
                if role:
                    measured[-1]["cohort_role"]=role
                if role=="detail_prefilter":
                    # Final LEFT JOIN back to the very same parent CTE is
                    # verified independently when traversal reaches the root.
                    return
                try:
                    require(role!="reversed_anchor","unmatched_parent_loss")
                    if preserve:
                        missing=missing_identities(db,node,index,left,right)
                        if missing is not None:
                            measured[-1]["omitted_keys"]=missing
                            if missing and denied_set and denied_set.verified(db,node,index,right,missing):
                                measured[-1]["filter_proof"]="exact_negative_membership"
                            else:
                                require(not missing,"unmatched_parent_loss")
                    check_inclusion(node,index,right,measured[-1],required=preserve)
                except ValueError as exc:
                    if str(exc)=="unmatched_parent_loss":
                        lost_parents.append(dict(right=right,join=node.args["joins"][index].side or "INNER",
                            unmatched_before_filters=measured[-1]["unmatched_rows"],
                            omitted_keys=measured[-1].get("omitted_keys")))
                    raise
            with bound(db):
                # A veto can only reject. It never supplies identity to a different join
                # or discharges an existing namespace or multiplicity requirement.
                for veto in vetoes:
                    validate_join_scope(stmt,veto,failures=failures)
                validate_join_scope(stmt,metadata,observe,failures=failures)
            if any(s.get("cohort_role")=="detail_prefilter" for s in measured):
                require(len(measured)==2 and measured[-1].get("omitted_keys")==0,
                        "unmatched_parent_loss")
            groups=inspect_groups(stmt,identities,read_collision_count,request=request,references=carries)
            if groups:
                group_checks.extend(groups)
                if groups[-1]["conflicts"]!=0:
                    kind={"parent_count":"repeated_parent_count","outside_count":"inconsistent_total"}.get(
                        groups[-1]["operation"],"local_number_aggregation")
                    failures.append(dict(groups[-1],check=kind))
                    raise ValueError("identity_scope")
            origins = sorted({actual(t) for t in observed
                              if t.casefold() in {r.casefold() for r in refs}})
            minimum=2 if task.action=="investigate" and len(task.sources)>1 else 1
            if (len(origins)<minimum or not needed <= set(origins) <= set(task.sources)
                    or (exclusive and set(origins)!=needed)):
                source_issues.append(repair_context.coverage(aliases,origins,needed,
                                                             exclusive=exclusive,minimum=minimum))
                raise ValueError("source_coverage")
            issue=measure_claims.contradicts(claims,stmt,read_collision_count)
            if issue is None and same_cohort:
                issue=cohort.inspect(stmt,tables,workspace,aliases,read_collision_count)
            if issue is None and preserve and not applied:
                # Disjointness is measured over untransformed authorized
                # columns. Never compare raw codes as if they were normalized.
                issue=path_evidence.disconnected(stmt,workspace,tables,aliases,request)
            if issue is None and len(tables)>1 and not applied:
                issue=path_evidence.interval_leak(stmt,tables,aliases,request,read_collision_count)
            if issue:
                measure_issues.append(issue)
                return None,dict(shape={"status":"measurement_conflict"},checks=issue)
            check_numeric_casts(db,stmt,observed)
            names, rows = _run(db,stmt)
            checks = {}
            if month_proof:
                checks["month_encoding"]=month_proof
            if gap:
                if not gap.matches(rows):
                    issue=dict(check="validity_absence",problem="interval_coverage_disagreement")
                    measure_issues.append(issue)
                    return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                checks["validity_absence"]=gap.proof()
            if paired:
                if not paired.matches(rows):
                    issue=dict(check="paired_events",problem="independent_group_count_disagreement")
                    measure_issues.append(issue)
                    return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                checks["paired_events"]=paired.proof()
            if document:
                checks["document_membership"]=dict(**document.describe(),method="parent_sets_and_window",
                    whole_document=document.whole,verified_connective=document.expected)
            if clock_before:
                checks["typed_date_filter"]={"before":clock_before,"field":clock["requested"]}
            if via_membership:
                checks["membership_projection"]=membership
            if singleton:
                if len(rows)!=1:
                    return None,dict(shape={"status":"grain_contract"})
                if not nested_counts.reducing_total(stmt):
                    if (not event_measures or aggregate_only
                            or not event_measures.projected_total(stmt,workspace)):
                        return None,dict(shape={"status":"grain_contract"})
                    checks["projected_event_total"]={"basis":"direct_columns_of_single_aggregate"}
            if absence:
                if not nested_counts.absence_matches(absence,names,rows):
                    issue=dict(check="whole_group_absence",mixed_membership=absence["mixed"])
                    measure_issues.append(issue)
                    return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                checks["whole_group_absence"]={"mixed_membership":absence["mixed"],
                                               "verified":list(absence["expected"])}
            if category_choice and rows:
                def group_counts(probe):
                    checked,inputs=guarded(db,probe,observed,aggregate_only=True)
                    require(set(inputs)<=set(refs),"source_coverage")
                    _,counts=_run(db,checked)
                    require(len(counts)==1,"category_unverified")
                    return counts[0]
                pair=category_roles.pair(category_choice,aliases)
                check=coded_categories.inspect(stmt,observed,pair,group_counts)
                problem=(coded_categories.decide(check,category_choice["requested"])
                         if check else "category_unverified")
                if problem=="category_choice_needed" and check["relation"] in {"incomplete","mixed_namespaces"}:
                    problem="category_code_incomplete"
                if check and category_choice["requested"]=="display" and check["missing_displays"]:
                    problem="category_code_incomplete"
                if check and pair.scope:
                    from .scoped_codes import silently_restricted,validate
                    if silently_restricted(request,stmt,observed,pair):
                        problem="category_unverified"
                    elif category_choice.get("by_scope"):
                        problem=validate(stmt,observed,pair,check,rows)
                category_checks.append(dict(measurement=check,problem=problem))
                if problem:
                    return None,dict(shape={"status":problem})
                checks["category"]=check
                if heading_pair and names!=heading_pair:
                    revised=category_roles.align_headings(stmt,category_choice,check,heading_pair)
                    if not revised:
                        return None,dict(shape={"status":"column_contract"})
                    corrected,physical=guarded(db,revised,observed,aggregate_only=aggregate_only)
                    require(set(physical)==set(refs),"source_coverage")
                    updated,again=_run(db,corrected)
                    require(updated==heading_pair and rows==again,"column_contract")
                    checks["requested_headings"]={"before":digest(stmt),"original":names}
                    stmt,names=corrected,updated
            if optional_grain:
                from .optional_facts import counted_detail, verify_delta
                child=optional_grain.local["detail"]
                original=actual(child)
                pk=workspace.sources[original].primary
                revision=counted_detail(stmt,child,pk)
                if revision and all(r["data"][c] is not None for r in tables[original].records for c in pk):
                    index,revised=revision
                    final,after_refs=guarded(db,revised,observed,aggregate_only=aggregate_only)
                    require(set(after_refs)==set(refs),"source_coverage")
                    validate_join_scope(final,metadata)
                    new_names,new_rows=_run(db,final)
                    require(new_names==names,"column_contract")
                    changed=verify_delta(rows,new_rows,index)
                    checks["optional_identity"]=dict(column=names[index],changed_groups=changed,
                        detail=child,key=list(pk),prior_sql_sha256=digest(stmt))
                    stmt,rows=final,new_rows
            if window:
                def shadow_read(probe):
                    query,physical=guarded(db,probe,observed,aggregate_only=aggregate_only)
                    require(set(physical)==set(refs),"source_coverage")
                    return _run(db,query)
                stable=asof.compare(stmt,window,observed,shadow_read,(names,rows))
                if not stable:
                    issue=dict(check="as_of_detail",later_movements_change_result=True,**window)
                    measure_issues.append(issue)
                    return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                checks["as_of_detail"]=dict(**window,invariant_to_later_movements=True)
            if groups:
                checks["local_number_groups"]=groups
            site_population=member_counts.cross_site(request,subject,membership,workspace,tables,names,rows,stmt)
            if site_population:
                if not site_population["verified"]:
                    issue=dict(check="cross_site_distinct",problem="membership_or_threshold")
                    measure_issues.append(issue)
                    return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                checks["distinct_memberships"]=site_population
            if not (applied or window or via_membership):
                def check_distinct(probe):
                    query,physical=guarded(db,probe,observed,aggregate_only=aggregate_only)
                    require(set(physical)==set(refs),"source_coverage")
                    for veto in vetoes:
                        validate_join_scope(query,veto)
                    validate_join_scope(query,metadata)
                    check_numeric_casts(db,query,observed)
                    return _run(db,query)
                correction=None if absence else distinct_rollups.correct(
                    request,stmt,names,rows,tables,workspace,aliases,check_distinct)
                if correction:
                    proposal,reason=correction
                    if proposal is None:
                        issue=dict(check="nonadditive_distinct",problem=reason["problem"])
                        measure_issues.append(issue)
                        return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                    stmt,names,rows=proposal
                    checks["distinct_rollup"]=reason
                elif not site_population and subject:
                    evaluated=member_counts.verify(subject,stmt,names,rows,aliases,check_distinct)
                    if evaluated:
                        proposal,reason=evaluated
                        if proposal is None:
                            issue=dict(check="subject_identity",problem=reason["problem"])
                            measure_issues.append(issue)
                            return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                        stmt,names,rows=proposal
                        checks["distinct_subjects"]=reason
            shape = {"rows":len(rows), "column_count":len(names), "status":"ok" if rows else "no_rows"}
            if rows and not any(any(x is not None for x in row) for row in rows):
                shape["status"] = "blank_result"
            count_checks=inspect_counts(request,stmt,primary,
                                        lambda q:_run(db,guarded(db,q,observed)[0])[1])
            if count_checks:
                checks["entity_grain"]=count_checks
                if any(item["unsafe"] for item in count_checks):
                    shape["status"]="repeated_identity"
            if is_build:
                ordered = contracts_sql.ordered_projection(stmt,names,task.columns)
                if not ordered:
                    shape["status"] = "column_contract"
                else:
                    if names != list(task.columns):
                        stmt = ordered
                        names,rows = _run(db,stmt)
                    if quarter_keys:
                        calendar_contract(stmt,names,rows,quarter_keys,
                                          {c for t in origins for c in tables[t].fields})
                        checks["quarter_number"] = list(quarter_keys)
                    checks.update(contracts_sql.check_output(names,rows,task.columns,grain=task.grain,
                                                             required_values=task.required))
                    checks["audit"] = contracts_sql.audit_select(db,stmt,task.columns,contract)
                    if singleton and not task.grain:
                        # Rechecked independently by audit_select, including the empty population.
                        count=checks["audit"]["rows"]
                        checks["grain"]={"rows":count,"groups":int(count>0),"repeated":max(0,count-1),
                                         "basis":"single_total"}
                        if count!=1:
                            checks["violations"].append("single_total")
                    else:
                        with bound(db):
                            checks["grain"] = contracts_sql.check_grain(db,stmt,task.grain)
                    if checks["violations"] or checks["audit"]["violations"] or checks["grain"]["repeated"]:
                        shape["status"] = "grain_contract"
            if shape["status"]=="ok":
                output=output_grain.inspect(request,labels,stmt,names,rows)
                if output:
                    if output["repeated"]:
                        measure_issues.append(output)
                        return None,dict(shape={"status":"measurement_conflict"},checks=output)
                    checks["output_group"]=output
            if denied_set and shape["status"]=="ok":
                if equivalent_join or anti_rollup:
                    require(any(m.get("filter_proof")=="exact_negative_membership" for m in measured),
                            "unmatched_parent_loss")
                if not denied_set.amounts.matches(rows):
                    issue=dict(check="negative_membership",problem="qualified_sum_disagreement")
                    measure_issues.append(issue)
                    return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                checks["negative_membership"]=dict(roles=denied_set.amounts.roles,verified=True)
            if counted and shape["status"]=="ok":
                if not counted.matches(rows):
                    issue=dict(check="group_membership",roles=counted.roles)
                    measure_issues.append(issue)
                    return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                checks["group_membership"]=dict(roles=counted.roles,verified=True)
                if counted.verified_lookup:
                    checks["group_membership"]["registry_check"]=counted.verified_lookup
            if event_measures and shape["status"]=="ok":
                if not event_measures.matches(rows,names,origins):
                    issue=dict(check="event_measurement",problem="counts_or_order")
                    measure_issues.append(issue)
                    return None,dict(shape={"status":"measurement_conflict"},checks=issue)
                checks["event_measures"]=event_measures.proof()
            if measured:
                checks["relationships"] = measured
            if scales:
                checks["decimal_rescaling"] = scales
            if conditions:
                require(all(population_filter.covers(stmt,c) for c in conditions),"population_filter_unverified")
                checks["population_filter"]=population
                if equivalent_join:
                    checks["population_equivalence"]=equivalent_join
            if validity:
                require(validity_window.covers(stmt,validity),"validity_bounds_unverified")
                checks["validity_bounds"]=validity
            proof = {"sql":stmt,"shape":shape,"checks":checks,"sources":origins}
            value = {"columns":names,"rows":rows,"sql":stmt,"sources":origins,"checks":checks}
            if shape["status"]=="ok" and not analyst.issue(request,stmt):
                if best:
                    reason = verify_revision(request,best["sql"],stmt,primary,implicit)
                    if (set(best["sources"]) < set(origins) and names==best["columns"]
                            and rows==best["rows"]):
                        shape["status"]="redundant_source"
                    elif reason:
                        best["checks"]["identity_guard"] = reason
                        shape["status"]="entity_identity"
                    elif is_build and not contracts_sql.verify_contract_candidate(
                            best["checks"]["audit"], checks["audit"]):
                        shape["status"]="unsupported_revision"
                if shape["status"]=="ok":
                    best.update(value)
            return value,proof
        rule = ("No arbitrary table or metadata reads. Explicitly name each column. "
                "Keep decimals exact. Return a final result, not a sample. No SELECT * anywhere. "
                "Use only one read query. Respect the ordered output contract exactly where specified.")
        if needed==set(task.sources):
            rule+=" Use every required source."
        else:
            rule+=" Required inputs: "+canonical(sorted(t for t in observed if actual(t) in needed))
            rule+=(". Do not read any other table." if exclusive else
                   ". Other tables are optional. Skip them if not needed to answer. Avoid redundant joins.")
        if aggregate_only:
            rule += " This is an aggregate-only request."
        if quarter_keys:
            rule += (" Use QUARTER(CAST(date_column AS DATE)) for a calendar quarter number, "
                     "1 through 4. Use the same expression for grouping. Do not derive it manually.")
        if len(tables)>1:
            rule+=probe_feedback.focus_guide(request,scoped or facts)
            rule += (" This reader supports LEFT and INNER joins, not correlated subqueries, EXISTS, "
                     "SEMI or ANTI joins. To exclude a parent with any disqualifying child, LEFT JOIN a CTE "
                     "of distinct disqualifying keys and require a NULL on the right. Keep all key parts.")
        if anchor:
            rule+=(" The requested calendar belongs to "+anchor["parent"]+
                   ". Preserve every qualifying parent even when no detail qualifies. "
                   "Compute the detail measure independently by the full shared key in "+
                   anchor["detail"]+". Use the parent set on the LEFT in the final join. "
                   "Do not restrict the detail period just because the parent has a cohort window.")
        if window:
            rule+=" Independently enforce the requested movement cutoff in the listed detail source."
        if temporal_series.requested(request):
            temporal_series.register(db)
            rule+=" "+temporal_series.HELP
        recover=repair_context.RepairContext(ask)
        exclusion_feedback=[]
        def retry(messages):
            if (denied_set and anti_rollup and not compiled and not exclusion_feedback
                    and len(messages)>2 and messages[-1]["role"]=="user"):
                import json
                obs=json.loads(messages[-1]["content"])
                status=obs.get("status")
                if (status=="unmatched_parent_loss" and lost_parents
                        or status=="measurement_conflict" and measure_issues
                        and measure_issues[-1]["check"] in ("population_scope","negative_membership")):
                    candidate=denied_set.plan.suggestion(task.columns,request) if denied_set.plan else None
                    if candidate:
                        # Host-derived candidate only. No data or verifier totals leave
                        # this process. A returned proposal goes through all usual gates.
                        obs["unexecuted_candidate"]=candidate
                        obs["instruction"]=(
                            "Your query failed to prove which parents remain. Review this unexecuted plan "
                            "built from the requested terms and declared roles. If it covers the entire "
                            "request return it as sql. Otherwise correct it or abstain. Do not return keep.")
                        # The rejected proposal stays in the audit, not the
                        # model's fresh review of a typed alternative. Keep the
                        # original policy, request, access scope and catalogue.
                        exclusion_feedback.append(dict(reason=status,sql_sha256=digest(candidate),
                                                       fresh_review=True))
                        return ask([*messages[:2],{"role":"user","content":canonical(obs)}])
            if source_issues and len(messages)>2 and messages[-1]["role"]=="user":
                import json
                obs=json.loads(messages[-1]["content"])
                if obs.get("repeated_problem",obs.get("status"))=="source_coverage":
                    obs["source_check"]=source_issues[-1]
                    obs["instruction"]=repair_context.source_advice(source_issues[-1])
                    if scoped or additional:
                        obs["measured_paths"]=scoped+additional
                    return recover(messages,obs)
            if (scoped or additional) and len(messages)>2 and messages[-1]["role"]=="user":
                import json
                obs=json.loads(messages[-1]["content"])
                repeated=obs.get("repeated_problem")
                if (repeated=="duplicated_parent_amount" or
                        repeated=="identity_scope" and failures and
                        failures[-1].get("check") in {"repeated_parent_count","inconsistent_total"}):
                    obs["measured_paths"]=scoped+additional
                    if repeated=="identity_scope":
                        obs["identity_check"]=failures[-1]
                    obs["instruction"]=(
                        "The same rejected SQL was proposed again. Change its structure. "
                        "For each relevant detail source create a separate CTE keyed by EVERY "
                        "detail-side document component shown in measured_paths. Compute the "
                        "requested line measures there. Join THAT one-row-per-document CTE to "
                        "eligible documents ON all corresponding fields. Only then group by the "
                        "report dimensions. Do not use DISTINCT amounts. Preserve filters, any "
                        "requested sign convention and missing-detail rules. If uncertain abstain.")
                    return ask([*messages[:-1],{"role":"user","content":canonical(obs)}])
            if lost_parents and len(messages)>2 and messages[-1]["role"]=="user":
                import json
                obs=json.loads(messages[-1]["content"])
                if obs.get("repeated_problem",obs.get("status"))=="unmatched_parent_loss":
                    obs["failed_join"]=lost_parents[-1]
                    obs["instruction"]=(
                        "Required parent rows would be lost. Null omitted_keys means unmeasured. "
                        "Build the eligible parent set separately first. If one eligible revision is "
                        "requested, select eligible detail records before ranking by version and reduce "
                        "to one per full key inside a detail CTE. LEFT JOIN that result onto the parent "
                        "set. Do not put a detail-side eligibility filter in the final WHERE. Check each "
                        "later join for loss of rows with no details. Preserve group and output units.")
                    return ask([*messages[:-1],{"role":"user","content":canonical(obs)}])
            if measure_issues and len(messages)>2 and messages[-1]["role"]=="user":
                import json
                obs=json.loads(messages[-1]["content"])
                if obs.get("repeated_problem",obs.get("status"))=="measurement_conflict":
                    obs["measurement"]=measure_issues[-1]
                    check=measure_issues[-1]["check"]
                    obs["instruction"]={**measure_claims.ADVICE,"as_of_detail":asof.ADVICE,
                                        "population_scope":population_filter.INSTRUCTION,
                                        "validity_bounds":validity_window.ADVICE,
                                        "validity_absence":(gap.guidance() if isinstance(gap,validity_absence.Reconciled) else validity_absence.ADVICE),
                                        "negative_membership":negative_membership.ADVICE,
                                        "document_membership":document_membership.INSTRUCTION,
                                        "category_qualifier":business_filters.ADVICE,
                                        "paired_events":paired_events.ADVICE,
                                        "output_group":output_grain.ADVICE,
                                        "group_membership":group_membership.ADVICE,
                                        "signed_categories":business_filters.SIGN_ADVICE,
                                        "outside_cohort":cohort.ADVICE,
                                        "whole_group_absence":nested_counts.ABSENCE,
                                        "event_measurement":(
                                            "Recheck the requested column order and counted objects. The event "
                                            "table already reflects the authorized window. Preserve all parent rows "
                                            "with a LEFT JOIN on the complete key. Sum the registered event counts, "
                                            "not the number of groups. Count parents with no matching event separately."),
                                        "subject_identity":member_counts.ADVICE,
                                        "cross_site_distinct":member_counts.SITES,
                                        "nonadditive_distinct":distinct_rollups.ADVICE}[check]
                    return recover(messages,obs)
            if clock_issues and len(messages)>2 and messages[-1]["role"]=="user":
                import json
                obs=json.loads(messages[-1]["content"])
                if obs.get("status") in {"invalid_plan","additional_calendar_window","duplicate_invalid"}:
                    obs["calendar_check"]=clock_issues[-1]
                    obs["calendar_action"]=clock_rule
                    messages=[*messages[:-1],{"role":"user","content":canonical(obs)}]
            if failures and len(messages)>2 and messages[-1]["role"]=="user":
                import json
                obs=json.loads(messages[-1]["content"])
                if obs.get("repeated_problem",obs.get("status"))=="identity_scope":
                    obs["identity_check"]=failures[-1]
                    if scoped or additional:
                        obs["measured_paths"]=scoped+additional
                    if dimensions and failures[-1].get("reason") in {"missing_key_components","correlated_subquery"}:
                        obs["resolution"]=nested_counts.GUIDE
                        if absence:
                            obs["resolution"]+=" "+nested_counts.ABSENCE
                        return ask([*messages[:-1],{"role":"user","content":canonical(obs)}])
                    if failures[-1].get("check") in {"repeated_parent_count","inconsistent_total"}:
                        problem=("A SUM receives non-zero inputs outside the requested count population. "
                                 if failures[-1]["check"]=="inconsistent_total" else
                                 "The requested document count includes repeated joined rows. "
                                 "duplicate_keys counts full parent keys repeated in a group. ")
                        obs["resolution"]=(
                            problem+"First select "
                            "eligible parents, then roll up the qualifying details once per complete key "
                            "before joining. Keep the requested unmatched parents and repeated amounts. "
                            "A filter on COUNT alone does not restrict neighboring SUMs. Check that each "
                            "total applies to exactly its requested population.")
                        return ask([*messages[:-1],{"role":"user","content":canonical(obs)}])
                    if failures[-1].get("check")=="local_number_aggregation":
                        obs["resolution"]=(
                            "The intermediate grouping, distinct count or window lost part of a composite "
                            "identifier. Conflicts is the number of groups containing DIFFERENT owners of "
                            "the same number (null means the owner is no longer visible). Keep both columns "
                            "together through projections and any per-entity reduction. A larger region is "
                            "not that scope. If each joined row already represents one complete entity, skip "
                            "the redundant per-number reduction. Keep the requested final aggregation.")
                        return ask([*messages[:-1],{"role":"user","content":canonical(obs)}])
                    obs["resolution"]=(
                        "Rewrite the failing join, do not repeat the rejected query. Project each listed "
                        "component unchanged through every intermediate relation up to the join. "
                        "Match the complete key with direct AND equalities before any higher-level "
                        "aggregation. Only if the user requests one qualifying child per key, filter "
                        "eligibility before ranking, partition by the entire key in a separate CTE and "
                        "apply the requested order and tie policy on that side. No correlated "
                        "subqueries. Do not change the user's inclusion or exclusion policy.")
                    if len(observed)==1 and failures[-1].get("reason")=="missing_key_components":
                        obs["resolution"]+=(
                            " This single input may not need a self-join. Carry per-entity values "
                            "with partitioned windows or ordered aggregates over the full entity "
                            "key. Do not join an entity to a global aggregate by date or value.")
                    return recover(messages,obs)
            return ask(messages)
        # A local typed plan is independently recomputed over the registered
        # records. It has no second LLM turn or transport to charge for one.
        compiled = getattr(ask, "local_compiler", False) is True
        from ..algorithms import answer_grain
        from . import series_binding
        local_series={}
        # An output with a fixed schema must never grow extra columns.
        # Only declared public symbols from the authorized projection count.
        if not (compiled or is_build or aggregate_only):
            if "nx_ema_peak" in rule and not applied:
                annual=series_binding.annual(request,observed,labels)
                if annual:
                    local_series["annual"]=annual
            for table,meta in observed.items():
                roles=answer_grain.public_quote(labels.get(table,{}).get("columns",{}),meta["columns"])
                if roles:
                    meta["market_roles"]=roles
                    if len(tables)==1 and len(observed)==1 and table in tables and not applied:
                        panel=series_binding.monthly(request,workspace.sources[table],tables[table],
                                                     roles,meta["columns"])
                        if panel:
                            local_series["monthly"]=panel
                            rule+=series_binding.ADVICE+" "+canonical(panel)
                totals=answer_grain.measured_totals(labels.get(table,{}).get("columns",{}),meta["columns"])
                if totals:
                    meta["pooled_measure"]=totals
        value, history = inquiry.plan(db,request,observed,documentation,reader,retry,
                                      series_labels=({t:l["columns"] for t,l in labels.items()}
                                                     if not (is_build or aggregate_only) else None),
                                      count_probe=read_collision_count,
                                      term_inventory=tested if not compiled else (),typed_search=not compiled,
                                      attempts=1 if compiled else attempts,audit=not compiled,rules=rule,
                                      pause_on=("unsafe_calendar","category_choice_needed",
                                                "category_code_incomplete"))
        proof = {"attempts":[_feedback(h) for h in history], "evidence_pairs":len(evidence_log["edges"]),
                 "declared_pairs":len(facts),"prepared":sorted(evidence_log["views"]),
                 "schema_sha256":digest(evidence_text)}
        if local_series:
            proof["series_roles"]=local_series
        if scoped:
            proof["measured_key_constraints"] = scoped
        if optional_grain:
            proof["optional_grain_check"]=optional_grain.local
        if additional:
            proof["detail_key_checks"]=additional
        if categories:
            proof["category_checks"]=categories
        if paired and value and "paired_events" in value["checks"]:
            proof["paired_events"]=value["checks"]["paired_events"]
        if population and value and value.get("checks",{}).get("population_filter")==population:
            proof["population_filter"]=population
        if validity and value:
            proof["validity_bounds"]=validity
        if gap and value and value.get("checks",{}).get("validity_absence"):
            proof["validity_absence"]=value["checks"]["validity_absence"]
        if signs:
            proof["signed_category_checks"]=signs
        if chain:
            proof["retained_chain"]=chain
        if contract_for_rollup:
            proof["retained_output_contract"]=True
        if singleton:
            proof["single_total_required"]=True
        if dimensions:
            proof["nested_identifiers"]=dimensions
        if membership:
            proof["membership_projection"]={"verified":True,
                "used":bool(value and "membership_projection" in value["checks"])}
        if absence:
            proof["whole_group_absence"]={"mixed_membership":absence["mixed"],"columns":list(absence["expected"])}
        if measure_storage:
            proof["measure_storage"]=measure_storage
        if claims:
            proof["requested_measures"]=claims
        if exclusion_feedback:
            proof["exclusion_replanning"]=exclusion_feedback
        if lost_parents:
            proof["parent_losses"]=lost_parents
        if source_issues:
            proof["source_conflicts"]=source_issues
        if measure_issues:
            proof["measurement_conflicts"]=measure_issues
        if window:
            proof["movement_cutoff"]=window
        if same_cohort:
            proof["shared_movement_cohort_requested"]=True
        if optional:
            proof["optional_lookups"]=optional
        if group_checks:
            proof["local_number_groups"]=group_checks
        if clock:
            proof["calendar_scope"]=clock["requested"]
        if clock_issues:
            proof["calendar_issues"]=clock_issues
        if category_checks:
            proof["grouping_checks"]=category_checks
        if names_in_request:
            proof["request_terms"]=names_in_request
        if tested:
            proof["purchase_terms"]=tested
        if codes:
            proof["request_codes"]=codes
        if failures:
            proof["scope_failures"] = failures
        filters=[h["filter_checks"] for h in history if h.get("filter_checks")]
        if filters:
            proof["unmatched_filters"]=filters
        if value is not None:
            if date_choice:
                proof["calendar_membership_verified"]=True
            relevant=[r for r in applied if r["source"] in value["sources"]]
            value["lineage"] = {"source_tables":value["sources"],
                                "views":{k:v for k,v in evidence_log["views"].items()
                                         if v["table"] in value["sources"] and
                                         (not membership or k!=nested_counts.MEMBERSHIPS or
                                          "membership_projection" in value["checks"])},
                                "sql_sha256":digest(value["sql"]), "applied_rules":relevant}
            if document:
                value["lineage"]["document_membership"]=document.describe()
            proof["inputs_used"]=value["sources"]
            proof["inputs_considered"]=list(task.sources)
        return value, proof
