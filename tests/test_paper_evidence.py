"""Scoring protocol, cohort and mechanism invariants for the 2026-12 study."""
from itertools import product
import json
from pathlib import Path

import pytest

from nexus.algorithms.role_impact import RoleImpact, measure_role_swap
from vera_data import scores, standings
from vera_data.__main__ import main


def test_independent_cohorts_and_metrics(capsys):
    main(["standings", "--json"])
    rows = json.loads(capsys.readouterr().out)
    d = rows["DataAgentBench"]
    b = rows["BIRD"]
    assert d["official_rank"] is b["official_rank"] is b["official_test_pct"] is None
    assert (d["higher"], d["lower"], d["including_local"]) == (1, 74, 76)
    assert d["position_if_inserted"] == 2 and d["general_rows_exclude_local"] == 46
    assert d["score_pct"] == pytest.approx(100*(11 + 12/15)/12)
    assert d["pooled_pct"] == pytest.approx(100*267/270)
    assert d["stratified_by_round_pct"] == pytest.approx([100*35/36]*3 + [100]*2)
    assert d["tuned"] and d["hints"] and not d["current_tuned_submissions_accepted"]
    assert (b["higher"], b["lower"], b["including_local"]) == (5, 6, 12)
    assert b["position_if_inserted"] == 6 and b["passed"] == 1054 and b["n"] == 1534
    assert b["maximum_public_pct"] == 72.69
    assert b["failures"]["reference_timeout"] == 4 and b["failures"]["prediction_timeout"] == 1
    assert b["counts_by_difficulty"]["challenging"] == [88, 231]
    paired = rows["separate_budget_experiments"]
    assert paired["BIRD"]["detail"]["correct"] == [963, 1018]
    assert paired["DataAgentBench"]["detail"]["passes"] == [211, 179]


def test_dev_never_uses_test_scores():
    doc = standings.load()
    for row in doc["public"]["bird"]["rows"]:
        row[2] = 9900
    assert standings.compute(doc, scores.load())["BIRD"]["position_if_inserted"] == 6
    doc["public"]["bird"]["dev"] = "mini"
    with pytest.raises(ValueError, match="version"):
        standings.compute(doc, scores.load())


def test_never_silently_lose_or_reclassify_runs():
    for corrupt in ("prompts", "trial", "drop", "cohort"):
        doc = standings.load()
        if corrupt == "prompts":
            doc["local"]["dab"]["tuned"] = False
        if corrupt == "trial":
            doc["local"]["dab"]["trials_by_question"]["PATENTS"][0] = "0011"
        if corrupt == "drop":
            doc["local"]["bird"]["results"]["formula_1"]["simple"][0] -= 1
        if corrupt == "cohort":
            doc["public"]["bird"]["rows"].pop()
        with pytest.raises(ValueError):
            standings.compute(doc, scores.load())


def test_ties_use_public_precision_and_strictly_better_rows_only():
    value = standings.position(68.7749, [6877, 6876, 6877, 7000])
    assert (value["higher"], value["equal"], value["lower"], value["position_if_inserted"]) == (1, 2, 1, 2)


def test_symmetric_and_cyclic_flows_are_not_evidence_of_correctness():
    assert measure_role_swap({("a", "b"): 5, ("b", "a"): 5}) == RoleImpact(10, 10, 0, 0)
    cycle = {("a", "b"): 1, ("b", "c"): 1, ("c", "a"): 1}
    assert measure_role_swap(cycle) == RoleImpact(3, 3, 3, 0)
    assert measure_role_swap(cycle, groups=dict.fromkeys("abc", 0)) == RoleImpact(3, 0, 0, 0)
    assert measure_role_swap({(1, 2): 2**63 + 1, (2, 1): 1}).joint_mass == 2**63


@pytest.mark.parametrize("counts", [{}, {(1, 1): 0}, {(2, 1): -2}, {(0, 1): 2.5}, {(0, 1): True},
                                    {(None, 1): 1}, {(0,): 1}, {"ab": 3}])
def test_bad_role_counts_fail_closed(counts):
    with pytest.raises(ValueError):
        measure_role_swap(counts)
    with pytest.raises(ValueError, match="Unmapped"):
        measure_role_swap({(1, 2): 1}, groups={1: "x"})


def test_exhaustive_small_matrices_and_coarsening():
    # Reference L1 formulas, including missing edges and zero diagonal.
    for values in product(range(2), repeat=9):
        if not sum(values):
            continue
        domain = range(3)
        matrix = dict(zip(product(domain, repeat=2), values))
        raw = measure_role_swap({pair: x for pair, x in matrix.items() if x})
        assert raw.rows_changed == sum(values) - sum(matrix[i, i] for i in domain)
        assert 2*raw.joint_mass == sum(abs(x-matrix[j, i]) for (i, j), x in matrix.items())
        assert 2*raw.marginal_mass == sum(abs(sum(matrix[i, j]-matrix[j, i] for j in domain)) for i in domain)
        for merged in domain:
            reduced = measure_role_swap(matrix, groups={i: int(i == merged) for i in domain})
            assert all(a >= b for a, b in zip(raw.fractions(), reduced.fractions()))


def test_public_projection_record():
    folder = Path(__file__).resolve().parents[1] / "docs"
    taxi = json.loads((folder / "taxi-result.json").read_bytes())
    counts = {(i, j): n for i, row in enumerate(taxi["by_pickup_then_dropoff"]) for j, n in enumerate(row)}
    assert measure_role_swap(counts) == RoleImpact(2964624, 381159, 190271, 126141)
    reports = json.loads((folder / "role-impact.json").read_bytes())
    assert len(reports) == 2
    assert reports[0]["zone_id"]["rows_changed"] == taxi["trips"] - taxi["same_zone_id"]
    for report in reports:
        assert report["independent_sql_agrees"]
        fine, coarse = [RoleImpact(**report[k]) for k in ("zone_id", "borough")]
        assert fine.n == coarse.n
        assert all(a >= b for a, b in zip(fine.fractions(), coarse.fractions()))
