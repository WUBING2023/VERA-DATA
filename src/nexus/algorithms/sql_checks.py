"""Read query checks shared by isolated benchmark and local projection readers."""
import re


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def checked_select(text, dialect, tables, schema=None, *, frozen_sqlite=False):
    """Allow only physical input relations and local CTEs. Also enforce engine read-only mode."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.optimizer.scope import traverse_scope
    require(isinstance(text, str) and 0 < len(text) <= 24000, "query_size")
    parsed = [n for n in sqlglot.parse(text, read=dialect) if n is not None]
    require(len(parsed) == 1 and isinstance(parsed[0], exp.Query), "one_select_required")
    tree = parsed[0]
    require(sum(1 for _ in tree.walk()) < 4000, "query_complexity")
    require(not any(node.key in {"update", "delete", "drop", "command", "alter", "create", "insert",
                                 "transaction", "into", "copy", "pragma", "attach", "execute",
                                 "install", "load", "export", "lock", "merge", "use", "set", "grant"}
                    for node in tree.walk()), "statement_denied")
    if frozen_sqlite:
        require(dialect == "sqlite", "expected_sqlite")
        # SQLite accepts WITH without the optional RECURSIVE keyword. SQLGlot
        # needs that flag to recognize the local self-reference in its scope tree.
        # Only the audit AST changes. The scorer gets the byte-exact archived SQL.
        for clause in tree.find_all(exp.With):
            if any(any(t.name.casefold() == c.alias.casefold() and not t.db
                       for t in c.find_all(exp.Table)) for c in clause.expressions):
                clause.set("recursive", True)
    else:
        require(not any(x.args.get("recursive") for x in tree.find_all(exp.With)), "recursion_denied")
    for fn in tree.find_all(exp.Func):
        name = (fn.name if isinstance(fn, exp.Anonymous) else fn.sql_name()).lower()
        require(not re.search(r"^(?:sqlite_|duckdb_|read_|write_|http|pragma_|fts_|shell|current_setting|"
                              r"getenv|setseed|random|uuid|query|load_extension|glob|nextval|currval|"
                              r"parquet_|file_|url_|pg_|system|eval|repeat|zeroblob|randomblob)", name)
                and not name.endswith("_scan"), "function_denied")
    available = {v.casefold() for v in tables}
    referenced = set()
    for t in tree.find_all(exp.Table):
        require(isinstance(t.this, exp.Identifier) and not t.catalog and not t.args.get("pivots"),
                "table_function_or_catalog_denied")
        require(not t.db or (schema is not None and t.db.casefold() == schema.casefold()), "schema_denied")
    for scope in traverse_scope(tree):
        for _, table in scope.selected_sources.values():
            if isinstance(table, exp.Table):
                require(table.name.casefold() in available, "unknown_table")
                referenced.add(table.name)
    require(bool(referenced), "no_input_relation")
    return sorted(referenced)


def quote(name):
    return '"' + name.replace('"', '""') + '"'
