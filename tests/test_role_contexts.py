"""Independent checks of context-preserving comparisons and round-size control."""
from fractions import Fraction
from itertools import combinations, product
import json
import sqlite3

import pytest

from examples import fixture_roles
from nexus.algorithms.role_impact import compare_role_contexts, measure_role_swap, RoleImpact
from vera_data.__main__ import main
from vera_data.roles import audit


def test_context_conditioning_exhaustive_small_matrices():
    # ℓ1 formula over the whole (context, pair) space, independent of the implementation.
    keys = [(g, x, y) for g in [(1,), (2,)] for x in range(2) for y in range(2)]
    for freqs in product((0, 1), repeat=len(keys)):
        if not sum(freqs):
            continue
        z = dict(zip(keys, freqs))
        grouped = compare_role_contexts(z)
        total = sum(freqs)
        marginal = sum(abs(sum(z[c, a, i] - z[c, i, a] for i in range(2)))
                       for c in [(1,), (2,)] for a in range(2))
        joint = sum(abs(z[c, i, j] - z[c, j, i]) for c, i, j in keys)
        assert grouped.conditioned == RoleImpact(total, sum(z[c, i, j] for c, i, j in keys if i != j),
                                                 joint//2, marginal//2)
        assert grouped.pooled == measure_role_swap({
            (a, b): z[(1,), a, b]+z[(2,), a, b] for a in range(2) for b in range(2)})


def test_weighted_context_uses_observations_and_suppresses_labels(tmp_path, capsys):
    f = tmp_path/"counts.csv"
    f.write_text("site,date,x,y,n\nsensitive,Jan,K,L,8\nsensitive,Jan,L,K,7\n"
                 "sensitive,Feb,L,K,1\nunused,Jan,M,N,0\n", encoding="utf-8")
    args = ["roles", str(f), "--left", "x", "--right", "y", "--count", "n",
            "--by", "site", "--by", "date"]
    main(args+["--json"])
    output = capsys.readouterr().out
    assert "sensitive" not in output and "unused" not in output
    result = json.loads(output)
    assert result["fractions"] == {"row_change": 1, "joint_tv": 0, "marginal_tv": 0}
    ctx = result["context"]
    assert ctx["groups"] == ctx["dimensions"] == 2
    assert result["nonempty_pairs"] == 2 and ctx["nonempty_cells"] == 3
    assert ctx["fractions"] == {"row_change": 1, "joint_tv": .125, "marginal_tv": .125}
    main(args)
    assert "With 2 contexts" in capsys.readouterr().out


@pytest.mark.parametrize("key", [None, "", [], [None], ["g", "g"], ["g", "a"], ["unknown"], ["g"]])
def test_invalid_or_missing_context(tmp_path, key):
    f = tmp_path/"test.csv"
    f.write_text("a,b,g\nx,y,\n", encoding="utf-8")
    if key is None:
        with pytest.raises(ValueError):
            compare_role_contexts({((None,), "x", "y"): 2})
    elif key == []:
        assert audit(f, "a", "b", by=key)["counts"]["n"] == 1
    else:
        with pytest.raises(ValueError):
            audit(f, "a", "b", by=key)


def test_round_control_by_enumerating_every_subset():
    for n in range(1, 9):
        for p in range(0, n+1):
            for q in range(0, n-p+1):
                values = [1]*p + [-1]*q + [0]*(n-p-q)
                for k in range(1, n+1):
                    groups = list(combinations(values, k))
                    expected = Fraction(sum(max(sum(g), 0) for g in groups), len(groups))
                    assert fixture_roles.expected_surplus(n, k, p, q) == expected


def test_fixture_report_symmetry_and_unmatched_rejection():
    con = sqlite3.connect(":memory:")
    try:
        con.executescript("""
            CREATE TABLE Team(team_api_id INTEGER);
            INSERT INTO Team VALUES(1),(2),(3);
            CREATE TABLE "Match"(league_id,season,stage,home_team_api_id,away_team_api_id,home_team_goal);
            INSERT INTO "Match" VALUES(1,1,1,1,2,2),(1,1,2,2,1,3),(1,1,1,3,2,0);
        """)
        r = fixture_roles.evaluate(con)
        assert r["levels"]["pooled"]["marginal_mass"] == 1
        assert r["levels"]["league_season_stage"]["marginal_mass"] == 3
        assert r["league_team_seasons"] == r["home_goal_cells_changed"] == 3
        assert r["total_home_goals_each"] == 5
        con.execute("DELETE FROM Team WHERE team_api_id=3")
        with pytest.raises(ValueError, match="incomplete"):
            fixture_roles.evaluate(con)
    finally:
        con.close()


def test_source_digest_precedes_query(tmp_path):
    f = tmp_path/"unexpected.sqlite"
    f.write_bytes(b"not a known input")
    with pytest.raises(ValueError, match="SHA-256"):
        fixture_roles.run(f)


def test_weighted_cell_limit_applies_before_context_is_erased(tmp_path, monkeypatch):
    from vera_data import roles
    monkeypatch.setattr(roles, "MAX_PAIRS", 1)
    f = tmp_path/"pairs.csv"
    f.write_text("x,y,g\na,b,k\na,b,o\n", encoding="utf-8")
    assert audit(f, "x", "y")["nonempty_pairs"] == 1
    with pytest.raises(ValueError, match="distinct"):
        audit(f, "x", "y", by=["g"])
