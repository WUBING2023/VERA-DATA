"""Cross-schema regressions on declared identities and safe measure scope."""
import json
import duckdb
import pytest
from nexus.algorithms import analyst, answer_grain, relation_proof


def market():
    return {"ledger":{"columns":dict.fromkeys(["serial","nickname","area","start"],"VARCHAR"),
                      "market_roles":dict(symbol="serial",caption="nickname",period="start")}}


def test_trace_the_public_symbol_in_the_answer_not_only_in_sorting():
    daily=market()
    daily["ledger"]["market_roles"].pop("period")
    checks=answer_grain.for_request("Which are the top two funds? Include the exchange.",daily)
    assert checks.symbol=="serial"
    q=("WITH s AS (SELECT serial AS ticker, nickname, area FROM ledger), "
       "p AS (SELECT ticker AS code, nickname, area FROM s) ")
    assert not checks.check(q+"SELECT code AS answer, area FROM p ORDER BY nickname")
    for candidate in ("SELECT area, nickname FROM p ORDER BY code",
                      "SELECT area, nickname AS serial FROM p",
                      "SELECT area, lower(code) AS serial FROM p",
                      "SELECT 'code' AS serial FROM p",
                      "SELECT nickname FROM ledger"):
        assert checks.check(q+candidate)=="missing_public_symbol"
    assert not checks.check("SELECT l.serial FROM ledger l")
    assert not checks.check("SELECT h.s FROM (SELECT serial s FROM ledger) h")


@pytest.mark.parametrize("q",[
    "List only the names of the top 3 indices.",
    "Identify the best performing funds without exposing any identifier.",
    "Which two funds performed best? Omit tickers.",
    "列出前三个指数的名称及所在地。",
    "哪些指数收盘价最低？不要输出代码。",
    "哪些基金收益率最高？仅需市场。",
    "How many funds were listed in the top ten?",
    "Which stocks have the best returns? Return exactly 2 columns.",
    "Which country has the highest mean closing value across all indices?",
    "List the top two markets by index returns.",
    "Which quarter had the best returns across portfolios?",
    "比较指数当日的收益率，列出最高的三个市场。",
    "哪个市场的基金平均价格最高？",
    "List the top five households by income.",
])
def test_explicit_projection_and_private_identifiers_take_priority(q):
    daily=market()
    daily["ledger"]["market_roles"].pop("period")
    assert not answer_grain.for_request(q,daily)
    assert not answer_grain.for_request("Which are the top 2 indices?",daily,allow_extra=False)


@pytest.mark.parametrize("q",[
    "Which are the top two funds?",
    "Show the three highest-ranked mutual funds.",
    "Which 12 securities had the lowest risk?",
    "Which instruments have the best returns?",
    "按收盘价排名，哪五个指数最高？",
    "列出前三只基金及其归属市场。",
    "哪些基金的收盘价最低？",
])
def test_explicit_instrument_subject_keeps_public_identity(q):
    daily=market()
    daily["ledger"]["market_roles"].pop("period")
    assert answer_grain.for_request(q,daily).symbol=="serial"


def test_cannot_promote_internal_keys_or_ambiguous_columns_to_public():
    for labels in ({"id":"账户编号","n":"指数名称"},{"id":"index_code","n":"指数名称"},
                   {"id":"公开交易代码","a":"公开交易代码","n":"指数名称"},
                   {"secret":"公开交易代码","n":"指数名称"},{"id":"公开交易代码","n":"姓名"}):
        assert answer_grain.public_quote(labels,["a","n","id"]) is None
    roles=answer_grain.public_quote({"a":"Public ticker","b":"Index name","px":"Closing price"},["a","b","px"])
    assert roles==dict(symbol="a",caption="b",price="px")


def test_default_filter_is_not_a_fixed_inception_cohort():
    assert not answer_grain.for_request("List the best performing funds by daily closing price.",market())
    base="Find recurring monthly investments in all funds since 2015."
    scoped=answer_grain.for_request(base,market())
    assert scoped.since=="start"
    assert scoped.check("SELECT serial FROM ledger WHERE start=DATE '2015-01-01'")=="single_vintage"
    assert scoped.check("SELECT serial FROM ledger WHERE DATE '2015-01-01' = start")=="single_vintage"
    assert not scoped.check("SELECT serial FROM ledger WHERE start>=DATE '2015-01-01'")
    assert not scoped.check("SELECT serial FROM ledger WHERE start=(SELECT min(start) FROM ledger)")
    assert not answer_grain.for_request(base+" Require a full period.",market())
    assert not answer_grain.for_request("List all investments on the first trading day of 2015.",market())


def test_equal_cash_is_not_equal_shares():
    c={"quotes":{"market_roles":{"symbol":"s","caption":"n","price":"price"}}}
    checks=answer_grain.for_request("每月对各指数等额买入，计算收益率",c)
    assert checks.check("SELECT count(*)*max(price)/sum(price)-1 FROM quotes")=="not_equal_cash"
    assert not checks.check("SELECT sum(1.0/price)*max(price)/count(*)-1 FROM quotes")
    assert not answer_grain.for_request("每月对各指数等量买入，计算收益率",c)


def test_explicit_aggregation_contract_respects_equal_entity_weight():
    assert not answer_grain.measured_totals({"a":"观测值合计","n":"有效评分数"},["a","n"])
    pair=answer_grain.measured_totals({"a":"观测值合计","n":"有效观测数"},["a","n"])
    assert pair==("a","n")
    c={"rollup":{"pooled_measure":pair}}
    assert not answer_grain.for_request("各站的平均值是多少？",c)
    assert not answer_grain.for_request("先按站点求每次测量的平均值，再按站点等权平均。",c)
    check=answer_grain.for_request("按有效观测数加权，平均值是多少？",c)
    assert check.check("SELECT avg(a*1.0/nullif(n,0)) FROM rollup")=="mean_of_groups"
    assert check.check("WITH k AS (SELECT a/n AS v FROM rollup) SELECT avg(v) FROM k")=="mean_of_groups"
    assert not check.check("SELECT sum(a)/nullif(sum(n),0) FROM rollup")
    c["rollup"]["default_observation"]="rating"
    assert not answer_grain.for_request("Average the mean rating of each store equally.",c)
    default=answer_grain.for_request("Report the mean score across branches.",c)
    assert default.check("SELECT AVG(local) FROM (SELECT AVG(value) local FROM rollup GROUP BY k)")=="mean_of_groups"
    assert not default.check("SELECT avg(k) FROM raw_rows")
    assert not default.check("SELECT sum(a)/sum(n) FROM rollup")


def test_explicit_origin_cannot_be_proven_by_an_unused_cte():
    sources={"dispatch":{"row_origin":"parcels"},"templates":{"row_origin":"samples"}}
    a=answer_grain.for_request('Use the ID in the "parcels" table.',sources)
    assert a.check("WITH dead AS (SELECT id FROM dispatch) SELECT id FROM templates")=="wrong_record_origin"
    assert not a.check("WITH scope AS (SELECT id FROM dispatch) SELECT id FROM scope")
    assert a.check("SELECT id FROM dispatch UNION ALL SELECT id FROM templates")=="wrong_record_origin"
    assert not a.check("SELECT id FROM dispatch UNION ALL SELECT code FROM dispatch")
    assert not answer_grain.for_request("Compare parcels table with samples table.",sources)
    assert not answer_grain.for_request("Rank parcel observations.",sources)
    assert not answer_grain.for_request("Do not use the parcels table.",sources)


def test_fanout_check_is_measured_and_does_not_sum_distinct_values():
    sql=("WITH batch AS (SELECT depot, receipt AS doc FROM shipments WHERE day > 1), "
         "scores AS (SELECT s.depot, SUM(s.cash) total FROM shipments s JOIN batch b "
         "ON s.receipt=b.doc AND b.depot=s.depot GROUP BY s.depot) SELECT depot FROM scores ORDER BY total DESC")
    catalog={"shipments":{}}
    with duckdb.connect() as db:
        db.execute("CREATE TABLE shipments(depot VARCHAR,receipt INT,day INT,cash INT)")
        db.execute("INSERT INTO shipments VALUES ('K',3,2,5),('J',3,4,12),('K',3,1,2)")
        count=lambda statement:db.execute(statement).fetchone()[0]
        assert not relation_proof.repeated_filter(sql,catalog,count)
        db.execute("INSERT INTO shipments VALUES ('K',3,2,5)")
        hit=relation_proof.repeated_filter(sql,catalog,count)
        assert hit==dict(source="shipments",filtered_keys=["doc","depot"],repeated_groups=1)
        assert not relation_proof.repeated_filter(sql.replace("SELECT depot, receipt","SELECT DISTINCT depot, receipt"),catalog,count)
        assert not relation_proof.repeated_filter(sql.replace("SUM(s.cash)","COUNT(s.cash)"),catalog,count)
        assert not relation_proof.repeated_filter(sql.replace("s.receipt=b.doc","s.receipt<>b.doc"),catalog,count)
        assert not relation_proof.repeated_filter(sql.replace("JOIN batch","LEFT JOIN batch"),catalog,count)
        assert not relation_proof.repeated_filter(sql.replace("FROM shipments WHERE","FROM other_table WHERE"),catalog,count)
        assert not relation_proof.repeated_filter(sql.replace("s.receipt=b.doc","s.day=b.doc"),catalog,count)


def test_checked_repair_retries_in_the_same_budget():
    bad="WITH r AS (SELECT id FROM detail WHERE k>0) SELECT SUM(l.val) FROM detail l JOIN r d ON l.id=d.id"
    good="SELECT SUM(val) FROM detail WHERE k>0"
    plans=iter([bad,good])
    prompts=[]
    def ask(messages):
        prompts.append(messages[-1]["content"])
        return json.dumps(dict(sql=next(plans))),"stop",str(len(prompts))
    with duckdb.connect() as db:
        db.execute("CREATE TABLE detail AS SELECT * FROM (VALUES (1,1,5),(1,1,5),(2,0,8)) AS a(id,k,val)")
        def run(sql):
            assert sql==good
            return db.execute(sql).fetchone()[0],dict(sql=sql,shape={"status":"ok","column_count":1,"rows":1})
        answer,trace=analyst.plan_and_read("Add line costs for qualifying receipts",{"detail":{
            "columns":dict.fromkeys(["id","k","val"],"INTEGER")}},"",run,ask,attempts=2,audit=False,
            count_probe=lambda q:db.execute(q).fetchone()[0])
        assert answer==10 and trace[0]["shape"]["status"]=="repeated_filter"
        assert trace[0]["repeated_filter"]["repeated_groups"]==1 and trace[1]["selected"]
        assert "repeated_groups" not in prompts[1] and "repeated_filter" in prompts[1]
