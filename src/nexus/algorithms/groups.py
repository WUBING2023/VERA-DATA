"""Compile one bounded analytical question and cross-check without SQL."""
from collections import defaultdict
from contextlib import closing
import sqlite3

from .sql_checks import checked_select


def extremes(items, direction):
    """Return every tied group, with exact integer totals and deterministic tie order."""
    if direction not in {"highest", "lowest"} or not items:
        return None
    for group, amount in items:
        if type(group) not in {int, str} or type(amount) is not int or not str(group).strip():
            return None
        if any(isinstance(x, int) and not -(2**63) <= x < 2**63 for x in (group, amount)):
            return None
        if type(group) is not type(items[0][0]):
            return None
    fn = "max" if direction == "highest" else "min"
    sql = ("WITH totals AS (SELECT k, COUNT(*) AS n, SUM(v) AS s FROM facts GROUP BY k) "
           "SELECT k,n,s FROM totals WHERE s=(SELECT " + fn + "(s) FROM totals) ORDER BY k")
    checked_select(sql, "sqlite", {"facts"})
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE facts(k NOT NULL, v INTEGER NOT NULL)")
            db.executemany("INSERT INTO facts VALUES(?,?)", items)
            db.execute("PRAGMA query_only=ON")
            return [dict(group=k, rows=count, total=total) for k, count, total in db.execute(sql)]
    except (sqlite3.DataError, sqlite3.OperationalError, OverflowError):
        return None


def verify_extremes(items, direction, output):
    """Independent grouped sums. A lossy cast, missing group or a dropped tie fails."""
    totals = defaultdict(list)
    if direction not in {"highest", "lowest"} or not items:
        return output is None
    for key, amount in items:
        if (type(amount) is not int or type(key) not in {str, int} or not str(key).strip()
                or type(key) != type(items[0][0]) or not -(2**63) <= amount < 2**63
                or (type(key) is int and not -(2**63) <= key < 2**63)):
            return output is None
        totals[key].append(amount)
    numbers = {k: sum(group) for k, group in totals.items()}
    if any(n < -(2**63) or n >= 2**63 for n in numbers.values()):
        return output is None
    target = (max if direction == "highest" else min)(numbers.values())
    return output == [dict(group=k, rows=len(totals[k]), total=target)
                      for k in sorted(numbers) if numbers[k] == target]
