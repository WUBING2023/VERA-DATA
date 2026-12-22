"""Test a dated outstanding balance against loss of all later movements.

This is a counterexample on the authorized, frozen projection. It never
replaces a user's result. No row, observed date or identifier leaves it.
"""
from datetime import date
from collections import Counter
import re

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope

from ..algorithms.sql_checks import require

ADVICE = ("This is an end-of-day balance. Later movements must not affect it. Apply the "
          "inclusive cutoff to the named detail date BEFORE aggregating signed movements. "
          "A separate deadline or eligibility date does not limit the detail ledger. Preserve "
          "eligible parents with no movements in the window. If the business date is unclear abstain.")

_ASOF = re.compile(
    r"(?:截至|截止到?|(?<![a-z])as\s+of)\s*(?:(\d{4})\s*(?:年|[-/.])\s*)?"
    r"(\d{1,2})\s*(?:月|[-/.])\s*(\d{1,2})(?!\d)(?:日|号)?",re.I)
_YEAR = re.compile(r"(?<!\d)(\d{4})\s*(?:年|[-/.])\s*(\d{1,2})\s*(?:月|[-/.])\s*(\d{1,2})(?!\d)")
_MOVEMENT = re.compile(r"回执|回款|收款|还款|退还|还款单|付款|入账|收付|流水|\b(?:payments?|receipts?|repayments?|postings?|transactions?)\b",re.I)
_CLOCK = re.compile(r"(?:登记|发生|入账|到账|收款|付款|还款|签收|录入)(?:日|日期|时间)$|"
                    r"^(?:recorded|posted|posting|receipt|payment|settlement|entry|transaction)(?:_at|_date|_day|_on)?$",re.I)
_DATE = re.compile(r"(?:日|日期|时间)$|(?:_on|_at|_date|_day|_time|_ts|timestamp)$",re.I)
_AMOUNT = re.compile(r"(金额|数量|册数|件数|金额分|实收|数额)$|"
                    r"(?:^|_)(?:amount|quantity|qty|paid|credit|debit|units|value)(?:_cents)?$",re.I)


def cutoff(request):
    if not re.search(r"余额|欠款|欠还|未还|未清|尚欠|未收|未付款|未付|"
                     r"\b(?:outstanding|balances?|unpaid|arrears)\b",request,re.I):
        return
    if not _MOVEMENT.search(request) or re.search(
            r"不限日期|不限时间|不受.{0,8}(?:日期|截止日)|全期|全时段|不设截止|所有日期|未来|"
            r"不按.{0,8}日|不以.{0,8}日|忽略.{0,8}日|截止日后|不含当日|不含当天|"
            r"\b(?:unrestricted|all dates|regardless of|after the cutoff|exclusive)\b",request,re.I):
        return
    terms=list(_ASOF.finditer(request))
    if len(terms)!=1 or re.match(r"\s*(?:[Tt]?\d{1,2}(?::|时|点)|上午|中午|正午|下午|凌晨|之前|以前|不含|前|"
                                 r"(?:和|及|到|或|、|and\b|or\b)\s*\d)",
                                 request[terms[0].end():]):
        return
    y,m,d=terms[0].groups()
    if y is None:
        # An omitted year may refer back to exactly the same day only.
        refs={(int(a),int(b),int(c)) for a,b,c in _YEAR.findall(request)}
        if len(refs)!=1:
            return
        year,month,day=refs.pop()
        if (month,day)!=(int(m),int(d)):
            return
        y=year
    try:
        return date(int(y),int(m),int(d)).isoformat()
    except ValueError:
        return


def find(request,tables,workspace,aliases,observed):
    end=cutoff(request)
    if not end:
        return
    plausible=[]
    for name,table in tables.items():
        src=workspace.sources[name]
        title=getattr(src,"label",None) or name
        if not _MOVEMENT.search(title) or not (title in request or
                _MOVEMENT.search(title)[0].casefold() in request.casefold()):
            continue
        if name not in aliases:
            return
        shown=observed[aliases[name]]["columns"]
        labels=getattr(src,"labels",{}) or {}
        dates=[k for k in table.fields if _DATE.search(labels.get(k) or k)
               or table.fields[k].type=="text" and _CLOCK.search(labels.get(k) or k)]
        if len(dates)!=1:
            return
        key=dates[0]
        if key not in shown or key in src.primary or not _CLOCK.search(labels.get(key) or key):
            return
        # CSV readers keep numeric tokens as text. Respect a declared quantity
        # role, but never infer one from a numeric-looking local ID.
        if not any(k not in src.primary and k in shown and not v.namespace
                   and _AMOUNT.search(labels.get(k) or k) for k,v in table.fields.items()):
            return
        plausible.append((name,key))
    if len(plausible)!=1:
        return
    name,key=plausible[0]
    previous=future=False
    for row in tables[name].records:
        v=row["data"][key]
        if not isinstance(v,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",v):
            return
        try:
            date.fromisoformat(v)
        except ValueError:
            return
        previous |= v<=end
        future |= v>end
    if previous and future:
        return dict(source=aliases[name],column=key,through=end)


def shadow(sql,window,observed):
    """Restrict every reference to the physical input, never a same-named CTE."""
    tree=parse_one(sql,read="duckdb")
    t=window["source"]
    refs=[ref for scope in traverse_scope(tree) for _,ref in scope.selected_sources.values()
          if isinstance(ref,exp.Table) and ref.name.casefold()==t.casefold()]
    require(bool(refs),"source_coverage")
    cols=observed[t]["columns"]
    for ref in refs:
        require(not ref.alias_column_names,"unsupported_projection")
        # Build an independent input in the same read-only session. No connection
        # handles, file paths or generated expressions enter this projection.
        bounded=(exp.select(*(exp.column(c,quoted=True) for c in cols))
                 .from_(exp.to_table(t,quoted=True))
                 .where(exp.LTE(this=exp.column(window["column"],quoted=True),
                                expression=exp.Literal.string(window["through"]))))
        ref.replace(bounded.subquery(alias=exp.to_identifier(ref.alias_or_name,quoted=True)))
    return tree.sql(dialect="duckdb",comments=False)


def compare(sql,window,observed,execute,result):
    probe=shadow(sql,window,observed)
    names,rows=execute(probe)
    # Duplicate rows matter. Reordering peers is immaterial to this check.
    return names==result[0] and Counter(rows)==Counter(result[1])
