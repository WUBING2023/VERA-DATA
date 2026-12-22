from datetime import date, timedelta

import polars as pl
import pytest

from nexus.mining import AssociationInput, ConcentrationInput, CorrelationInput, TrendInput
from nexus.mining_tables import analyze_table


def test_all_methods_use_full_parquet_population(tmp_path):
    size = 18_000
    days = [(date(2026, 1, 1) + timedelta(days=index % 9)).isoformat() for index in range(size)]
    values = pl.DataFrame({
        "day": days, "x": range(size), "y": range(size, 0, -1),
        "left": ["A", "B"] * (size // 2), "right": ["C", "D"] * (size // 2),
    })
    path = tmp_path / "authorized.parquet"
    values.write_parquet(path, row_group_size=2_000)
    bundle = {"quality": {"accepted": size}, "dictionary": {"fields": [
        {"id": column, "type": "integer" if dtype.is_integer() else "text"}
        for column, dtype in values.schema.items()
    ]}}
    purpose_ref = "test"
    specs = [
        TrendInput(method="trend", purpose_ref=purpose_ref, date_field="day"),
        ConcentrationInput(method="concentration", purpose_ref=purpose_ref, group_field="left"),
        CorrelationInput(method="correlation", purpose_ref=purpose_ref, x_field="x", y_field="y"),
        AssociationInput(method="association", purpose_ref=purpose_ref, left_field="left", right_field="right"),
    ]
    trend, concentration, correlation, association = [analyze_table(path, bundle, spec) for spec in specs]
    assert all(result["input_rows"] == result["observations"] == size and result["excluded_rows"] == 0
               for result in (trend, concentration, correlation, association))
    assert trend["calendar_days_observed"] == 9 and trend["points"][0]["value"] == 2_000
    assert concentration["hhi"] == pytest.approx(0.5)
    assert correlation["spearman_rho"] == pytest.approx(-1) and correlation["plot_observations"] == 240
    assert association["rules_matching_thresholds"] == 2
    assert {row["lift"] for row in association["rules"]} == {2.0}
