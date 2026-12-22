"""Track the scale of ratios of *counts*. Never infer it from a numeric result.

For example 0.4 could be a small percentage or a fraction. Only report a
scale error if the SQL proves where both counts and the multiplier come
from, and the user asked for one explicit unit. Arbitrary stored metrics,
filters containing %, percentage point changes, and multiple units are out
of scope. The caller can ask for a corrected plan; it must not rescale data.
"""
from dataclasses import dataclass
from fractions import Fraction
import re

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope


def requested(text):
    if re.search(r"百分点|增长|涨幅|降幅|变化率|百分位|折扣|换算|"
                 r"\b(?:percentiles?|growth|change|increase|discount|decrease|percentage points?)\b",text,re.I):
        return
    percent=bool(re.search(r"百分比|百分数|百分率|百分之几|\bpercentage(?:s)?\b|"
                           r"\b(?:as (?:a )?|what )percent\b",text,re.I))
    if re.search(r"(?:不(?:要|用|显示)|勿|不要用|不按|无需|不要转成).{0,4}百分|"
                 r"\b(?:not|no|never|without|rather than|instead of)\s+(?:a\s+)?percent",text,re.I):
        return
    fraction=bool(re.search(r"(?:0|零)\s*(?:到|至|[-~–～]|to)\s*(?:1|一)(?!\d)|"
                            r"(?:小数|分数)形式|\b(?:as (?:a )?(?:fraction|proportion)|fraction of)\b",text,re.I))
    if percent!=fraction:
        return "percentage" if percent else "fraction"


HINTS={
    "percentage": "For a reported percentage of records, use the 0 to 100 scale. When using counts, "
                  "divide the qualifying count by the eligible count and multiply by 100 exactly once. "
                  "Do not introduce a new column if only names are requested.",
    "fraction": "For a requested fractional share of records, report the 0 to 1 ratio of qualifying "
                "count to eligible count. Do not multiply the ratio by 100.",
}


@dataclass(frozen=True)
class Quantity:
    kind: str
    scale: Fraction=Fraction(1)


def _literal(node):
    if isinstance(node,exp.Literal) and node.is_number and re.fullmatch(r"\d{1,7}(?:\.\d{1,10})?",node.this):
        return Fraction(node.this)


def _indicator(node):
    node=node.unnest()
    if isinstance(node,exp.Case):
        values=[b.args.get("true") for b in node.args.get("ifs",[])]+[node.args.get("default")]
    elif isinstance(node,exp.If):
        values=[node.args.get("true"),node.args.get("false")]
    else:
        return False
    return all(_literal(v) in (0,1) for v in values) and {_literal(v) for v in values}=={0,1}


def _quantity(node,sources):
    node=node.unnest()
    if isinstance(node,exp.Column):
        if node.table:
            return sources.get(node.table.casefold(),{}).get(node.name.casefold())
        if len(sources)==1:
            return next(iter(sources.values())).get(node.name.casefold())
        return
    if isinstance(node,(exp.Count,exp.CountIf)):
        return Quantity("count")
    if isinstance(node,(exp.Alias,exp.Round,exp.Nullif,exp.Window,exp.Filter)):
        return _quantity(node.this,sources)
    if isinstance(node,exp.Cast) and node.to.this in exp.DataType.NUMERIC_TYPES:
        return _quantity(node.this,sources)
    if isinstance(node,exp.Coalesce) and all(_literal(n)==0 for n in node.expressions):
        return _quantity(node.this,sources)
    if isinstance(node,(exp.Sum,exp.Avg)):
        if _indicator(node.this):
            return Quantity("count" if isinstance(node,exp.Sum) else "share")
        q=_quantity(node.this,sources)
        if q and (q.kind=="share" or (q.kind=="count" and isinstance(node,exp.Sum))):
            return q
    v=_literal(node)
    if v is not None and v>0:
        return Quantity("factor",v)
    if not isinstance(node,(exp.Mul,exp.Div)):
        return
    a,b=_quantity(node.this,sources),_quantity(node.expression,sources)
    if a and b:
        if isinstance(node,exp.Mul):
            if a.kind=="factor":
                return Quantity(b.kind,a.scale*b.scale)
            if b.kind=="factor":
                return Quantity(a.kind,a.scale*b.scale)
        elif b.kind=="factor":
            return Quantity(a.kind,a.scale/b.scale)
        elif a.kind==b.kind=="count":
            return Quantity("share",a.scale/b.scale)


def conflict(tree,unit):
    """Only the final projection matters. No guard on an intermediate ranking/filter."""
    if not isinstance(tree,exp.Select) or unit not in HINTS:
        return False
    known={}
    for scope in traverse_scope(tree):
        node=scope.expression
        if not isinstance(node,exp.Select):
            continue
        sources={alias.casefold():known.get(id(ref),{}) for alias,(_,ref) in scope.selected_sources.items()}
        out=[_quantity(term,sources) for term in node.selects]
        if node is tree:
            shares=[q.scale for q in out if q and q.kind=="share"]
            return (len(shares)==1 and (unit=="percentage" and shares[0]==1 or
                    unit=="fraction" and shares[0]==100))
        names=[str(scope.outer_columns[i] if i<len(scope.outer_columns) else col.alias_or_name).casefold()
               for i,col in enumerate(node.selects)]
        if not any(isinstance(col.unalias(),exp.Star) or col.is_star for col in node.selects):
            known[id(scope)]={k:v for k,v in zip(names,out,strict=True) if k and v and names.count(k)==1}
    return False
