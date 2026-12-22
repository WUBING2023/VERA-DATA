"""The registered reader can run grouped evidence operations within its manifest."""
import pytest
import json

from nexus.harness.documented import answer
from nexus.harness.local_sql import guarded, private_session


def query(sql, *, limit=1, notes=None, seconds=6, max_rows=120, max_chars=10000):
    def ask(messages):
        return json.dumps(dict(sql=sql)), "stop", 1
    with private_session() as db:
        db.execute("create table xs(id varchar, grp varchar, v int)")
        db.execute("create table hidden(k int)")
        db.execute("insert into xs values ('#A','g',2),('#B','g',4),('#C','h',6)")
        db.execute("create macro link_key(value) as ltrim(trim(cast(value as varchar)), '#')")
        return answer(db, {"xs":["id","grp","v"]}, "Return the aggregate.", ask, description="Approved values.",
                      attempts=limit, notes=notes, seconds=seconds, max_rows=max_rows, max_chars=max_chars)


@pytest.mark.parametrize("sql,expected",[
    ("select count(*) from xs where not exists (select 1 from xs where v=3)","3"),
    ("with f AS (select * from xs where v>3) select sum(v) as n from f","10"),
    ("with f(k) AS (select * from (values ('g'),('h')) as lit) "
     "select sum(v) as n from xs x join f on x.grp=f.k","12"),
    ("with f AS (select unnest(['g','h']) as k) select sum(v) as n from xs x join f on x.grp=f.k","12"),
    ("select link_key(id) as label from xs where v=4","B")
])
def test_exact_manifest_and_inner_expressions(sql,expected):
    value,steps,_=query(sql,notes={"xs":"Source-authorized aggregate inputs."})
    assert value==expected and steps[0]["shape"]["status"]=="ok"
    with private_session() as db, pytest.raises(ValueError):
        guarded(db,sql,{"xs":{"columns":{}}})


@pytest.mark.parametrize("sql",[
    "SELECT * FROM xs", "WITH f AS (SELECT * FROM hidden) SELECT k FROM f, xs",
    "WITH xs AS (SELECT id FROM xs), f AS (SELECT * FROM xs) SELECT id FROM f",
    "SELECT COUNT(*) FROM xs WHERE EXISTS (SELECT 1 FROM hidden)",
    "SELECT COUNT(*) FROM xs WHERE EXISTS (SELECT read_text('forbidden.txt'))",
    "SELECT unnest([id]) FROM xs", "SELECT unnest(range(10)) FROM xs",
    "SELECT link_key(concat(id,'x')) FROM xs","SELECT list(id ORDER BY v) FROM xs",
    "SELECT nx_pearson_binary(list(v ORDER BY grp),list(v ORDER BY id)) FROM xs",
    "SELECT nx_pearson_binary(list(v),list(v)) FROM xs",
    "WITH f AS (SELECT * FROM xs,hidden) SELECT v FROM f",
    "WITH f(k) AS (SELECT * FROM (VALUES ((SELECT k FROM hidden)))) SELECT v FROM xs, f",
])
def test_permissions_are_not_inherited_by_child_expressions(sql):
    value,steps,_=query(sql)
    assert not value and steps[0]["shape"]["status"]!="ok"


def test_grouped_binary_stat_requires_matched_order():
    with private_session() as db:
        query1="SELECT nx_pearson_binary(list(v ORDER BY k),list(n ORDER BY k)) AS p FROM aggregates"
        checked,_=guarded(db, query1,{"aggregates":{"columns":{}}},documented_lists=True)
        assert "NX_PEARSON_BINARY" in checked.upper()
        with pytest.raises(ValueError):
            guarded(db, query1,{"aggregates":{"columns":{}}})


@pytest.mark.parametrize("opts",[
    {"seconds":0},{"seconds":39},{"seconds":True},{"max_rows":10001},{"max_chars":-2},{"notes":{"hidden":"x"}},
])
def test_fail_before_sending_a_request_for_invalid_limits(opts):
    with pytest.raises(ValueError):
        query("select count(*) from xs",**opts)


def test_capped_output_is_never_passed_off_as_complete():
    text,steps,_=query("select id from xs",max_rows=2)
    assert not text and steps[0]["shape"]["status"]=="result_truncated"
    text,steps,_=query("select id from xs",max_chars=4)
    assert not text and steps[0]["shape"]["status"]=="result_truncated"
