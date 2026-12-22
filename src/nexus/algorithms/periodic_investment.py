"""Verified equal-contribution returns at a calendar grain.

The schedule is per instrument. The as-of price is the last trade in its
own observation window; the result is not an annualized rate or FX advice.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from .sql_checks import quote


def contributions(items, *, opening=False):
    """Independent decimal walk over (date,price) for tests and local calculation."""
    months=defaultdict(dict)
    for raw,amount in items:
        try:
            day=date.fromisoformat(str(raw)[:10])
            price=Decimal(str(amount))
        except (ValueError,InvalidOperation):
            return None
        group=months[(day.year,day.month)]
        if not price.is_finite() or price<=0 or day in group:
            return None
        group[day]=price
    if not months:
        return None
    shares=sum(1/prices[(min if opening else max)(prices)] for prices in months.values())
    last=months[max(months)]
    terminal=last[max(last)]
    return dict(months=len(months),shares=shares,mark=terminal,value=shares*terminal,
                total_return=shares*terminal/len(months)-1)


def schedule_sql(table, identity, clock, value, *, attributes=()):
    """Every possible first investment month, at one unit of cash per period."""
    p, d, v=map(quote,(identity,clock,value))
    more="".join(", min("+quote(c)+") AS "+quote(c) for c in attributes)
    return f"""
        WITH prices AS (
          SELECT {p} instrument_id, date_trunc('month',{d})::date AS month_start,
                 arg_min({v},{d}) AS first_price, arg_max({v},{d}) AS last_price,
                 min({d}) AS first_trade, max({d}) AS last_trade {more}
          FROM {quote(table)} GROUP BY {p}, date_trunc('month',{d})::date
        ), lots AS (
          SELECT *,count(*) OVER future AS contributions,
                 max(last_trade) OVER future AS last_observation,
                 last_value(last_price) OVER future AS terminal_price,
                 sum(1./last_price) OVER future AS units_month_end,
                 sum(1./first_price) OVER future AS units_month_start
          FROM prices WINDOW future AS (
            PARTITION BY instrument_id ORDER BY month_start ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING)
        )
        SELECT *,date_diff('month',month_start,last_observation)+1-contributions AS missing_months,
               terminal_price*units_month_end/contributions-1 AS month_end_return,
               terminal_price*units_month_start/contributions-1 AS month_start_return
        FROM lots"""


def install(f):
    from .sql_checks import require
    names=[t for t in f.inputs if {"Index","parsed_Date","Adj Close","market_country","index_name"}
           <=set(f.inputs[t]["columns"])]
    if len(names)!=1:
        return
    name=names[0]
    if not str(f.inputs[name]["columns"]["parsed_Date"]).startswith(("TIMESTAMP","DATE")):
        return
    require(name in f.inputs,"unbound_price_source")
    result=f.db.execute(f"""
        WITH check_series AS (
          SELECT "Index",count(*) n,count(distinct "parsed_Date"::date) active,
                 count_if("Index" IS NULL OR nullif(trim("Index"),'') IS NULL
                          OR NOT coalesce(isfinite(try_cast("Adj Close" AS DOUBLE))
                                          AND try_cast("Adj Close" AS DOUBLE)>0,false)) invalid,
                 count(distinct market_country) countries,count(distinct index_name) labels
          FROM {quote(name)} GROUP BY "Index")
        SELECT count(*),count_if(n<>active OR invalid>0 OR countries>1 OR labels>1)
        FROM check_series""").fetchone()
    f.constraints.append(dict(table=name,rule="positive_unique_daily",instruments=result[0],invalid=result[1]))
    if not result[0] or result[1]:
        return
    f.add("monthly_investment_schedules",[name],
          "Per index AND possible first contribution month, one equal cash unit invested each observed "
          "month through last_observation. instrument_id is the source Index. month_end_return or "
          "month_start_return = terminal value at the last adjusted close divided by contributions minus one, "
          "using last or first trading-day purchases. Select ONE earliest eligible month_start per instrument "
          "for a since-date, or an exact start for a fixed cohort. Missing months make no contribution. "
          "No fees, annualization or currency conversion. For different endpoints use raw prices.",
          schedule_sql(name,"Index","parsed_Date","Adj Close",attributes=("market_country","index_name")),
          materialize=True)
    f.tables["monthly_investment_schedules"]["market_roles"]=dict(
        symbol="instrument_id",caption="index_name",period="month_start")
