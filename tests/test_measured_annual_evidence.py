"""Exposure of aggregate shape must not imply access to entity identifiers or values."""
import json

import duckdb
import pytest

from nexus.algorithms import analyst, measure_sets, temporal_series
from nexus.harness.local_sql import guarded, private_session

Q = "Which codes at level 6 had a peak EMA of annual jobs in 2021 with alpha 0.6?"
CAT = {"flows": {"columns": {"unit_code": "VARCHAR", "event_year": "INTEGER",
                            "job_count": "BIGINT", "unit_level": "INTEGER"}}}


@pytest.mark.parametrize("extra,unique", [("", True), (", ('protected',2021,5,6)", False)])
def test_observed_pair_grain_is_measured_at_level_without_a_result_or_identifier(extra, unique):
    with duckdb.connect() as db:
        db.execute("CREATE TABLE flows(unit_code text,event_year integer,job_count bigint,unit_level integer)")
        db.execute("INSERT INTO flows VALUES ('protected',2019,51,6), ('protected',2021,89,6), "
                   "('protected',2021,145,2)" + extra)
        temporal_series.register(db)
        def ask(messages):
            user = json.loads(messages[1]["content"])
            roles = user["observed_catalog"]["flows"]["measured_roles"]
            assert roles["at_most_one_row_per_series_and_year"] is unique
            assert "protected" not in json.dumps(messages) and "145" not in json.dumps(messages)
            assert set(roles)=={"at_most_one_row_per_series_and_year","level_column",
                                "count_column","series_column","year_column"}
            plan = {k:v for k,v in roles.items() if k.endswith("_column")}
            return json.dumps(dict(plan,table="flows",level=6,peak_year=2021,alpha=.6)), "stop", "test"
        def read(sql):
            return db.execute(sql).fetchall(), {"shape": {"column_count":1,"status":"ok","rows":1}}
        answer, steps = analyst.plan_and_read(Q, CAT, "", read, ask, rules=temporal_series.HELP,
                                            count_probe=lambda sql:db.execute(sql).fetchone()[0])
        assert answer == [("protected",)] and steps[0]["selected"]
        assert "measured_roles" not in CAT["flows"]


def test_explicit_refusal_is_preserved():
    requested=[]
    def ask(messages):
        requested.append(1)
        return '{"abstain":true}', "stop", "test"
    ans,steps = analyst.plan_and_read(Q, CAT, "", lambda _: pytest.fail("not permitted"), ask,
                                    rules=temporal_series.HELP,count_probe=lambda _:0)
    assert ans is None and requested==[1] and steps[0]["shape"]["status"]=="abstained"


def test_no_generated_range_and_no_weaker_reader():
    sql = """WITH years AS (
        SELECT x.unit_code,t.yr, x.job_count FROM flows x,
        LATERAL (SELECT UNNEST(RANGE(2019,2024)) AS yr) t
    )
    SELECT unit_code,nx_ema_peak(yr,job_count,0.6) FROM years GROUP BY unit_code"""
    assert measure_sets.check(Q,sql,grouped_series=True)=="expanded_year_grid"
    assert not measure_sets.check(Q,sql)
    assert not measure_sets.check("Total jobs in each year",sql,grouped_series=True)
    with private_session() as session:
        with pytest.raises(ValueError,match="unsafe_query"):
            guarded(session,sql,CAT,documented_lists=True)
    plain = "SELECT unit_code,nx_ema_peak(event_year,job_count,.6) FROM flows GROUP BY unit_code"
    assert not measure_sets.check(Q,plain,grouped_series=True)
