"""Source-only fact layer for the bounded query engine.

Views are installed for a whole schema, before the question is given to the
planner. No route uses a task, question, answer, past performance or trial.
Only trusted code can supply a view definition. Queries see a reduced catalog
when a relation family is bound, but the original local connection is retained.
"""
from __future__ import annotations

from hashlib import sha256
from .sql_checks import quote, require


class Facts:
    def __init__(self, db, sources):
        require(db.execute("SELECT current_setting('enable_external_access'),"
                           " current_setting('lock_configuration')").fetchone() == (False, True),
                "source_session_not_locked")
        self.db = db
        self.inputs = sources
        self.tables = {}
        self.lineage = {}
        self.hidden = set()
        self.constraints = []

    def matches(self, **roles):
        return all(name in self.inputs and set(columns.split()) <= self.inputs[name]["columns"].keys()
                   for name, columns in roles.items())

    def distinct(self, table, key):
        """Measure a declared one-side role on this snapshot, including null keys."""
        require(table in self.inputs or table in self.tables, "unknown_role")
        spec = self.tables.get(table) or self.inputs[table]
        require(key in spec["columns"], "unknown_key")
        expr=quote(key)
        if spec["columns"][key] in ("VARCHAR","TEXT"):
            expr=f"nullif(trim({expr}),'')"
        n, distinct = self.db.execute(f"SELECT count(*),count(DISTINCT {expr}) FROM {quote(table)}").fetchone()
        self.constraints.append(dict(table=table,key=key,rows=n,distinct=distinct))
        return n == distinct and n > 0

    def references(self, child, fk, parent, pk):
        """Only admit complete many-to-one links declared by the adapter."""
        require(self.matches(**{child: fk, parent: pk}), "missing_reference")
        if not self.distinct(parent,pk):
            return False
        n,missing=self.db.execute(
            f"SELECT count(*),count(*) FILTER(WHERE p.{quote(pk)} IS NULL) "
            f"FROM {quote(child)} c LEFT JOIN {quote(parent)} p ON c.{quote(fk)}=p.{quote(pk)}"
        ).fetchone()
        self.constraints.append(dict(child=child,fk=fk,parent=parent,pk=pk,rows=n,missing=missing))
        return n>0 and missing==0

    def add(self, name, parents, description, sql, *, materialize=False):
        require(all(p in self.inputs or p in self.tables for p in parents), "unknown_dependency")
        require(name.casefold() not in {x.casefold() for x in (*self.tables,*self.inputs)}, "fact_name_collision")
        sql = sql.strip()
        self.db.execute(f"CREATE TEMP {'TABLE' if materialize else 'VIEW'} {quote(name)} AS {sql}")
        cols = self.db.execute(f"DESCRIBE {quote(name)}").fetchall()
        require(len(cols) == len({v[0].casefold() for v in cols}) and cols, "ambiguous_fact_projection")
        self.tables[name] = dict(columns={x[0]:x[1] for x in cols},description=description)
        self.lineage[name] = dict(tables=list(parents), sql_sha256=sha256(sql.encode()).hexdigest(),
                                  storage="private_table" if materialize else "private_view")

    def replace(self, *parents):
        require(self.tables and all(t in self.inputs for t in parents), "bad_fact_binding")
        self.hidden.update(parents)

    def observations(self, name, parents, description, schema, records, *, transform):
        """Expose a typed local extractor, without evaluating values as SQL.

        Column types and transformer names come from the trusted adapter.
        Only bind instances with an unambiguous schema and source path.
        """
        import json
        columns = list(schema)
        allowed = {"VARCHAR", "DATE", "INTEGER", "BOOLEAN", "DECIMAL(20,4)", "DECIMAL(30,8)"}
        require(transform and schema and all(kind in allowed for kind in schema.values()), "invalid_extraction")
        require(len(set(c.casefold() for c in columns)) == len(columns), "ambiguous_fact_projection")
        rows = []
        for item in records:
            require(set(item) == set(columns) and len(rows) < 200000, "invalid_observation")
            rows.append([item[col] for col in columns])
        if not rows:
            return
        empty = ",".join(f"NULL::{kind} AS {quote(c)}" for c,kind in schema.items())
        self.add(name, parents, description, "SELECT " + empty + " WHERE false", materialize=True)
        # Data never become SQL text or a prompt. The temporary result is private
        # to this connection. A sorted digest makes source read order immaterial.
        projection = ",".join(f"unnest(?::{kind}[])" for kind in schema.values())
        for i in range(0, len(rows), 5000):
            self.db.execute(f"INSERT INTO {quote(name)} SELECT {projection}",
                            [list(values) for values in zip(*rows[i:i+5000], strict=True)])
        hashes = sorted(sha256(json.dumps(row, default=str, separators=(",",":")).encode()).digest() for row in rows)
        self.lineage[name].update(transform=transform, rows=len(rows),
                                  observations_sha256=sha256(b"".join(hashes)).hexdigest())

    def finish(self, proof):
        visible={k:v for k,v in self.inputs.items() if k not in self.hidden}
        visible.update(self.tables)
        if self.constraints or self.tables:
            proof["views"].update(self.lineage)
            proof["exclusions"] = sorted(set(proof.get("exclusions",[])) | self.hidden)
            proof["library"]["fact_constraints"] = list(self.constraints)
            proof["library"]["fact_relations"] = sorted(self.tables)
        return visible


def compile_facts(db, sources, proof):
    """Enable curated adapters only on a caller-approved, documented source family."""
    from . import fact_activity, fact_commerce, fact_measures, work_facts, periodic_investment
    f = Facts(db, sources)
    for adapter in (fact_commerce.books, fact_commerce.music, fact_commerce.directory,
                    fact_commerce.community, fact_measures.market, fact_measures.observations,
                    fact_activity.packages, fact_activity.repositories, fact_activity.operations, work_facts.install,
                    periodic_investment.install):
        adapter(f)
    return f.finish(proof)
