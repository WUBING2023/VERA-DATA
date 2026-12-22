"""Reviewed, local column policies. Only apply a fresh inference if it matches an approval.

The store contains no executable expressions and no data samples. A proposed
rule cannot run as a side effect of planning. Rules are re-derived from the
current, authorized snapshot before a scoped approval is used.
"""
from contextlib import contextmanager, closing
from decimal import Decimal, InvalidOperation
import os
import re
import sqlite3

from ..algorithms import autoclean as ac
from ..store import canonical, digest
from .databases import load_tables, path_below, principal


VERSION = "local-typed-clean-1"
APPLICATION = 0x4E585252
_CURRENCY = re.compile(r"(?i)^(USD|EUR|GBP|CAD|AUD|[$€£])\s*|\s*(USD|EUR|GBP|CAD|AUD)$")
_RMB = re.compile(r"(?i)^(?:人民币|CNY|RMB)\s*([+-]?[0-9][0-9,.]*)\s*元?$|^([+-]?[0-9][0-9,.]*)\s*(?:人民币|CNY|RMB)$")
_DECIMAL = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")
_CALENDAR = re.compile(r"^(?:[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}|[0-9]{1,2}[-/][0-9]{1,2}[-/][0-9]{4})$")


@contextmanager
def _db(workspace, root, *, create=False):
    if not workspace.rulebook:
        yield None
        return
    file = path_below(root, workspace.rulebook.file, existing=False)
    new = not file.exists()
    if new and not create:
        yield None
        return
    if new:
        fd = os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    if file.stat().st_nlink > 1:
        raise ValueError("Store must have a distinct physical file.")
    with closing(sqlite3.connect(file.as_uri()+"?mode=rw", uri=True, timeout=4)) as db, db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("BEGIN IMMEDIATE")
        if new:
            db.execute(f"PRAGMA application_id={APPLICATION}")
            db.execute("CREATE TABLE decisions(id TEXT PRIMARY KEY, scope TEXT, policy TEXT, source TEXT, "
                       "field TEXT, snapshot TEXT, kind TEXT, reviewer TEXT)")
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, occurred TEXT DEFAULT CURRENT_TIMESTAMP, "
                       "id TEXT, action TEXT, actor TEXT, snapshot TEXT, changes INTEGER)")
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION:
            raise ValueError("Not a Nexus rule store.")
        if set(db.execute("SELECT type,name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")) != {
                ("table", "decisions"), ("table", "events")}:
            raise ValueError("Unexpected store schema.")
        yield db


def _event(db, key, action, snapshot, count=0, *, actor=None):
    db.execute("INSERT INTO events(id,action,actor,snapshot,changes) VALUES(?,?,?,?,?)",
               (key, action, actor or principal(), snapshot, count))


def _valid_specs(workspace, tables):
    """Only granted, non-identity fields are writable, even in a derived copy."""
    for name, grant in sorted(workspace.writable.items()):
        for col in sorted(grant & tables[name].fields.keys()):
            if tables[name].fields[col].namespace or col in workspace.sources[name].primary:
                continue
            yield name, col


def _scope(workspace, source, field):
    policy = workspace.sources[source]
    location = policy.file if not policy.service else ["postgresql",policy.service,policy.database_schema]
    return digest(["rule-scope", workspace.organization, workspace.purpose, source, field,
                   location, policy.table])


def _reference(spec, tables, rows, column):
    ref = tables[spec.reference]
    partition = sorted(spec.partition)
    def identifier(row, key, fields):
        parts = [row[c] for c in fields]+[row[key]]
        return None if any(x is None or not str(x).strip() for x in parts) else tuple(str(x).strip() for x in parts)
    mapping = {}
    for entry in ref.records:
        row = entry["data"]
        key = identifier(row, spec.key, [spec.partition[c] for c in partition])
        value = row[spec.value]
        if key is None or value is None or not str(value).strip():
            return {}, None, "incomplete_dictionary"
        if key in mapping and canonical(mapping[key]) != canonical(value):
            return {}, None, "conflicting_dictionary"
        mapping[key] = value
    result = []
    for row in rows:
        if row[column] is None:
            result.append(None)
            continue
        key = identifier(row, column, partition)
        if key not in mapping:
            return {}, None, "unmapped_value"
        result.append(mapping[key])
    spec_hash = digest(sorted((list(k), v) for k, v in mapping.items()))
    return {"kind": "lookup", "policy": spec.model_dump(mode="json"), "dictionary": spec_hash,
            "type": ref.fields[spec.value].type}, result, None


def _discover_reference(workspace, tables, spec):
    """A host-selected table is the whole search space. A retrieval score
    may order candidates, never settle a tie. Check all combinations on
    all authorized rows, before proposing a rule for separate review.

    The automatic path supports code + meaning and scope + code + meaning.
    Wider, temporal and multi-scope dictionaries require explicit roles.
    """
    from ..algorithms.discovery import discover
    src, ref = tables[spec.source],tables[spec.reference]
    keys = set(workspace.sources[spec.reference].primary)
    cols = list(ref.fields)
    width = len(cols)
    proof={"method":"full_lookup","reference":spec.reference,"checked":0,"compatible":0}
    if width not in (2,3) or keys and len(keys)!=width-1:
        return spec,"dictionary_shape",proof
    ranked = discover({spec.source:src,spec.reference:ref},spec.source,spec.field)
    # Try even partial-overlap candidates. Whitespace handling is checked
    # again below. Declared key columns rule out non-key alternatives.
    options=[v["column"] for v in ranked["candidates"]+ranked["other_columns"]]
    options.extend(c for c in cols if c not in options)
    possible=[]
    all_inputs=[row["data"] for row in src.records]
    def values(data,c):
        return {str(row["data"][c]).strip() for row in data.records if row["data"][c] is not None}
    # Only registered scopes may participate. Shared namespaces take
    # precedence, but an unqualified scope still needs full row evidence.
    ref_domains = {c:values(ref,c) for c in cols}
    codes = values(src,spec.field)
    if not codes or "" in codes:
        return spec,"no_dictionary_binding",proof
    for code in options:
        if keys and code not in keys or not codes <= ref_domains[code]:
            continue
        for meaning in cols:
            if meaning==code or meaning in keys or ref.fields[meaning].namespace:
                continue
            other = [c for c in cols if c not in (code,meaning)]
            parts = [{}]
            if other:
                scope,=other
                name=ref.fields[scope].namespace
                parts=[{c:scope} for c,field in src.fields.items() if c!=spec.field and
                       c not in workspace.writable.get(spec.source,()) and
                       (not name or field.namespace==name) and
                       values(src,c) <= ref_domains[scope]]
            for part in parts:
                proof["checked"]+=1
                if proof["checked"]>64:
                    return spec,"dictionary_shape",proof
                candidate=spec.model_copy(update=dict(key=code,value=meaning,partition=part))
                _,mapped,reason=_reference(candidate,tables,all_inputs,spec.field)
                if reason:
                    continue
                # Require a consistent unique reference and some empirical
                # separation between meanings. A single key is too weak.
                if len({canonical(v) for v in mapped if v is not None})<2:
                    continue
                possible.append(candidate)
    proof["compatible"]=len(possible)
    if len(possible)!=1:
        return spec, ("competing_dictionary_bindings" if possible else "no_dictionary_binding"),proof
    return possible[0],None,proof


def _number(v, terms):
    # A bare yen sign, an amount in cents or an unqualified unit does not
    # establish a currency. Never invent exchange rates.
    rmb=_RMB.fullmatch(v)
    normalized = (ac.tidy_number(rmb[1] or rmb[2]) if rmb else ac.numeric_unit(v, terms))
    if normalized is None or not _DECIMAL.fullmatch(normalized) or re.match(r"^[+-]?0\d", normalized):
        return None
    num = Decimal(normalized)
    if len(num.as_tuple().digits) > 30 or num.as_tuple().exponent < -8:
        return None
    tag = _CURRENCY.search(v)
    unit = ac.DECIMAL_WITH_UNIT.fullmatch(v)
    return (format(num, "f"), "CNY" if rmb else tag[0].strip().upper() if tag else ac.unit_stem(unit[2]) if unit else "")


def _derive(column, values, recipe):
    present = [str(v).strip() for v in values if v is not None]
    if not present or any(not v for v in present):
        return {}, None, "empty_value_policy_needed"
    terms = ac.words(column)
    actions = {op.get("expression", "").removeprefix("value.") for op in recipe}
    def transform(fn):
        return [fn(str(v).strip()) if v is not None else None for v in values]
    if not terms & ac.IDENTIFIER:
        # A field can be a calendar even when the alias conveys no meaning.
        # Only propose a conversion for complete day-level patterns with
        # repeated evidence. An ambiguous order is not guessed. This never
        # applies automatically and cannot convert a registered identifier.
        series = len(set(present))>=2 and all(_CALENDAR.fullmatch(v) for v in present)
        if terms & ac.TEMPORAL or (series and any(
                not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",v) for v in present)):
            order = ac.date_order(present)
            if not all(_CALENDAR.fullmatch(v) for v in present):
                return {}, None, "time_or_format_needs_definition"
            dts = {v: ac.date_value(v, order) for v in set(present)}
            if None in dts.values():
                return {}, None, "ambiguous_or_invalid_calendar"
            return ({"kind":"calendar", "order":order, "type":"text"},
                    transform(lambda v: dts[v].date().isoformat()), None)
        # A registered editable column may have an opaque name. A literal
        # unit is stronger evidence than a translation of its column title.
        # Even one such marker requires validating every value and unit.
        currency_literal = any(_RMB.fullmatch(v) or (_CURRENCY.search(v) and ac.tidy_number(v) is not None)
                               for v in present)
        if terms & ac.MEASUREMENT or "toNumber()" in actions or currency_literal:
            try:
                parsed = {v: _number(v, terms) for v in set(present)}
            except (ValueError, InvalidOperation):
                return {}, None, "invalid_decimal"
            if None in parsed.values():
                return {}, None, "mixed_format_or_identifier"
            units = {v[1] for v in parsed.values()}
            if len(units) != 1:
                return {}, None, "mixed_units"
            # Keep exact decimals as canonical strings until typed materialization.
            return ({"kind":"decimal", "unit":units.pop(), "type":"text"},
                    transform(lambda v: parsed[v][0]), None)
        if terms & ac.CATEGORY and any(op.get("op") == "core/mass-edit" for op in recipe):
            return {}, None, "dictionary_required"
        if terms & ac.CATEGORY and "toUppercase()" in actions:
            return {"kind":"uppercase", "type":"text"}, transform(str.upper), None
    if "trim()" in actions or any(isinstance(x, str) and x.strip() != x for x in values):
        if terms & ac.IDENTIFIER and len(set(present)) != len({str(x) for x in values if x is not None}):
            return {}, None, "identifier_collision"
        return {"kind":"trim", "type":"text"}, transform(str), None
    return {}, None, "unchanged"


def infer(workspace, tables, source, field):
    table = tables[source]
    spec = workspace.sources[source]
    rows = [record["data"] for record in table.records]
    before = [row[field] for row in rows]
    label = getattr(spec,"labels",{}).get(field,"")
    profile_name = field
    if label and not ac.words(field) & ac.IDENTIFIER:
        if re.search(r"编号|序号|代码|账号|单号|号码|编码", label):
            profile_name += "_id"
        elif re.search(r"日期|年月日|日$|\bdate\b",label,re.I):
            profile_name += "_date"
        elif re.search(r"金额|单价|总价|费用|实收|票价|应收|票款|价款",label):
            profile_name += "_amount"
    recipe = ac.select_type(profile_name, ["" if v is None else str(v) for v in before])
    ref = next((s for s in workspace.rulebook.standards if (s.source, s.field) == (source, field)),
               None) if workspace.rulebook else None
    discovery=None
    if ref:
        reason=None
        if ref.key is None:
            ref,reason,discovery=_discover_reference(workspace,tables,ref)
        if reason:
            rule,after={},None
        else:
            rule, after, reason = _reference(ref, tables, rows, field)
    else:
        rule, after, reason = _derive(profile_name, before, recipe)
    scope = _scope(workspace, source, field)
    schema = [spec.headers.get(c, c) for c in [field, *(sorted(ref.partition) if ref else ())]]
    # Bind the physical dictionary and its schema, not merely its alias.
    declaration = None
    if ref:
        dictionary = workspace.sources[ref.reference]
        declaration = dictionary.model_dump(mode="json")
        if not dictionary.labels and not dictionary.label:
            declaration.pop("labels")
            declaration.pop("label")
        if discovery:
            declaration["binding_method"]="discovery-v1"
        if dictionary.service:
            declaration["physical_database"] = tables[ref.reference].resource
        else:
            declaration.pop("service")
            declaration.pop("database_schema")
    if spec.service:
        schema.append(table.resource)
    if label or spec.label:
        schema.append([spec.label,label])
    policy = digest([VERSION, rule, schema, table.fields[field].model_dump(mode="json"),
                     list(spec.primary), declaration])
    snapshot = digest([[row[c] for c in [field, *(sorted(ref.partition) if ref else ())]] for row in rows])
    key = digest([scope, policy, snapshot])
    changes = [] if after is None else [i for i, (v,w) in enumerate(zip(before,after,strict=True))
                                       if canonical(v) != canonical(w)]
    item = {"source":source,"field":field,"scope":scope,"snapshot":snapshot,"policy":policy,
            "rule":rule,"reason":reason,"id":key,"rows":len(rows),"changed":len(changes),
            "missing":sum(v is None for v in before),"inferred_operations":len(recipe)}
    if discovery:
        item["discovery"]=discovery
    if workspace.allow_row_tables:
        # A code may have a different meaning at two sites. Prefer examples
        # with that same code, keeping only the registered partition columns.
        selected=changes[:3]
        if changes and ref and ref.partition:
            first={}
            for i in changes:
                k=canonical(before[i])
                a=first.setdefault(k,i)
                if canonical(after[a])!=canonical(after[i]):
                    selected=[a,i]+[v for v in selected if v not in (a,i)][:1]
                    break
        item["preview"] = [{"position":i+1, "before":before[i],"after":after[i],
                            **({"partition":{c:rows[i][c] for c in ref.partition}}
                               if ref and ref.partition else {})} for i in selected]
    return item, after


def propose(workspace, root, tables, requested):
    authorized = set(_valid_specs(workspace, tables))
    if not requested or not set(requested) <= authorized:
        raise ValueError("Cleaning scope not granted.")
    rows = []
    with _db(workspace, root, create=True) as db:
        for source, field in sorted(set(requested)):
            item, _ = infer(workspace, tables, source, field)
            state = "unavailable" if item["reason"] else "preview"
            if db is not None and not item["reason"]:
                db.execute("INSERT OR IGNORE INTO decisions VALUES (?,?,?,?,?,?,?,NULL)",
                           (item["id"], item["scope"], item["policy"], source, field,
                            item["snapshot"], item["rule"]["kind"]))
                previous = db.execute("SELECT reviewer,id FROM decisions WHERE scope=? AND policy=? "
                                      "AND reviewer IS NOT NULL", (item["scope"], item["policy"])).fetchall()
                active = [v[1] for v in previous if v[0] in workspace.rulebook.reviewers]
                state = "approved" if len(active)==1 else "pending"
                if state=="approved":
                    item["active_id"]=active[0]
                _event(db, item["id"], "preview", item["snapshot"], item["changed"])
            rows.append(dict(item, state=state))
    return {"rules": rows, "writes_to_source":0, "persisted":bool(workspace.rulebook)}


def review(workspace, root, ids, *, revoke=False, web_actor=None):
    """Control plane only. Only the host may supply an authenticated reviewer."""
    who = principal() if web_actor is None else "web:"+web_actor
    if (not workspace.rulebook or who not in workspace.rulebook.reviewers or not ids
            or len(set(ids)) != len(ids) or not all(re.fullmatch("[a-f0-9]{64}", v) for v in ids)):
        raise ValueError("No approval grant or invalid selection.")
    tables = load_tables(workspace, root)
    authorized = set(_valid_specs(workspace, tables))
    with _db(workspace, root) as db:
        if db is None:
            raise ValueError("No proposals.")
        for key in ids:
            prior = db.execute("SELECT source,field,scope,policy,snapshot,reviewer FROM decisions "
                               "WHERE id=?", (key,)).fetchone()
            if not prior or tuple(prior[:2]) not in authorized or prior[2] != _scope(workspace, *prior[:2]):
                raise ValueError("Unknown or out-of-scope proposal.")
            if revoke:
                if not prior[-1]:
                    raise ValueError("Rule not approved.")
                db.execute("UPDATE decisions SET reviewer=NULL WHERE id=?", (key,))
                _event(db, key, "revoked", prior[4], actor=who)
            else:
                item, _ = infer(workspace, tables, *prior[:2])
                if item["id"] != key or item["reason"] or list(prior[2:5]) != [
                        item["scope"], item["policy"], item["snapshot"]]:
                    raise ValueError("Scope or data changed. Request a fresh preview.")
                db.execute("UPDATE decisions SET reviewer=NULL WHERE scope=?", (item["scope"],))
                db.execute("UPDATE decisions SET reviewer=? WHERE id=?", (who,key))
                _event(db, key, "approved", item["snapshot"], item["changed"], actor=who)
    return {"action":"revoked" if revoke else "approved", "rules":list(ids), "writes_to_source":0}


def apply_approved(workspace, root, tables, *, sources=None):
    """Decisions apply to in-memory snapshots only. Recheck changed batches, type and scope."""
    from collections import defaultdict
    outputs, used, invalid = dict(tables), [], []
    staged = defaultdict(list)
    with _db(workspace, root) as db:
        if db is None:
            return outputs, used, invalid
        for source, field in _valid_specs(workspace, tables):
            if sources is not None and source not in sources:
                continue
            scope = _scope(workspace,source,field)
            found = db.execute("SELECT id,policy,reviewer,snapshot FROM decisions WHERE scope=? "
                               "AND reviewer IS NOT NULL", (scope,)).fetchall()
            if not found:
                continue
            item, values = infer(workspace,tables,source,field)
            key, policy, reviewer, old_snapshot = found[0]
            if (len(found) != 1 or reviewer not in workspace.rulebook.reviewers or item["reason"]
                    or policy != item["policy"] or digest([scope, policy, old_snapshot]) != key):
                _event(db, key, "review_required", item["snapshot"])
                invalid.append({"source":source, "field":field, "id":key,
                                "reason":item["reason"] or "definition_or_type_changed"})
                continue
            staged[source].append((field, item, values))
            used.append({"source":source, "field":field, "id":key, "kind":item["rule"]["kind"],
                         **({"unit":item["rule"]["unit"]} if item["rule"]["kind"]=="decimal" else {}),
                         "changed":item["changed"], "snapshot":item["snapshot"],
                         "batch_changed":old_snapshot != item["snapshot"]})
            _event(db, key, "validated_projection", item["snapshot"], item["changed"])
    for source, changes in staged.items():
        copy = tables[source].model_copy(deep=True)
        for field, item, values in changes:
            for rec, value in zip(copy.records, values, strict=True):
                rec["data"][field] = value
            copy.fields[field] = copy.fields[field].model_copy(update={"type":item["rule"]["type"]})
        outputs[source] = copy
    return outputs, used, invalid
