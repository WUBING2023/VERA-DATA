"""Registered-connector SDK for a fully authorized, already projected snapshot.

Only trusted host code supplies the session, table list and source documentation.
Use the workspace interface instead for raw files, consent, ACLs and delivery.
"""
import json

from .local_sql import _run, guarded, validate_join_scope
from ..algorithms import inquiry
from ..algorithms.sql_checks import quote, require


def _manifest(catalog, notice):
    """Project approved field labels and confirmed compound key roles from a workspace-style manifest.

    Identical names, similar values and request text do not create a key.
    The host owns key verification. This declaration can only veto a plan.
    """
    if not isinstance(notice, str) or not notice.lstrip().startswith("{"):
        return {}, [], {}
    try:
        records = json.loads(notice)
    except (ValueError, RecursionError):
        return {}, [], {}   # Free-form documentation is still a supported input.
    if not isinstance(records, dict) or not any(
            isinstance(v, dict) and "declared_namespaces" in v and "verified_keys" in v
            for v in records.values()):
        return {}, [], {}
    require(records.keys() == catalog.keys(), "identity_manifest_mismatch")
    roles, primary, series_labels = {}, {}, {}
    for name, record in records.items():
        columns = catalog[name]["columns"]
        require(isinstance(record, dict), "identity_manifest_mismatch")
        keys = record.get("verified_keys")
        labels = record.get("declared_namespaces")
        require(isinstance(keys, list) and all(isinstance(c, str) and c in columns for c in keys)
                and len(keys) == len(set(keys)) and isinstance(labels, dict)
                and all(c in columns and isinstance(v, str) and v.strip() for c, v in labels.items()),
                "identity_manifest_mismatch")
        names = record.get("business_labels", {})
        require(isinstance(names, dict) and all(col in columns and isinstance(label, str)
                                               for col, label in names.items()), "identity_manifest_mismatch")
        series_labels[name] = names
        roles[name] = labels
        if len(keys) >= 2 and all(k in labels for k in keys):
            primary[name] = keys

    obligations, active, seen = [], set(), set()
    for parent, keys in primary.items():
        namespaces = [roles[parent][k] for k in keys]
        if len(set(namespaces)) != len(keys):
            continue  # Repeated roles (e.g. origin and destination) do not identify one path.
        for detail, fields in roles.items():
            if parent == detail or not set(namespaces).issubset(fields.values()):
                continue
            if any(list(fields.values()).count(role) != 1 for role in namespaces):
                continue
            foreign = {v: k for k, v in fields.items()}
            # Two hosts can declare the same one-to-one relationship in
            # different orders. Deduplicate only identical column pairings.
            signature = frozenset(frozenset(((parent, k), (detail, foreign[roles[parent][k]]))) for k in keys)
            if signature in seen:
                continue
            seen.add(signature)
            obligations.append({parent: keys, detail: [foreign[v] for v in namespaces]})
            active.update(namespaces)
    required = {name: {c: role for c, role in mapping.items() if role in active}
                for name, mapping in roles.items()}
    return required, obligations, series_labels


class _Projection:
    """One caller-owned source session. No file handles, connection strings or external SQL."""

    def __init__(self, db, relations, notes, *, seconds, max_rows, max_chars):
        require(type(seconds) is int and 1 <= seconds <= 38, "invalid_read_timeout")
        require(type(max_rows) is int and 1 <= max_rows <= 10000 and
                type(max_chars) is int and 1 <= max_chars <= 4*1024**2, "invalid_output_limit")
        self.seconds = seconds
        self.max_rows, self.max_chars = max_rows, max_chars
        self.db = db
        require(db.execute("SELECT current_setting('enable_external_access'),"
                           "current_setting('python_enable_replacements'),"
                           "current_setting('lock_configuration')").fetchone() == (False, False, True),
                "source_session_not_locked")
        require(isinstance(relations, dict) and 0 < len(relations) <= 128, "invalid_projection")
        if notes is None:
            notes = {}
        require(isinstance(notes,dict) and notes.keys() <= relations.keys() and
                all(isinstance(v,str) and len(v)<=1024 for v in notes.values()), "unapproved_table_note")
        self.key_roles, self.scope_contracts = {}, []
        self.catalog = {}
        self.names = set()
        for name, approved in relations.items():
            require(isinstance(name, str) and name and name.casefold() not in self.names
                    and isinstance(approved, (tuple, list)) and approved, "invalid_projection")
            # No SELECT * over a wider relation than the caller approved. Changes
            # to either the columns or their order need a new snapshot contract.
            columns = {row[0]: row[1] for row in db.execute("DESCRIBE " + quote(name)).fetchall()}
            require(list(columns) == list(approved), "projection_mismatch")
            self.catalog[name] = {"columns": columns}
            if notes.get(name):
                self.catalog[name]["description"] = notes[name]
            self.names.add(name.casefold())

    def select(self, sql):
        statement, sources = guarded(self.db, sql, self.catalog, documented_lists=True)
        if self.scope_contracts:
            reading = {t.casefold() for t in sources}
            if any(all(t.casefold() in reading for t in pair) for pair in self.scope_contracts):
                validate_join_scope(statement, self.key_roles, membership=self.scope_contracts)
        columns, rows = _run(self.db, statement, seconds=self.seconds)
        text = "\n".join(" | ".join("" if v is None else str(v) for v in r) for r in rows).strip()
        status = "no_rows" if not rows else "ok" if text else "blank_result"
        if len(rows)>self.max_rows or len(text)>self.max_chars:
            status = "result_truncated"
            text = ""
        shape = dict(status=status, rows="zero" if not rows else "one" if len(rows) == 1 else "multiple",
                     column_count=len(columns))
        return text, dict(sql=statement, sources=sources, columns=columns, rows=len(rows), shape=shape)


def answer(db, relations, question, ask, *, description, guidance="", attempts=4,
           notes=None, seconds=6, max_rows=10000, max_chars=4*1024**2):
    """Answer from a fresh private_session. Return text, audit steps and local lineage.

    relations is an exact {table: [column, ...]} manifest of approved projections.
    The connector must authorize the source family and any disclosure to ask
    (schema, question, documentation, measured metadata and plan feedback).
    Optional table notes must be approved for the corresponding relation.
    Choose the read deadline and output limits before starting the session.
    Never publishes, silently broadens a projection or connects to external storage.
    """
    reader = _Projection(db, relations, notes, seconds=seconds, max_rows=max_rows, max_chars=max_chars)
    from .local_sql import bound
    from ..algorithms import explicit_categories
    require(isinstance(question, str) and question.strip() and callable(ask), "invalid_inquiry")
    reader.key_roles, reader.scope_contracts, reader.series_labels = _manifest(reader.catalog, description)
    if explicit_categories.eligible(question) and isinstance(description, str) and description.lstrip().startswith("{"):
        # Only a structured, host-declared projection can supply field roles.
        # Treat all local values as data. Never send any unrequested category.
        with bound(db, min(seconds, 2)):
            reader.categories = explicit_categories.registered(db, reader.catalog, question, description)
    return inquiry.analyze(reader, question, ask, description=description, guidance=guidance, attempts=attempts)
