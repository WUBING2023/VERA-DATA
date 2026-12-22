"""Small, non-disclosing proofs for selecting a dated observation in a panel."""
from datetime import date
from decimal import Decimal,InvalidOperation
import re

from ..algorithms.annual_projection import for_request
from ..store import canonical


def annual(request, observed, labels):
    """Give the constrained planner the unambiguous roles its host can verify."""
    hints={t:meta["columns"] for t,meta in labels.items()}
    item=for_request(request,observed,labels=hints)
    if not item or not hints.get(item.table):
        return
    roles=dict(series_column=item.category,year_column=item.clock,count_column=item.volume)
    if item.depth:
        roles["level_column"]=item.depth
    if not all(hints[item.table].get(c) for c in roles.values()):
        return
    # No parameter, target or result is passed in. The model must agree
    # with the measured schema AND independently bind the requested options.
    prior=observed[item.table].get("description","")
    supplement=" Authorized field roles derived from the declared labels: "+canonical(roles)
    proposed=dict(observed)
    proposed[item.table]=dict(observed[item.table],description=prior+supplement)
    if len(canonical(proposed).encode())>24000:
        return
    observed[item.table]=proposed[item.table]
    return dict(table=item.table,fields=roles)


def monthly(request, cfg, data, roles, columns):
    """Only grant a last-observation hint when the day actually breaks ties.

    A display name need not identify an instrument. Conversely, a strictly
    unique symbol-day makes a second join to the raw daily source unnecessary.
    """
    if (not roles.get("price") or not 2<=len(data.records)<=150000
            or not re.search(r"每(?:个)?月|monthly|each month",request,re.I)
            or not re.search(r"月末|最后(?:一个)?交易日|last (?:trading )?(?:day|close)",request,re.I)
            or not re.search(r"等额|定投|等量|定额|equal (?:cash|amount|quantity)|fixed (?:amount|cash)",request,re.I)
            or re.search(r"开盘|结算价|最高价|最低价|首个交易|最先|首次|first trading|opening price",request,re.I)):
        return
    clocks=[k for k,v in cfg.labels.items() if k in columns and
            v.strip().casefold() in ("交易日","交易日期","行情日期","trading day","trade date","trading date")]
    symbol,price,caption=roles["symbol"],roles["price"],roles["caption"]
    if len(clocks)!=1 or len(cfg.primary)!=2 or set(cfg.primary)!={symbol,clocks[0]}:
        return
    clock,=clocks
    days=set()
    months=set()
    ids=set()
    names=set()
    for item in data.records:
        row=item["data"]
        d,key,cost=row[clock],row[symbol],row[price]
        if not isinstance(d,str) or len(d)!=10 or key in (None,"") or (key,d) in days:
            return
        try:
            price_at_day=Decimal(str(cost))
            if (not price_at_day.is_finite() or price_at_day<=0 or
                    date.fromisoformat(d).isoformat()!=d):
                return
        except (ValueError,InvalidOperation):
            return
        ids.add(key)
        names.add(row[caption])
        days.add((key,d))
        months.add((key,d[:7]))
    return dict(identity=symbol,day=clock,measure=price,
                unique_day=True,strictly_positive=True,
                fewer_names_than_ids=len(names)<len(ids),
                multiple_observations_per_month=len(months)<len(days))


ADVICE = (" On this source the identity and day form a verified unique key. "
          "To select the last observation per month, apply the requested date limits first. "
          "A single GROUP BY on identity and month with ARG_MAX(measure, day) retains the "
          "measure at the latest observed day. From these period rows use ARG_MAX(period_measure, "
          "period) to obtain a terminal observation per identity in the same aggregation. "
          "A Cartesian bounds table or a self-join to find a maximum is unnecessary. "
          "Keep the identity in grouping even for names-only output. Preserve the requested "
          "order of fields and ranking direction.")
