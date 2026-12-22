"""Bounded, grouped time series calculations on the caller's in-memory connection."""
from collections import Counter
from decimal import Decimal, localcontext
import re


def requested(text):
    """The workspace and a registered connector expose the same aggregate."""
    return bool(re.search(r"\bEMA\b|exponential(?:ly)? (?:weighted |smoothed |moving )*average"
                          r"|指数(?:移动|加权|滑动)平均", text, re.I))


def peak_year(observations, rate):
    """Annual counts, first year as initial value, zero-filled gaps, earliest maximum."""
    if not observations:
        return None
    alpha = Decimal(str(rate))
    if not alpha.is_finite() or not 0 < alpha <= 1 or len(observations) > 400000:
        raise ValueError("annual_series_domain")
    values = Counter()
    for pair in observations:
        year, count = pair["yr"], pair["amount"]
        if year is None or count is None:
            continue
        if not 1 <= year <= 9999 or count < 0 or int(count) != count or int(year) != year:
            raise ValueError("annual_series_domain")
        values[int(year)] += int(count)
    if not values:
        return None
    start, end = min(values), max(values)
    best_year = start
    with localcontext() as context:
        context.prec = 40
        best = avg = Decimal(values[start])
        for year in range(start + 1, end + 1):
            avg = alpha * values[year] + (1-alpha) * avg
            if avg > best:
                best, best_year = avg, year
    return best_year


def register(db):
    """One list of records preserves correspondence under hash aggregation and NULLs."""
    import duckdb
    point = duckdb.struct_type({"yr": "DECIMAL(28,8)", "amount": "DECIMAL(28,8)"})
    db.create_function("nx_series_peak_impl", peak_year, [duckdb.list_type(point), "DOUBLE"],
                       "INTEGER", null_handling="special")
    db.execute("""CREATE TEMP MACRO nx_ema_peak(calendar_year, n_events, rate) AS
       nx_series_peak_impl(list(struct_pack(yr := cast(calendar_year as DECIMAL(28,8)),
                                           amount := cast(n_events as DECIMAL(28,8)))), rate)""")


HELP = ("nx_ema_peak(calendar_year, annual_count, alpha) is a grouped aggregate, not a window. "
        "Pass integer years and nonnegative integer counts from one row per group/year in a CTE, "
        "and the requested constant smoothing factor in (0,1]. It returns the earliest year of the "
        "maximum exponential moving average, initialized with the first observation; intervening "
        "unobserved years count as zero. There is no need to construct a year grid or join a range. "
        "DISTINCT group/year followed by COUNT erases all variation in volume. Retain each event "
        "until the annual aggregation; use a pre-aggregated annual volume when its scope matches. "
        "Only use the aggregate for that exact definition.")
