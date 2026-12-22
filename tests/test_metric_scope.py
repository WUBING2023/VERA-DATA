"""Synthetic, non-benchmark requests with reversed policies and renamed inputs."""
import json

import pytest

from nexus.algorithms import metric_scope as rules
from nexus.algorithms.analyst import plan_and_read
from nexus.algorithms.prose import directory
from nexus.harness.local_sql import private_session


@pytest.mark.parametrize(("prompt","opposite","flag"), [
    ("Show all late trains and the overall count", "Show late trains without a total count", "detail_and_total"),
    ("列出入库明细，同时给出总数","列出入库明细，不要总数","detail_and_total"),
    ("Which outlet has the highest mean delay among regions with at least 5 different orders?",
     "Mean delay with a minimum of 5 distinct outlets weighted equally", "eligible_entities"),
    ("Show average turnaround of tickets in June", "Turnaround of tickets opened in June","completion_cohort"),
    ("过去两个月经手的单据中哪些发生了转派","统计历史累计经手和转派","assignment_window"),
    ("Top 2 teams with more home than away games this season",
     "Top 2 teams with more home than away games ranked by attendance","net_advantage"),
    ("Which instrument had the lowest error and what tags describe it?",
     "Which category had the most members?", "all_memberships"),
    ("Within approved teams which fraction of their documents mention heat?",
     "What proportion of records contain an unknown value?", "observed_content"),
])
def test_explicit_alternate_never_inherits_default(prompt,opposite,flag):
    assert flag in rules.requirements(prompt)
    assert flag not in rules.requirements(opposite)


def test_deictic_us_region_is_scoped_and_conflicts_fail_closed():
    assert directory("Our Fort Worth, TX branch is open.","")["location_city"] == "Fort Worth"
    assert directory("This is a sentence about Paris, TX.","")["location_state"] is None
    assert directory("This Dover, DE clinic was previously in Austin, TX.","")["location_state"] is None


def test_secondary_labels_are_attached_only_after_the_winner():
    flags=("all_memberships",)
    assert rules.inspect(flags, "select p.id,t.label from p join t using(id) order by p.score desc limit 1")==flags
    assert not rules.inspect(flags, "with w as (select id from p order by score desc limit 1) "
                                    "select w.id,t.label from w join t using(id)")


def test_weighted_denominator_check_survives_aliases():
    flags=("eligible_entities",)
    assert rules.inspect(flags,"with a as (select location, AVG(speed) mean_x from traffic group by 1) "
                                "select avg(mean_x) from a")==flags
    assert not rules.inspect(flags,"select location,avg(speed) from traffic group by 1 having count(distinct car)>=3")


def test_missing_requested_total_requires_bounded_repair():
    requests=[]
    calls=iter(["SELECT item FROM batches", "SELECT item,COUNT(*) OVER () AS n FROM batches ORDER BY item"])
    def ask(messages):
        requests.append(messages[-1]["content"])
        return json.dumps({"sql":next(calls)}),"stop",len(requests)
    with private_session() as db:
        db.execute("create table batches as select * from (values (106),(220)) b(item)")
        def reader(sql):
            rows=db.execute(sql).fetchall()
            return rows,{"sql":sql,"shape":{"status":"ok","column_count":len(rows[0])}}
        result,trace=plan_and_read("List the batches and report the total number",
                {"batches":{"columns":{"item":"INTEGER"}}},"",reader,ask,attempts=2,audit=False)
    assert result==[(106,2),(220,2)]
    assert trace[0]["shape"]["status"]=="missing_requested_total" and trace[-1]["selected"]
    assert "106" not in requests[1] and "220" not in requests[1]
