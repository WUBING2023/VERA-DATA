"""No benchmark identifiers, policy IDs, cutoffs or answers are fixtures here."""
import decimal

import duckdb
import pytest

from nexus.algorithms import operating_terms as t, work_evidence as w, work_facts
from nexus.algorithms.fact_catalog import Facts


def speech(text, person="Jan Lee"):
    return {r["factor"]:r["disposition"] for r in w.buyer_evidence(person,text)}


def test_speaker_and_polarity():
    a = "Jan Lee: We require a new boiler. I cannot approve it. Deadline is next week.\n"
    b = "Rae: I can approve it! The price is £600.\n"
    c = "Jan Lee: That works for me."
    assert speech(a+b+c)==dict(Need="supported",Timeline="supported",Authority="opposed",Budget="supported")
    assert speech(a+b+c,"Rae")["Authority"]=="supported"
    assert not speech(a+b+c,"Jan")
    assert speech("Jan Lee: I can approve it.\nJan Lee: I can't approve that.")["Authority"]=="conflict"
    assert speech("Jan Lee: Can I approve this? I am not sure. We have no deadline.")["Timeline"]=="opposed"
    assert speech("Jan Lee: We require a new boiler. Is the budget approved?")["Budget"]=="unknown"
    assert speech("李工：我没有决定权。我们需要更换仪表。", "李工")["Authority"]=="opposed"


def test_speaker_price_requires_actual_handoff():
    assert speech("V: The cost is 10.\nOther: How are you?\nJan Lee: That is fine.")["Budget"]=="unknown"
    assert speech("V: Is the price reasonable?\nJan Lee: That fits.")["Budget"]=="unknown"
    assert speech("V: We can afford the price.\nJan Lee: Thank you.")["Budget"]=="unknown"


def test_stages_temporal_counterexamples():
    proposal=("p","2027-01-01","Completed","Send quote","")
    terms=("m","2027-01-02","Scheduled","Host negotiations","Pricing for our customer")
    contract=("x","2027-01-04","Open","Draft agreement","Notary review")
    assert w.activity_stage([proposal])["task_focus"]=="Quote"
    assert w.activity_stage([proposal,terms]) is None
    assert w.activity_stage([terms,contract,proposal])["task_focus"]=="Negotiation"
    assert w.activity_stage([terms,contract,proposal,proposal]) is None
    assert w.activity_stage([proposal,terms,("x","2026-01-01",*contract[2:])]) is None
    assert w.activity_stage([proposal,terms,("x",None,*contract[2:])]) is None
    assert w.milestone("Cancel price negotiations","", "Open") is None
    assert w.milestone("Prepare signed contract","", "Scheduled") is None
    assert w.activity_stage([("z","2027-01-07","Completed","Contract signed","")])["task_focus"]=="Closed"


def test_discount_economic_scope():
    text="At checkout:\n3% off on orders above €130\n7.5% discount on orders above €700"
    levels=t.discount_bands(text)
    assert t.discount_preview(levels,200,199)==3
    assert t.discount_preview(levels,999,925)==decimal.Decimal("7.5")
    for amounts in [(700,700),(140,120),("bad",50),(30,32),("NaN",0)]:
        assert t.discount_preview(levels,*amounts) is None
    assert not t.discount_bands(text.replace("€700","£700"))
    assert not t.discount_bands(text.replace("7.5%","1%"))
    assert t.discount_preview(t.discount_bands(text+" except orders in January"),200,185) is None
    assert t.discount_preview(t.discount_bands("结算\n订单金额满300元，优惠12%"),400,365)==12


def test_estimate_has_to_exceed_the_high_bound_and_share_service():
    levels=t.service_bands("Deployment","Volume: 4\n2 days\nVolume: 12\n9 days")
    assert len(levels)==2
    message=t.duration_statements(r"Hello.\n\nThe installation should take about 10 to 11 days.")[0]
    assert message["line_no"]==3
    risk=t.duration_review(levels,8,message)
    assert risk["requires_review"] and not risk["exact_volume"] and risk["exceeds_range"]
    assert not t.duration_review(levels,8,dict(message,min_days=8))["exceeds_range"]
    assert not t.duration_review(levels,13,message)
    assert not t.duration_review(levels,9,dict(message,service="delivery"))
    assert not t.duration_review(levels,None,message)
    for msg in ["Does setup take 6 days?", "We used to expect delivery in 3 weeks.",
                "Setup in at least 6 days.", "Response in 2 or 3 business days.", "Delivery in 4 days, installation in 7 days."]:
        assert not t.duration_statements(msg)
    assert not t.service_bands("Installation", "Volume: 4\n3 days\nVolume: 30\n2 days")


@pytest.fixture
def locked():
    with duckdb.connect() as db:
        db.execute("SET enable_external_access=false")
        db.execute("SET lock_configuration=true")
        yield db


def facts(db):
    return Facts(db, {table:{"columns":dict((x[0],x[1]) for x in db.execute(f"DESCRIBE {table}").fetchall())}
                      for (table,) in db.execute("SHOW TABLES").fetchall()})


def test_referral_is_not_a_verdict_and_cannot_inherit_another_quantity(locked):
    db=locked
    db.execute("""create table messages(case_id text,message_id text,agent_id text,order_item_id text,
               message_line int,article_id text,window_status text,exceeds_stated_days bool);
        insert into messages values ('a','m','x','e',4,'k','missing_clock',null),
           ('a','m','x','e',4,'k','interpretation_needed',true),
           ('b','n','z','c',4,'a','within_window',false),
           ('c','l','w','d',2,'q','outside_window',true);
        create table timeline(case_id text,message_id text,agent_id text,order_item_id text,
          message_line int,article_id text,exceeds_range bool, separate_service_offered bool,estimate bool,
          exact_volume bool,requires_review bool);
        insert into timeline values ('a','m','x','e',6,'a',true,true,false,true,false),
                                    ('d','z','i','s',4,'b',true,false,true,true,false)""")
    f=facts(db)
    f.add('case_offer_windows',['messages'],'named','select * from messages')
    f.add('case_service_policy_checks',['timeline'],'timeline','select * from timeline')
    work_facts._case_referrals(f)
    assert db.execute("""select case_id,article_id,review_priority,unresolved,verified_exception
                        from case_review_findings order by 1,2""").fetchall()==[
        ('a','a',None,True,False),('a','k',1,True,False),('b','a',None,False,False),
        ('c','q',1,False,True),('d','b',1,False,False)]


def test_conflict_kept_and_ambiguous_identity_excluded(locked):
    db=locked
    db.execute("""
        create table nx_Lead(Id text, FirstName text,LastName text);
        insert into nx_Lead values ('a','Jan','Lee');
        create table nx_VoiceCallTranscript__c(Id text,LeadId__c text,Body__c text,
                parsed_CreatedDate date,parsed_EndTime__c date);
        insert into nx_VoiceCallTranscript__c values
         ('t1','a','Jan Lee: I have the final say.','2023-02-02',null),
         ('t2','a','Unknown: I can approve.','2024-02-02',null)""")
    f=facts(db)
    work_facts.install(f)
    assert db.execute("select count(*) from call_qualification_evidence where unique_latest").fetchone()==(0,)
    assert len(f.lineage["call_qualification_evidence"]["observations_sha256"])==64


def test_untrusted_observations_are_bound_as_data(locked):
    db=locked
    db.execute("create table parent(i INTEGER)")
    f=facts(db)
    malicious="'); DROP TABLE parent; --"
    f.observations("facts",["parent"],"Labels",{"a":"VARCHAR"},[{"a":malicious}],transform="identity")
    assert db.execute("select * from facts").fetchall()==[(malicious,)]
    assert db.execute("select * from parent").fetchall()==[]
    with pytest.raises(ValueError):
        f.observations("items",["parent"],"Labels",{"a":"VARCHAR; --"},[{"a":"a"}],transform="identity")
