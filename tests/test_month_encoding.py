"""Verify physical calendar notation without inferring invalid periods."""
from types import SimpleNamespace as NS

import pytest

from nexus.harness.month_encoding import align, profile
from nexus.algorithms.analyst import classify_failure


def measured(values,question="统计8月至10月的实际用电量",field="月份",allowed=True):
    src=NS(labels={"p":field})
    ws=NS(sources={"consumption":src},allow_row_tables=allowed)
    table=NS(fields={"p":NS(namespace=None)},records=[{"data":{"p":v}} for v in values])
    return profile(question,ws,{"consumption":table},{"consumption":"entries"},
                   {"entries":{"columns":{"p":"VARCHAR"}}})


SQL="WITH x AS (SELECT a.p FROM entries a WHERE a.p IN ('8月', '9月', '10月') AND a.kind='8月') SELECT COUNT(*) FROM x"


@pytest.mark.parametrize("values,style,literals", [
    (["2","11",None],"M","'8', '9', '10'"),
    ([8,9,10],"M","'8', '9', '10'"),
    (["07","08","11"],"MM","'08', '09', '10'"),
    (["04月","11月"],"MM月","'08月', '09月', '10月'"),
])
def test_only_month_list_changes(values,style,literals):
    b=measured(values)
    assert b==dict(source="entries",column="p",format=style,start=8,end=10)
    sql,n=align(SQL,b)
    assert n>0 and literals in sql and "a.kind = '8月'" in sql
    assert align(sql,b)==(sql,0)


@pytest.mark.parametrize("values", [
    ["2","03"],["06","07月"],["12","11"],[],["2","13"],["3.5"],["8月","2023-09"],[None,"0"]
])
def test_mixed_non_month_and_undetermined(values):
    assert measured(values) is None


@pytest.mark.parametrize("q", ["比较8月和10月", "统计8至10月不含10月", "按原值统计8至10月", "统计12月至2月",
                                "8月至10月对比3月至5月", "计算第八至第十个月"])
def test_only_single_explicit_range(q):
    assert measured(["08","09"],q) is None


def test_cannot_extend_permissions_or_fill_missing_periods():
    assert measured(["7"],field="科室代码") is None
    assert measured(["7"],allowed=False) is None
    assert classify_failure(ValueError("explicit_columns_required"))=="explicit_columns_required"
    b=measured(["7"])
    for sql in [SQL.replace("entries","other"),SQL.replace("a.p IN","a.kind IN"),
                SQL.replace(" AND "," OR "),SQL.replace("'9月', ",""),
                SQL.replace("a.p IN","a.p NOT IN"),SQL.replace("9月","9th")]:
        assert align(sql,b)==(sql,0)
