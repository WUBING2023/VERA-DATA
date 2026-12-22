"""Plan checks grounded in declared record roles, not database or question names.

Only trusted adapters declare which observed view represents a source row
and which visible symbol identifies a quoted instrument. Never turn an
internal key, a generic ID, or arbitrary free text into a public identifier.
"""
from __future__ import annotations
from dataclasses import dataclass
import re

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope

from . import share_units


def public_quote(labels,columns):
    """Only user-authorized, explicitly public trading symbols qualify."""
    def one(words):
        matches=[col for col,title in labels.items()
                 if col in columns and isinstance(title,str) and title.strip().casefold() in words]
        return matches[0] if len(matches)==1 else None
    symbol=one({"公开交易代码","公开行情代码","public ticker","public trading symbol","public market symbol"})
    name=one({"指数名称","基金名称","证券名称","资产名称","instrument name","index name","fund name","security name"})
    if symbol and name:
        return dict(symbol=symbol,caption=name,price=one(
            {"收盘价","复权收盘价","closing price","adjusted close"}))


def measured_totals(labels,columns):
    """Recognize a declared numerator/denominator, never ratings from row counts."""
    sums=[k for k,v in labels.items() if k in columns and v in {"评分总和","评分合计","观测值合计","测量值合计"}]
    counts=[k for k,v in labels.items() if k in columns and v in {"有效评分数","有效观测数","有效测量数"}]
    if len(sums)==len(counts)==1:
        scope={"有效评分数":{"评分总和","评分合计"},"有效观测数":{"观测值合计"},"有效测量数":{"测量值合计"}}
        if labels[sums[0]] in scope[labels[counts[0]]]:
            return sums[0],counts[0]


def _pool(text,catalog):
    if not re.search(r"\b(?:average|mean)\b|平均|均值",text):
        return
    if re.search(r"\b(?:each|unweighted|per[- ]\w+|equal(?:ly)?|average of (?:averages|means)|"
                 r"weighted by|weighting|median|compare|separately)\b|等权|各自|每个|每家|逐个|逐家|先按|均值的均值|平均的平均|比较",text):
        return
    entries=[(t,*m["pooled_measure"]) for t,m in catalog.items() if m.get("pooled_measure")]
    if len(entries)!=1:
        return
    table,num,den=entries[0]
    meta=catalog[table]
    if meta.get("default_observation")=="rating" and re.search(r"\b(?:ratings?|scores?)\b|评分",text):
        return table,num,den
    # Ordinary workspaces do not inherit a default from a reference adapter.
    if re.search(r"每(?:条|次|笔|份)(?:有效)?(?:评分|测量|观测)|合并(?:全部|所有)?(?:有效)?(?:评分|测量|观测)|"
                 r"按有效(?:评分|观测|测量)数加权|\bpooled\b",text):
        return table,num,den


def _group_means(tree,sql,measure):
    from .probe_feedback import measure_warnings
    table,num,den=measure
    if not tree.find(exp.Avg) or table.casefold() not in _in_use(tree):
        return False
    if "average_of_averages" in measure_warnings(sql):
        return True
    # A per-group sum/count expression may also be projected under a CTE alias.
    ratios=set()
    for scope in traverse_scope(tree):
        for col in scope.expression.selects:
            for div in col.find_all(exp.Div):
                if (num.casefold() in {x.name.casefold() for x in div.this.find_all(exp.Column)}
                        and den.casefold() in {x.name.casefold() for x in div.expression.find_all(exp.Column)}):
                    if div.find_ancestor(exp.Avg):
                        return True
                    if col.alias:
                        ratios.add(col.alias.casefold())
            if any(c.name.casefold() in ratios for avg in col.find_all(exp.Avg) for c in avg.find_all(exp.Column)):
                return True
    return False


def _direct_outputs(tree,table):
    """Trace direct columns over aliases and CTEs, excluding unused branches.

    An identifier used for sorting, buried in an aggregate, or replaced
    with a literal is not evidence of the identity of a returned row.
    """
    seen={}
    for scope in traverse_scope(tree):
        stmt=scope.expression
        if not isinstance(stmt,exp.Select):
            return set()
        sources={}
        for alias,(_,source) in scope.selected_sources.items():
            if isinstance(source,exp.Table):
                sources[alias.casefold()]=None if source.name.casefold()==table.casefold() else {}
            else:
                sources[alias.casefold()]=seen.get(id(source),{})
        names={}
        for term in stmt.selects:
            col=(term.this if isinstance(term,exp.Alias) else term).unnest()
            if not isinstance(col,exp.Column) or col.is_star:
                continue
            key=col.table.casefold() if col.table else next(iter(sources)) if len(sources)==1 else ""
            origin=sources.get(key,{})
            raw=col.name.casefold() if origin is None else origin.get(col.name.casefold())
            if raw:
                names[term.alias_or_name.casefold()]=raw
        seen[id(scope)]=names
    return set(names.values()) if seen else set()


def _in_use(tree):
    joined={}
    for scope in traverse_scope(tree):
        used=set()
        for _,source in scope.selected_sources.values():
            if isinstance(source,exp.Table):
                used.add(source.name.casefold())
            else:
                used.update(joined.get(id(source),()))
        branches=getattr(scope,"set_operation_scopes",None) or getattr(scope,"union_scopes",())
        if branches:
            used.update(set.intersection(*(joined.get(id(branch),set()) for branch in branches)))
        joined[id(scope)]=used
    return used if joined else set()


def _named(request,raw):
    # A table explicitly designated as the origin is different from
    # passing mention of a term that also happens to be its name.
    name=re.escape(raw)
    return bool(re.search(r'(?<!\w)[`"\[]?'+name+r'[`"\]]?\s*(?:table\b|表(?:中|里|内|的|上|$))'
                          r'|\btable\s+[`"\[]?'+name+r'(?!\w)',request,re.I))


DIAGNOSTICS={
    "expected_percentage":share_units.HINTS["percentage"],
    "expected_fraction":share_units.HINTS["fraction"],
    "wrong_record_origin":"Use the declared record source for the requested entity, not the example owner "
                         "of a shared object. Include the occurrence relation in the answer's row path.",
    "missing_public_symbol":"An instrument name is not a unique identity. Return the original public trading "
                            "symbol as a direct column through each projection alongside requested attributes.",
    "single_vintage":"A common start-month equality drops instruments first seen later. Select the earliest "
                     "eligible observation separately for each instrument on or after the requested start.",
    "not_equal_cash":"With a fixed cash budget each month, accumulate reciprocal purchase prices. "
                     "Terminal value equals accumulated units times the final close, not count times final close.",
    "mean_of_groups":"A mean of local means weights groups rather than observations. "
                     "Divide the combined sum by the combined number of measured observations. "
                     "If the requested filter restricts events, use those events directly.",
}


@dataclass(frozen=True)
class Checks:
    source: str|None=None
    quote: str|None=None
    symbol: str|None=None
    since: str|None=None
    equal_cash: bool=False
    pooled: tuple|None=None
    share_unit: str|None=None

    def rules(self):
        notes=[]
        if self.share_unit:
            notes.append(share_units.HINTS[self.share_unit])
        if self.source:
            notes.append(f"Use {self.source} as the record source explicitly named by the user. A sample "
                         "location for the same object is not proof of its actual occurrence.")
        if self.symbol:
            notes.append(f"In this public listing use {self.quote}.{self.symbol} to identify the returned "
                         "instruments. Keep that column in the result. Display names can be shared.")
        if self.since:
            notes.append(f"All observed instruments are in scope. The start bounds {self.since} from below. "
                         "Use each instrument's first available eligible period, not a common inception cohort.")
        if self.equal_cash:
            notes.append("Equal cash purchases accumulate units as SUM(1.0 / purchase_price) over one "
                         "purchase per month. Total return is accumulated units times terminal close, "
                         "divided by number of purchases, minus one.")
        if self.pooled:
            table,num,den=self.pooled
            notes.append(f"Combine measured observations. For rows in {table} use SUM({num}) / "
                         f"NULLIF(SUM({den}),0), or aggregate the eligible individual observations. "
                         "A local mean is not one observation.")
        return "\n".join(notes)

    def check(self,sql):
        tree=parse_one(sql,read="duckdb")
        if self.share_unit and share_units.conflict(tree,self.share_unit):
            return "expected_"+self.share_unit
        if self.source and self.source.casefold() not in _in_use(tree):
            return "wrong_record_origin"
        if self.pooled and _group_means(tree,sql,self.pooled):
            return "mean_of_groups"
        if self.symbol and self.symbol.casefold() not in _direct_outputs(tree,self.quote):
            return "missing_public_symbol"
        if self.since:
            for term in tree.find_all(exp.EQ):
                for col,other in ((term.this,term.expression),(term.expression,term.this)):
                    if (isinstance(col,exp.Column) and col.name.casefold()==self.since.casefold()
                            and (isinstance(other,exp.Literal) or
                                 isinstance(other,exp.Cast) and isinstance(other.this,exp.Literal))
                            and term.find_ancestor(exp.Where)):
                        return "single_vintage"
        if self.equal_cash:
            # Catch a share-count-weighted price sum, even if aliased in a CTE.
            sums=[n for n in tree.find_all(exp.Sum,exp.Avg) if not n.find(exp.Case)]
            if (sums and not any(d.expression.find(exp.Column)
                    and isinstance(d.this.unnest(),exp.Literal) for d in tree.find_all(exp.Div))
                    and any(isinstance(n.this.unnest(),exp.Column) for n in sums)):
                return "not_equal_cash"


def _identify_instruments(text):
    """Require the instrument itself to be the requested entity.

    An issuer, market or period can also be ranked using instruments.
    In such a query adding a trading symbol would change result grain.
    """
    number=r"(?:\d{1,4}|one|two|three|four|five|six|seven|eight|nine|ten|few)"
    instrument=r"(?:indices|index(?:es)?|funds?|instruments?|securities|stocks?|portfolios?)"
    modifiers=rf"(?:(?:the|a|top|bottom|best|worst|performing|highest|lowest|ranked|leading|stock|mutual|{number})[\s-]+)"
    target=rf"\b(?:which|identify|list|what|show)\s+(?:(?:me|is|are|were)\s+)?{modifiers}{{0,6}}{instrument}\b"
    chinese=(r"(?:哪(?:些|几)?|列出|给出|找出|排名)"
             r"(?:表现|最高|最低|最佳|最差|居|排名|在|的|前|后|最前|最后|\s){0,6}"
             r"[零一二两三四五六七八九十百几\d]{0,5}\s*(?:只|个|种|款|支|项|名)?(?:的)?(?:指数|标的|基金|证券)")
    return bool(re.search(target,text) or re.search(chinese,text))


def for_request(request,catalog,*,allow_extra=True):
    text=re.split(r"(?m)^\s*##",request,maxsplit=1)[0].casefold()
    rows=[table for table,meta in catalog.items()
          if meta.get("row_origin") and _named(text,meta["row_origin"])]
    source=rows[0] if len(rows)==1 else None
    pooled=_pool(text,catalog)
    if source and re.search(r"\b(?:without|ignore|except|excluding|not from|instead of|do not)\b|排除|不用|不要用",text):
        source=None
    share_unit=share_units.requested(text)
    base=Checks(source=source,pooled=pooled,share_unit=share_unit) if source or pooled or share_unit else None
    options=[(table,meta["market_roles"]) for table,meta in catalog.items() if meta.get("market_roles")]
    if len(options)!=1 or not re.search(
            r"\b(?:indices|index(?:es)?|funds?|instruments?|securities|stocks?|portfolios?)\b|指数|标的|基金|证券",text):
        return base
    table,role=options[0]
    rank=re.search(r"\b(?:highest|lowest|top|bottom|rank\w*|best|worst|leading)\b|排名|最[好差高低]|前[一二三四五六七八九十\d]",text)
    identify=_identify_instruments(text)
    constrained=re.search(
        r"\b(?:only|just|exclusively|without|except|exclude|excluding|no|omit|hide|names?|count|format|"
        r"exactly|columns?|instead|rather|not|anonym\w*|do not|don't)\b|"
        r"只(?!基金|指数|标的|证券)|仅|不[要含输出展示返回包括列提供给加]|匿名|排除|隐藏|名称|名字|几列|几只|多少|列名|按顺序|依次|格式|字段",text)
    symbol=role["symbol"] if rank and identify and allow_extra and not constrained else None
    monthly=re.search(r"\b(?:monthly|each month|every month)\b|每(?:个)?月|定投",text)
    purchase=re.search(r"\b(?:invest\w*|contribut\w*|purchas\w*)\b|定投|投入|买入",text)
    # A derived schedule cannot impose its field names on a daily or
    # unrelated source that happens to be in the same catalog.
    if role.get("period") and not (monthly and purchase):
        return base
    cohort=re.search(r"\b(?:full|continu\w*|entire|exact|fixed start|every period|complete|inception|"
                     r"already|only|excluding|no missing|no gaps?)\b|连续|完整|首月|全程|不缺|必须有|已上市",text)
    since=None
    if (monthly and purchase and not cohort and re.search(r"\ball\b|每一|全部|所有",text)
            and re.search(r"\bsince\b|以来|自从",text)):
        since=role.get("period")
    fixed=bool(monthly and purchase and role.get("price")
               and re.search(r"equal (?:cash|amounts?|monthly amounts?)|fixed (?:cash|amount)|等额|定额",text)
               and not re.search(r"shares?|units?|quantity|等量|等份|份额|每月一股",text))
    if symbol or since or fixed:
        return Checks(source,table,symbol,since,fixed,pooled,share_unit)
    return base
