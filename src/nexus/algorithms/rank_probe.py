"""Measure the ambiguity of picking one actor when activity is sparse.

Runs only a second bounded read over the same allowed relations. It never
exports actor IDs or values. The winning metric and source scope are the
model's, not chosen by the probe.
"""
from __future__ import annotations
import re
from threading import Timer

from sqlglot import exp,parse_one
from sqlglot.errors import SqlglotError
from .sql_checks import checked_select


def projection(sql):
    tree=parse_one(sql, read="duckdb")
    if not isinstance(tree,exp.Select) or any(tree.args.get(k) for k in
            ("group","qualify","offset","distinct","having")):
        return
    limit=tree.args.get("limit")
    order=tree.args.get("order")
    if not (order and order.expressions and limit and isinstance(limit.expression,exp.Literal)
            and str(limit.expression.this)=="1"):
        return
    first=order.expressions[0]
    expr=first.this
    if isinstance(expr,exp.Column) and not expr.table:
        aliases=[c for c in tree.selects if c.alias==expr.name]
        if len(aliases)==1:
            expr=aliases[0].this
    if not isinstance(expr,(exp.Column,exp.Coalesce)):
        return
    for term in order.expressions[1:]:
        tail=term.this
        if isinstance(tail,exp.Literal) and not tail.is_string and tail.this.isdigit():
            i=int(tail.this)-1
            if not (0<=i<len(tree.selects)):
                return
            tail=tree.selects[i].unalias()
        if not isinstance(tail,exp.Column) or not re.search(r"(?:^|_)(?:name|id|key|code)$|编号|姓名",tail.name,re.I):
            return
    if not any(re.search(r"count|number|total|times|transfer|sent|handoff|outgoing|次数|转出",c.name,re.I)
               for c in expr.find_all(exp.Column)):
        return
    metric=expr.copy()
    tree.set("order",None)
    tree.set("limit",None)
    tree.set("expressions",[exp.alias_(metric,"nx_measure")])
    pick="MAX" if first.args.get("desc") else "MIN"
    sub=tree.sql(dialect="duckdb")
    return (f"WITH nx_rank_sample AS ({sub}), nx_peaks AS (SELECT {pick}(nx_measure) p,"
            f" {pick}(nx_measure) FILTER(WHERE nx_measure>0) q FROM nx_rank_sample) "
            "SELECT count_if(nx_measure=p)>1,coalesce(bool_or(p=0),false),count_if(nx_measure=q)=1 "
            "FROM nx_rank_sample CROSS JOIN nx_peaks")


def audit(db,schema,sql):
    import duckdb
    try:
        query=projection(sql)
        if query is None:
            return None
        checked_select(query,"duckdb",schema)
        guard=Timer(2,db.interrupt)
        guard.daemon=True
        guard.start()
        try:
            tied,zero,observed_one=db.execute(query).fetchone()
        finally:
            guard.cancel()
            guard.join()
        if not tied:
            return None
        return {"first_metric_tied":True,"leading_value_is_zero":bool(zero),
                "unique_positive_extreme":bool(observed_one)}
    except (ValueError,KeyError,TypeError,SqlglotError,duckdb.Error,RecursionError):
        return None
