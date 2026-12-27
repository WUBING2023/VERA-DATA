"""A source-only role intervention on a frozen BIRD SQLite database.

This path opens a verified file read-only. No task, query answer, prior
prediction or model is used. Outputs are aggregate counts only.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from fractions import Fraction
from math import comb
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from nexus.algorithms.role_impact import compare_role_contexts, measure_role_swap

SHA = "f72f5c9b990371417288a67b27a02e601ef904d45525c2c9f7931fb01001c536"
REFERENCE = ("https://huggingface.co/datasets/birdsql/bird_sql_dev_20251106/"
             "tree/3c11fb193e5439b338e23677fa0aae11e8b85db9")


def digest(source):
    h = sha256()
    with source.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_conservation(con, level, result):
    # Independent SQL: compare two multisets via sum of signed counts.
    # Keys below are constants. Neither identifiers nor values come from a user.
    dims = ("", "league_id,season,", "league_id,season,stage,")[level]
    for left, right, expected in (("home_team_api_id AS x, away_team_api_id AS y",
                                   "away_team_api_id AS x, home_team_api_id AS y", result.joint_mass),
                                  ("home_team_api_id AS x", "away_team_api_id AS x", result.marginal_mass)):
        cols = "x,y" if " AS y" in left else "x"
        full = con.execute(f"""
            WITH flows AS (
                SELECT {dims} {left}, 1 AS delta FROM "Match"
                UNION ALL
                SELECT {dims} {right}, -1 AS delta FROM "Match"
            )
            SELECT sum(abs(net)) FROM (
                SELECT sum(delta) AS net FROM flows GROUP BY {dims} {cols}
            )""").fetchone()[0]
        if full != expected * 2:
            raise ValueError("SQLite aggregate check failed")


def expected_surplus(population, slots, count_a, count_b):
    """Exact mean positive excess of A over B after drawing without replacement.

    A and B are disjoint categories. No independence between rounds is assumed.
    """
    rest = population - count_a - count_b
    if not (0 < slots <= population and min(count_a, count_b, rest) >= 0):
        raise ValueError("Invalid schedule cell")
    total = 0
    for a in range(1, min(count_a, slots) + 1):
        for b in range(max(0, slots - a - rest), min(count_b, slots - a, a - 1) + 1):
            total += (a-b) * comb(count_a, a) * comb(count_b, b) * comb(rest, slots-a-b)
    return Fraction(total, comb(population, slots))


def schedule_control(rows):
    """Forget round labels within each league-season, holding all sizes fixed.

    Store only sufficient aggregate multiplicities for offline recomputation.
    """
    blocks = defaultdict(list)
    for league, season, stage, home, away, _ in rows:
        if home == away:
            raise ValueError("The two categories must be disjoint")
        blocks[league, season].append((stage, home, away))
    histograms = {"joint": Counter(), "marginal": Counter()}
    for block in blocks.values():
        pairs = Counter((h, a) for _, h, a in block)
        home = Counter(h for _, h, a in block)
        away = Counter(a for _, h, a in block)
        sizes = Counter(Counter(stage for stage, _, _ in block).values())
        for k, groups in sizes.items():
            for i, j in pairs:
                histograms["joint"][len(block), k, pairs[i, j], pairs[j, i]] += groups
            for i in home:
                histograms["marginal"][len(block), k, home[i], away[i]] += groups
    answer = {}
    for key, hist in histograms.items():
        expected = sum(times * expected_surplus(*t) for t, times in hist.items()) / len(rows)
        answer[key] = dict(expected_fraction=float(expected),
                           histogram=[[*t, times] for t, times in sorted(hist.items())])
    return answer


def evaluate(con):
    teams, unique = con.execute("SELECT count(*), count(DISTINCT team_api_id) FROM Team").fetchone()
    if not unique or teams != unique:
        raise ValueError("Team IDs must be unique and complete")
    n, changed = con.execute('SELECT count(*),sum(home_team_api_id <> away_team_api_id) FROM "Match"').fetchone()
    rows = con.execute("""
        SELECT m.league_id,m.season,m.stage,h.team_api_id,a.team_api_id,m.home_team_goal
          FROM "Match" AS m
          LEFT JOIN Team AS h ON m.home_team_api_id=h.team_api_id
          LEFT JOIN Team AS a ON m.away_team_api_id=a.team_api_id
        """).fetchall()
    if len(rows) != n or any(None in row for row in rows):
        raise ValueError("Match data or lookups incomplete")
    all_pairs = Counter()
    seasons = Counter()
    rounds = Counter()
    correct = Counter()
    reversed_ids = Counter()
    for league, season, stage, home, away, score in rows:
        all_pairs[home, away] += 1
        seasons[(league, season), home, away] += 1
        rounds[(league, season, stage), home, away] += 1
        correct[league, season, home] += score
        reversed_ids[league, season, away] += score
    basic = measure_role_swap(all_pairs)
    seasonal, weekly = compare_role_contexts(seasons), compare_role_contexts(rounds)
    if not (seasonal.pooled == weekly.pooled == basic and basic.n == n and basic.rows_changed == changed):
        raise ValueError("Row count changed under regrouping")
    levels = {}
    for idx, (name, groups, result) in enumerate((
            ("pooled", 1, basic), ("league_season", seasonal.contexts, seasonal.conditioned),
            ("league_season_stage", weekly.contexts, weekly.conditioned))):
        check_conservation(con, idx, result)
        levels[name] = dict(contexts=groups, **asdict(result))
    if sum(correct.values()) != sum(reversed_ids.values()):
        raise ValueError("Expected goal conservation")
    # Unmatched keys are different even if their sum was zero.
    groups = correct.keys() | reversed_ids.keys()
    altered = sum(correct.get(g) != reversed_ids.get(g) for g in groups)
    check = con.execute("""
        WITH direct AS (
            SELECT league_id AS l, season AS s, home_team_api_id AS t, sum(home_team_goal) AS goals
              FROM "Match" GROUP BY 1,2,3
        ), swapped AS (
            SELECT league_id AS l, season AS s, away_team_api_id AS t, sum(home_team_goal) AS goals
              FROM "Match" GROUP BY 1,2,3
        ), keys AS (SELECT l,s,t FROM direct UNION SELECT l,s,t FROM swapped)
        SELECT count(*), sum(d.goals IS NOT r.goals), sum(d.goals), sum(r.goals)
          FROM keys k LEFT JOIN direct d USING(l,s,t) LEFT JOIN swapped r USING(l,s,t)
        """).fetchone()
    if check != (len(groups), altered, sum(correct.values()), sum(reversed_ids.values())):
        raise ValueError("SQLite goal attribution check failed")
    return dict(teams=teams, matched_both=n, levels=levels, league_team_seasons=len(groups),
                home_goal_cells_changed=altered, total_home_goals_each=sum(correct.values()),
                independently_checked=True, model_calls=0,
                size_control=schedule_control(rows))


def run(source):
    path = Path(source).resolve(strict=True)
    if not path.is_file() or digest(path) != SHA:
        raise ValueError("Expected the pinned BIRD European Football database. Check the input SHA-256.")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as con:
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA trusted_schema=OFF")
        result = evaluate(con)
    if digest(path) != SHA:
        raise ValueError("Source changed during verification")
    return dict(reference=REFERENCE, input_sha256=SHA, **result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sqlite", type=Path)
    print(json.dumps(run(parser.parse_args().sqlite), indent=2))
