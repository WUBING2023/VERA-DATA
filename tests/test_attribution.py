"""Request-only vocabulary and document identity protections, without task IDs."""
from contextlib import closing
import json

import duckdb
import pytest

from nexus.algorithms import attribution
from nexus.algorithms.analyst import plan_and_read


def cases():
    return {
        "letters":{"columns":dict(ticket_id="VARCHAR",body="VARCHAR")},
        "tickets":{"columns":dict(id="VARCHAR", customer_id="VARCHAR")},
        "quotes":{"columns":dict(id="VARCHAR", customer_id="VARCHAR")},
        "breakdown":{"columns":dict(quotation_id="VARCHAR",item="VARCHAR")},
    }


@pytest.mark.parametrize("text",["检查这张工单的办理人是否违规","Did this ticket violate the policy?"])
def test_same_customer_does_not_bind_independent_quotes(text):
    src=cases()
    seen=[]
    def ask(messages):
        seen.append(json.loads(messages[1]["content"])["observed_catalog"])
        return '{"sql":"with q as (select id from quotes) select * from q"}',"stop","local-1"
    def forbidden(_):
        raise AssertionError("checked_select must reject the unstated input before execution")
    answer,trace=plan_and_read(text,src,"",forbidden,ask,attempts=1)
    assert not answer and trace[0]["shape"]["status"]=="unknown_table"
    assert trace[0]["incident_scope"]==dict(primary=["letters"],excluded=["breakdown","quotes"])
    assert len(src)==4 and set(seen[0])=={"letters","tickets"}


def test_direct_links_and_explicit_requests_remain_available():
    src=cases()
    assert not attribution.incident_scope("分析客户报价是否违规",src)
    assert not attribution.incident_scope("这个工单和同一客户报价单有相同违规问题吗",src)
    assert not attribution.incident_scope("How many tickets per department?",src)
    src["quotes"]["columns"]["TicketId"]="VARCHAR"
    assert not attribution.incident_scope("Check a ticket for compliance",src)


@pytest.mark.parametrize("text",['What model robot cleaner I purchased?','the red-22 pump we purchased',
    'the "paper roller" they bought','a product named black tool I ordered',
    "the desk light I ordered without a switch","printer plus filter and paper I bought",
    "the red pump I bought. Exclude the ones without a cover."])
def test_do_not_loosen_exact_names_codes_or_exclusions(text):
    assert not attribution.purchase_spans(text)


@pytest.mark.parametrize("array",[True,False])
def test_probe_cannot_return_words_or_counts_from_store(array):
    request="Show me the optical signal adapter we ordered this spring. Return the identifier."
    with closing(duckdb.connect(":memory:")) as db:
        if array:
            db.execute("create table sales as select ['confidential','OPTICAL','adapter'] as item_terms")
            fields={"item_terms":"VARCHAR[]"}
        else:
            db.execute("create table sales as select 'confidential OPTICAL adapter' as item_description")
            fields={"item_description":"VARCHAR"}
        found=attribution.purchase_terms(db,{"sales":{"columns":fields}},request)
        assert len(found)==1 and set(found[0])=={"table","field","is_list","terms"}
        assert [(request[s:e],v["present"]) for v in found[0]["terms"] for s,e in [v["span"]]]==[
            ("optical",True),("signal",False),("adapter",True)]
        assert "confidential" not in attribution.purchase_guide(request,found)
        assert not attribution.purchase_terms(db,{"sales":{"columns":{"notes":"VARCHAR"}}},request)
