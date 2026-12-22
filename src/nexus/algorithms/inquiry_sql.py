"""Read from an approved, bounded snapshot through its host's SELECT capability."""
import re

from .sql_checks import checked_select, quote


def quote_aliases(sql, tables, schema=None):
    from sqlglot import exp, parse_one
    from sqlglot.errors import SqlglotError
    try:
        original = checked_select(sql, "duckdb", tables, schema)
        tree = parse_one(sql, read="duckdb")
        names = {item.name.casefold() for item in tree.find_all(exp.TableAlias)}
        edits = set()
        for part in tree.find_all(exp.Identifier):
            if part.quoted or part.name.casefold() not in names:
                continue
            parent = part.parent
            if not ((isinstance(parent, exp.TableAlias) and part.arg_key == "this")
                    or (isinstance(parent, exp.Column) and part.arg_key == "table")):
                continue
            start, end = part.meta.get("start"), part.meta.get("end")
            if start is None or end is None or sql[start:end+1] != part.name:
                return None
            edits.add((start, end+1))
            part.set("quoted", True)
        if not edits:
            return None
        fixed = sql
        for start, end in sorted(edits, reverse=True):
            fixed = fixed[:start] + quote(fixed[start:end]) + fixed[end:]
        if (parse_one(fixed, read="duckdb") == tree
                and checked_select(fixed, "duckdb", tables, schema) == original):
            return fixed
    except (SqlglotError, ValueError, RecursionError):
        return None
    return None


def stable_display(text,description,proof):
    """Canonicalize only typed floating-point values *before* sealing and scoring.

    Parallel floating reductions can differ in their lowest bits. No
    tolerance is used by the verifier, which still requires exact text.
    Integer identifiers, strings, exact decimals and row order are unchanged.
    """
    import math
    if not text or not description or proof["shape"]["status"]!="ok":
        return text
    fields=[i for i,c in enumerate(description) if str(c[1]).upper() in {"DOUBLE","FLOAT","REAL"}]
    if not fields or [c[0] for c in description]!=proof["columns"]:
        return text
    rows=[r.split(" | ") for r in text.split("\n")]
    if len(rows)!=proof["rows"] or any(len(r)!=len(description) for r in rows):
        return text
    for row in rows:
        for i in fields:
            if row[i]:
                try:
                    val=float(row[i])
                except ValueError:
                    return text
                if math.isfinite(val) and not val.is_integer():
                    shown=format(val,".13g")
                    if abs(float(shown)-val)<1e-8 and not float(shown).is_integer():
                        row[i]=shown
    from hashlib import sha256
    proof["display"]={"float_significant_digits":13,"raw_sha256":sha256(text.encode()).hexdigest()}
    return "\n".join(" | ".join(r) for r in rows)


def ordered_output(sql):
    """Make result ties reproducible, preserving all explicit ordering keys.

    Never inject ranking into an unsorted slice or change a window frame,
    DISTINCT ON, SELECT * or a set operation. No projection is added.
    """
    from sqlglot import exp, parse_one
    tree=parse_one(sql,read="duckdb")
    if not isinstance(tree,exp.Select) or not 1<=len(tree.selects)<=32:
        return sql
    order=tree.args.get("order")
    distinct=tree.args.get("distinct")
    if (not order and (tree.args.get("limit") or tree.args.get("offset"))
            or distinct and distinct.args.get("on")
            or any(t.unalias().is_star for t in tree.selects)
            or order and any(x.this.sql(dialect="duckdb").upper()=="ALL" for x in order.expressions)):
        return sql
    if any(isinstance(n,exp.LimitOptions) and n.args.get("with_ties") for n in tree.walk()):
        return sql
    result=tree.order_by(*(str(n) for n in range(1,len(tree.selects)+1)),dialect="duckdb").sql(dialect="duckdb")
    return result if len(result)<=12000 else sql


class Read:
    """Apply the shared SQL policy before the original source reader and its row limit."""
    def __init__(self, db, *, question=None):
        self.db = db
        self.question = question

    def _registry(self, proof):
        from .coded_categories import Category, inspect, decide
        columns=self.db.catalog.get("clinical_cohort",{}).get("columns",{})
        if not (self.question and "histology_code" in columns and "histology" in columns
                and re.search(r"\bhistolog\w*",self.question,re.I)):
            return
        def count_row(probe):
            text, measurement=self.db.select(probe)
            if measurement["rows"]!=1 or measurement["shape"]["status"]!="ok":
                raise ValueError("category_unverified")
            return text.split(" | ")
        explicit=None
        if re.search(r"\b(?:ICD[ -]?O|morphology codes?|histolog\w*(?: types?)? codes?)\b",self.question,re.I):
            explicit="code"
        elif re.search(r"\b(?:names?|labels?|histological_type|display)\b",self.question,re.I):
            explicit="display"
        pair=Category("clinical_cohort","histology_code","histology")
        check=inspect(proof["sql"],self.db.catalog,pair,count_row)
        if check:
            proof["category_check"]=check
        issue=decide(check,explicit,prefer_lossless_code=True)
        if issue:
            proof["shape"]["status"]=issue

    def select(self, sql):
        from duckdb import ParserException
        checked_select(sql, "duckdb", self.db.catalog)
        if getattr(self.db,"nexus_ordered_output",False):
            sql=ordered_output(sql)
            checked_select(sql, "duckdb", self.db.catalog)
        try:
            text, proof = self.db.select(sql)
        except ParserException:
            revised = quote_aliases(sql, self.db.catalog)
            if not revised:
                raise
            text, proof = self.db.select(revised)
            proof["repair"] = "quoted_aliases"
        if getattr(self.db,"nexus_float_display",False):
            text=stable_display(text,self.db.db.description,proof)
        if proof["shape"]["status"]=="ok" and self.question:
            self._registry(proof)
        return (text if proof["shape"]["status"] == "ok" else ""), proof
