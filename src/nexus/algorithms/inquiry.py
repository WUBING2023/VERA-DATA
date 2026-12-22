"""Grounded inquiry over a single authorized snapshot.

Ordinary workspaces keep their existing projection, purpose, join and export
checks. A trusted connector can instead supply its own approved, documented
relations and bounded SELECT capability. Neither path accepts a routing label.
"""
import json

from . import analyst, attribution, evidence, probe_feedback, rank_probe, temporal_series
from .inquiry_sql import Read
from .sql_checks import require


def prepare_catalog(connection, catalog, description="", *, documented=False):
    """Prepare observed roles, reserving source-family semantics for trusted adapters."""
    require(connection.execute("SELECT current_setting('enable_external_access'),"
                               "current_setting('lock_configuration')").fetchone() == (False, True),
            "source_session_not_locked")
    if documented:
        temporal_series.register(connection)
    observed, proof = evidence.prepare_relations(connection, catalog, description, roles=documented)
    if documented:
        from .fact_catalog import compile_facts
        proof.update(library={"annual_series": "nx_ema_peak", "float_display": "13 significant digits for fractions",
                              "order": "requested order then projected values", "profile": "source-facts-v2"},
                     engine="analyst.plan_and_read")
        observed = compile_facts(connection, observed, proof)
    return observed, proof


def prepare(db, description, guidance=""):
    """Prepare a fresh documented host reader. Also used for independent verification."""
    require(isinstance(description, str) and isinstance(guidance, str)
            and (description.strip() or guidance.strip()), "source_documentation_required")
    definitions = guidance if description in guidance else description + "\n" + guidance
    catalog, proof = prepare_catalog(db.db, db.catalog, definitions, documented=True)
    db.nexus_float_display = True
    db.nexus_ordered_output = True
    db.catalog = catalog
    db.names = {t.casefold() for t in catalog}
    proof["observed_catalog"] = catalog
    return definitions, proof


def ground(connection, catalog, request, documentation):
    terms = probe_feedback.literal_sources(connection, catalog, request)
    documentation += probe_feedback.literal_guide(request, terms)
    tested = attribution.purchase_terms(connection, catalog, request)
    documentation += attribution.purchase_guide(request, tested)
    return documentation, terms, tested


def plan(connection, question, catalog, documentation, reader, ask, *, audit=True, **options):
    """Same planner, probe feedback and rank checks, with host-specific read guards."""
    return analyst.plan_and_read(
        question, catalog, documentation, reader, ask, audit=audit,
        audit_rank=(lambda sql: rank_probe.audit(connection, catalog, sql)) if audit else None,
        diagnose=lambda sql: probe_feedback.explain_empty(connection, catalog, question, sql),
        **options)


def analyze(db, question, ask, *, description, guidance="", attempts=4):
    """Return local answer, decisions and source evidence. No publication or credential lookup.

    The connector owns a fresh locked DuckDB session (.db), approved metadata
    (.catalog), and .select(sql) returning bounded text and shape proof. It owns
    authorization of both the snapshot and the metadata sent to ask(messages).
    The callback returns (JSON text, finish reason, opaque receipt id).
    """
    require(isinstance(question, str) and question.strip() and callable(ask), "invalid_inquiry")
    require(type(attempts) is int and 1 <= attempts <= 4, "invalid_query_budget")
    require(callable(getattr(db, "select", None)) and getattr(db, "catalog", None),
            "bounded_snapshot_required")
    definitions, proof = prepare(db, description, guidance)
    catalog = db.catalog
    definitions, terms, tested = ground(db.db, catalog, question, definitions)
    helpers = {name for name, in db.db.execute(
        "SELECT DISTINCT function_name FROM duckdb_functions() "
        "WHERE function_name IN ('chi_square_tail', 'link_key')").fetchall()}
    rules = ("The local renderer joins columns with ' | ' and rows by newline. Implement any specific "
             "format in SQL. ")
    if "link_key" in helpers:
        rules += "link_key(x) removes surrounding space and leading #. "
    if "chi_square_tail" in helpers:
        rules += "chi_square_tail(stat, degrees) returns the upper tail. "
    rules += ("Use dates from the task, not now. "
             "A minimum number of decimal places is a lower bound on precision: preserve full numeric "
             "precision unless the output requires an exact string format. "
             "When asked to identify multiple entities, include identifiers for all of them, including "
             "a nested item and its containing entity. For a technical artifact use its readable label or "
             "path alongside its ID. An explicit return-only constraint always takes priority. "
             "For per-entity rankings never let multiple evidence links consume multiple ranks.")
    if temporal_series.requested(question):
        rules += " " + temporal_series.HELP

    def count_probe(sql):
        value, meta = Read(db).select(sql)
        require(meta["shape"]["status"] == "ok" and meta["rows"] == 1 and value.isdigit(), "invalid_filter_count")
        return int(value)

    options = {}
    if "nx_ema_peak" in rules and getattr(db, "series_labels", None):
        options["series_labels"] = db.series_labels
    contracts = getattr(db, "scope_contracts", ())
    if contracts:
        proof["scoped_identifiers"] = contracts
        details = json.dumps(contracts, ensure_ascii=False) if len(contracts) <= 32 else ""
        if not details or len(details.encode("utf8")) > 4096:
            details = "Match each verified key to every corresponding namespace in the authorized manifest."
        rules += ("\nThese identifier components correspond in order. When relating these tables, "
                  "carry every component through DISTINCT, grouping and intermediate projections. "
                  "Join all key parts with direct equalities. Count qualifying entities once per "
                  "complete tuple, never by a local identifier alone. Prefer grouped key sets "
                  "and explicit JOIN or LEFT JOIN over correlated subqueries. "
                  + details)
    categories = getattr(db, "categories", ())
    if categories:
        from .explicit_categories import GUIDE
        proof["requested_codes"] = [dict(item.facts(), role=item.role) for item in categories]
        rules += "\n" + GUIDE + " " + json.dumps(proof["requested_codes"], ensure_ascii=False)
        options.update(categories=categories, typed_search=False)
    answer, steps = plan(db.db, question, catalog, definitions, Read(db, question=question).select, ask,
                         count_probe=count_probe, attempts=attempts, rules=rules, term_inventory=tested, **options)
    if terms:
        steps[0]["request_terms"] = terms
    if tested:
        steps[0]["purchase_terms"] = tested
    return answer or "", steps, proof
