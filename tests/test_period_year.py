import pytest

from nexus.algorithms import measure_sets


HEADER = "统计期是四位年份后接两位月份，请列出年份与销售额。"


@pytest.mark.parametrize("text", [HEADER, "账期码为YYYYMM，按年统计", "Use YYYYQQ for quarter periods. Return the year."])
@pytest.mark.parametrize("expr", [
    "cycle / 100", "CAST(cycle / 100 AS VARCHAR)", "CAST(cycle AS BIGINT) / 100.0",
])
def test_no_fractional_year_in_projection(text,expr):
    query = f"SELECT {expr} AS 年份, sum(pay) AS total FROM ledger GROUP BY 1"
    assert measure_sets.check(text,query) == "fractional_period_year"


def test_preserves_integer_output_rates_and_raw_codes():
    for projected in ("cycle // 100 AS yr", "left(cast(cycle as varchar),4) AS year",
                      "CAST(cycle /100 AS INTEGER) AS year", "amount / 100 AS amount",
                      "sum(total)/100 AS yearly_rate","cycle AS period"):
        assert not measure_sets.check(HEADER,"SELECT " + projected + " FROM ledger")
    assert not measure_sets.check("Reports by decimal year", "SELECT cycle /100 AS year FROM ledger")
    assert not measure_sets.check("年度折算为小数", "SELECT cycle /100 AS year FROM ledger")


def test_follows_alias_but_not_unrelated_ctes():
    prefix = "WITH stats AS (SELECT report_code/10000 AS v FROM events)"
    text = "List calendar years, code YYYYMMDD."
    assert measure_sets.check(text,prefix+" SELECT t.v AS calendar_year FROM stats t") == "fractional_period_year"
    assert not measure_sets.check(text,prefix+" SELECT r.v AS calendar_year FROM valid r")
    assert not measure_sets.check(text,prefix+" SELECT CAST(v AS INT) AS calendar_year FROM stats")
