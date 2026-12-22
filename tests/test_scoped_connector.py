"""A declared local ID cannot be promoted to a global one by dropping a CTE field."""
import json
import pytest

from nexus.harness.documented import answer
from nexus.harness.local_sql import private_session


TABLES = {"repairs": ["yard", "ticket", "bay"], "events": ["eid", "shop", "ref"]}
NOTICE = {
    "repairs": dict(verified_keys=["yard", "ticket"],
                    declared_namespaces={"yard": "shop", "ticket": "order"}),
    "events": dict(verified_keys=["eid"],
                   declared_namespaces={"shop": "shop", "ref": "order", "eid": "event"})
}
CORRECT = """
WITH done AS (SELECT shop, ref FROM events GROUP BY shop, ref HAVING COUNT(*) >= 2)
SELECT bay, COUNT(*) FROM repairs r JOIN done d
ON r.yard = d.shop AND r.ticket = d.ref GROUP BY bay ORDER BY bay
"""
WRONG = """
WITH done AS (SELECT ref AS local_id FROM events GROUP BY ref HAVING COUNT(*) >= 2),
bays AS (SELECT ticket AS tid, bay FROM repairs)
SELECT bay,COUNT(*) FROM bays b JOIN done d ON b.tid = d.local_id GROUP BY bay ORDER BY bay
"""
REQUEST = "How many repairs had two or more events, by bay? Ticket numbers restart at each yard."


def session_run(sqls, notice=NOTICE):
    prompts = []

    def ask(messages):
        prompts.append(json.dumps(messages))
        return json.dumps({"sql":sqls[len(prompts)-1]}), "stop", "offline"

    with private_session() as db:
        db.execute("CREATE TABLE repairs AS SELECT * FROM (VALUES "
                   "('K',1,'bay_one'),('W',1,'bay_two'),('K',2,'bay_one')) t(yard,ticket,bay)")
        db.execute("CREATE TABLE events AS SELECT * FROM (VALUES "
                   "(10,'K',1),(20,'K',1),(30,'K',2),(40,'W',1)) t(eid,shop,ref)")
        result = answer(db, TABLES, REQUEST, ask, description=json.dumps(notice), attempts=len(sqls))
    assert all("bay_one" not in p and "bay_two" not in p for p in prompts)
    return result


@pytest.mark.parametrize("bad", [
    WRONG, CORRECT.replace("r.yard = d.shop AND ", ""),
    CORRECT.replace(" AND ", " OR "),
    CORRECT.replace("r.ticket = d.ref", "r.ticket = d.ref OR 1=1"),
])
def test_partial_parent_is_vetoed_before_result_and_repair_is_accepted(bad):
    value, audit, proof = session_run([bad, CORRECT])
    assert value == "bay_one | 1"
    assert proof["scoped_identifiers"] == [{"repairs":["yard", "ticket"], "events":["shop", "ref"]}]
    assert audit[0]["shape"]["status"] == "identity_scope" and not audit[0]["proof"]
    assert audit[1]["shape"]["status"] == "ok"


def test_nonmembership_uses_both_key_components_and_records_the_actual_query():
    sql = """SELECT r.bay, COUNT(*) FROM repairs r WHERE NOT EXISTS (
        SELECT 1 FROM events e WHERE e.shop=r.yard AND r.ticket=e.ref AND e.eid<25)
        GROUP BY r.bay ORDER BY r.bay"""
    value, steps, _ = session_run([sql.replace("e.shop=r.yard AND ", ""),sql])
    assert steps[0]["shape"]["status"] == "identity_scope"
    assert steps[1]["shape"]["status"] == "ok"
    assert "NOT EXISTS" in steps[1]["proof"]["sql"]
    assert value == "bay_one | 1\nbay_two | 1"


def test_repeating_only_lossy_keys_cannot_return_accepted_result():
    value, history, _ = session_run([WRONG, WRONG])
    assert not value and len(history)==2
    assert all(item["shape"]["status"]!="ok" for item in history)


def test_unused_relationship_does_not_force_a_join():
    text, audit, _ = session_run(["SELECT COUNT(*) FROM repairs"])
    assert text == "3" and audit[0]["shape"]["status"]=="ok"


def test_one_to_one_projection_can_reverse_the_order_of_the_same_two_fields():
    from nexus.harness.documented import _manifest
    catalog = {name:{"columns":cols} for name,cols in TABLES.items()}
    notice = {**NOTICE,"events": {**NOTICE["events"],"verified_keys":["ref","shop"]}}
    _, bindings, _ = _manifest(catalog, json.dumps(notice))
    assert bindings == [{"repairs":["yard","ticket"],"events":["shop","ref"]}]


def test_contract_cannot_invent_an_unprojected_key():
    unapproved = {**NOTICE, "repairs": {**NOTICE["repairs"], "verified_keys":["yard","privileged"]}}
    with pytest.raises(ValueError, match="identity_manifest_mismatch"):
        session_run([CORRECT], unapproved)


def test_plain_catalog_has_no_implicit_relationship():
    answer_text, _, proof = session_run([CORRECT], {t: "fields" for t in TABLES})
    assert answer_text == "bay_one | 1" and "scoped_identifiers" not in proof


@pytest.mark.parametrize("term",["指数移动平均", "指数滑动平均", "指数加权平均"])
def test_count_series_measures_the_same_annual_grain_in_a_registered_projection(term):
    notice = {"books": dict(verified_keys=["serial"], declared_namespaces={"c":"branch","serial":"call"},
                           business_labels={"c":"分馆代码","y":"填报年度","x":"借阅数量",
                                            "d":"机构层级","serial":"流水号"})}
    question = ("机构层级 3 的分馆按年汇总借阅量后计算" + term +
                "，当年权重 50%，首年为初值，缺年按零。峰值在 2019 年的分馆代码有哪些？")
    def ask(messages):
        data = json.dumps(messages)
        assert "measured_roles" in data and "sensitive" not in data
        return json.dumps(dict(table="books",series_column="c",year_column="y",count_column="x",
                               level_column="d",level=3,alpha=0.5,peak_year=2019)), "stop", "offline"
    with private_session() as db:
        db.execute("CREATE TABLE books AS SELECT * FROM (VALUES "
                   "(1,2017,'sensitive',3,10),(2,2019,'sensitive',3,8),(3,2019,'sensitive',3,9),"
                   "(4,2017,'elsewhere',3,10),(5,2019,'elsewhere',3,15),(6,2019,'elsewhere',2,30)) "
                   "t(serial,y,c,d,x)")
        value, trace, _ = answer(db, {"books":["serial","y","c","d","x"]}, question, ask,
                                 description=json.dumps(notice), attempts=1)
    # At 15 in 2019 the second branch ties with 2017 and keeps the earlier peak.
    assert value == "sensitive" and trace[0]["selected"]
