"""A unit gets one vote even if an intervening office owns many units."""
import json

import duckdb
import pytest
from nexus.algorithms import analyst, measure_sets


TASK = "先求每个车组的平均耗时，再对有记录的车组等权取平均，按辖区统计。"
STEPS = """WITH crews AS (
 SELECT office, crew, AVG(elapsed) AS time_per_crew FROM events GROUP BY office,crew
), stage AS (SELECT office, AVG(time_per_crew) AS transit FROM crews GROUP BY office)
"""
WRONG = STEPS + """
 SELECT region, AVG(t.transit) AS estimate FROM stage t JOIN routing r USING(office) GROUP BY region
"""
RIGHT = STEPS + """
 SELECT region, AVG(c.time_per_crew) AS estimate FROM crews c JOIN routing r USING(office) GROUP BY region
"""


@pytest.mark.parametrize("request_text", [
    TASK, "按地区汇总，先按每家分院算平均耗时，再对分院等权计算平均值。",
    "Report the unweighted mean of per-crew averages by territory.",
])
def test_extra_level_is_a_property_of_lineage_not_sql_length(request_text):
    assert measure_sets.check(request_text,WRONG) == "extra_equal_weight_level"
    assert measure_sets.check(request_text,RIGHT) is None
    assert measure_sets.check(request_text,WRONG.replace("AVG(t.transit)","AVG(CAST(t.transit AS DOUBLE))")) \
        == "extra_equal_weight_level"
    parallel = "SELECT AVG(x), AVG(y),AVG(z) FROM independent_measures"
    assert not measure_sets.check(request_text,parallel)


@pytest.mark.parametrize("other", [
    "先求每个车组的平均耗时，再对车组等权取平均，最后按辖区计算各分部平均值。",
    "先求每个车组的平均耗时，再按部门逐层求平均。",
    "Weigh each branch equally after averaging per team.",
    "What are the average delays by territory?",
])
def test_explicit_or_ambiguous_hierarchy_is_not_rewritten(other):
    assert measure_sets.check(other,WRONG) is None


def test_imbalance_changes_the_answer_and_headroom_is_preserved_for_repair():
    catalog = {"events":{"columns":{"office":"VARCHAR","crew":"INTEGER","elapsed":"DOUBLE"}},
               "routing":{"columns":{"office":"VARCHAR","region":"VARCHAR"}}}
    with duckdb.connect(":memory:") as conn:
        conn.execute("""CREATE TABLE events AS SELECT * FROM (VALUES
            ('a',1,0),('a',1,0),('a',2,12),('b',1,30)) t(office,crew,elapsed);
            CREATE TABLE routing AS SELECT * FROM (VALUES ('a','E'),('b','E')) t(office,region)""")
        assert conn.execute(WRONG).fetchall() == [("E",18.0)]
        assert conn.execute("SELECT AVG(elapsed) FROM events").fetchone() == (10.5,)
        sent, run = [], []
        def read(sql):
            run.append(sql)
            return conn.execute(sql).fetchall(), {"sql":sql,"shape":{"status":"ok","rows":"one","column_count":2}}
        def ask(messages):
            sent.append(messages[-1]["content"])
            return json.dumps({"sql": (WRONG,RIGHT)[len(sent)-1]}),"stop","local"
        value,steps = analyst.plan_and_read(TASK,catalog,"",read,ask,attempts=2,audit=False)
        assert value == [("E",14.0)]
        assert len(run) == 1 and [s["shape"]["status"] for s in steps] == ["extra_equal_weight_level","ok"]
        assert "intermediate" in sent[1] and "14.0" not in sent[1]
