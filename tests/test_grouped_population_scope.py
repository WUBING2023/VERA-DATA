"""A group ID alone cannot transfer a subset predicate to a global count."""
import pytest

from nexus.algorithms.measure_sets import check


CAT={
    "shipments":{"columns":{"hub":"TEXT","weight":"INT","region":"TEXT","sent_on":"DATE"}},
    "owners":{"columns":{"hub":"TEXT","region":"TEXT"}},
    "totals":{"columns":{"hub":"TEXT","week_id":"TEXT","kg":"BIGINT"},
              "aggregation":{"relations":["shipments"],"omitted":["region","sent_on"]}},
}
Q="仅统计四月仓库发货重量。"
FILTER="WITH population AS (SELECT DISTINCT hub FROM shipments WHERE region = 'West') "
WRONG=FILTER+"SELECT t.hub, t.kg FROM totals t JOIN population s ON t.hub=s.hub"


@pytest.mark.parametrize("sql",[
    WRONG,
    WRONG.replace("region = 'West'", "sent_on < DATE '2025-05-01'"),
    WRONG.replace("SELECT t.hub, t.kg FROM totals t",", b AS (SELECT hub, kg FROM totals) SELECT t.hub, t.kg FROM b t"),
    "WITH summary AS (SELECT hub,SUM(weight) AS kg FROM shipments GROUP BY hub),"
    " s AS (SELECT DISTINCT hub FROM shipments WHERE region='West') "
    "SELECT a.hub,a.kg FROM summary a JOIN s ON a.hub=s.hub",
])
def test_scope_cannot_be_recovered_from_group_keys(sql):
    assert check(Q,sql,catalog=CAT)=="rollup_scope_loss"


@pytest.mark.parametrize("sql",[
    "SELECT hub,SUM(weight) FROM shipments WHERE region='West' GROUP BY hub",
    WRONG.replace("FROM shipments","FROM owners"),
    WRONG.replace("region =", "hub ="),
    "SELECT * FROM totals",
    FILTER+"SELECT * FROM totals",
    "WITH unused AS ("+WRONG+") SELECT COUNT(*) FROM shipments",
    "WITH named AS (SELECT hub,SUM(weight) AS kg FROM shipments WHERE region='West' GROUP BY hub) "
    "SELECT n.hub,kg FROM named n JOIN owners o ON n.hub=o.hub",
])
def test_other_tables_scope_and_filtered_detail_are_allowed(sql):
    assert check(Q,sql,catalog=CAT) is None


def test_comparison_with_population_requested():
    assert check("对比四月和全年总体",WRONG,catalog=CAT) is None
