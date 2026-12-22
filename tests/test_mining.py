from datetime import date, timedelta

import pytest

from nexus.mining import AssociationInput, ConcentrationInput, CorrelationInput, MiningError, TrendInput, analyze


def bundle(rows):
    return {"data": rows, "dictionary": {"fields": [{"id": key, "type": kind} for key, kind in
            (("d", "text"), ("group", "text"), ("channel", "text"), ("value", "integer"), ("other", "number"))]}}


def test_trend_uses_only_prior_observations_and_does_not_impute_gaps():
    values = [8, 9, 11, 12, 10, 25]
    rows = [{"d": (date(2025, 1, 1) + timedelta(days=i * 2)).isoformat(), "value": value}
            for i, value in enumerate(values)]
    rows.append({"d": "unknown", "value": 10000})
    result = analyze(bundle(rows), TrendInput(method="trend", purpose_ref="test", date_field="d", value_field="value", window=5))
    assert result["excluded_rows"] == 1 and result["insufficient_history_days"] == 5
    assert result["points"][-1]["median"] == 10 and result["points"][-1]["mad"] == 1
    assert result["points"][-1]["status"] == "unusual"


def test_concentration_and_cooccurrence_report_exact_denominators():
    rows = ([{"group": "A", "channel": "web", "value": 2}] * 3
            + [{"group": "B", "channel": "counter", "value": 1}] * 4
            + [{"group": None, "channel": "counter", "value": 1000}])
    case = bundle(rows)
    groups = analyze(case, ConcentrationInput(method="concentration", purpose_ref="test", group_field="group", value_field="value"))
    assert groups["total"] == 10 and groups["hhi"] == pytest.approx(0.52)
    assert groups["entries"][0]["share"] == pytest.approx(0.6) and groups["excluded_rows"] == 1
    rules = analyze(case, AssociationInput(method="association", purpose_ref="test", left_field="group", right_field="channel"))
    assert rules["observations"] == 7 and rules["rules_matching_thresholds"] == 2
    assert rules["rules"][0] == {"left": "A", "right": "web", "records": 3, "support": pytest.approx(3 / 7),
                                  "confidence": 1, "lift": pytest.approx(7 / 3)}
    with pytest.raises(MiningError, match="非负"):
        analyze(bundle([{"group": "A", "value": -1}]),
                ConcentrationInput(method="concentration", purpose_ref="test", group_field="group", value_field="value"))


def test_spearman_average_ties_missing_and_constant():
    spec = CorrelationInput(method="correlation", purpose_ref="test", x_field="value", y_field="other")
    rows = [{"value": x, "other": y} for x, y in [(1, 0), (2, 4), (2, 4), (5, 20), (1000, None)]]
    assert analyze(bundle(rows), spec)["spearman_rho"] == 1
    constant = [{**row, "other": 1} for row in rows]
    result = analyze(bundle(constant), spec)
    assert result["status"] == "constant_field" and result["spearman_rho"] is None
