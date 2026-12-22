"""Offline tests on small synthetic stores. No official question, scorer or credential is read."""
import json

import pytest

from nexus.algorithms import analyst, evidence, probe_feedback, prose, publication_roles, temporal_series
from nexus.harness.local_sql import guarded, private_session


@pytest.mark.parametrize("clock,target",[
    ("Nov. 2nd, 2004", "2004-11-02"), ("27th of March, 2001","2001-03-27"),
    ("2020 on Feb 29th","2020-02-29"),("2023-09-01","2023-09-01"),
    ("29 Feb 2001",None), ("2023-02-39",None),("on 13/04/2018",None), ("",None)])
def test_publication_dates(clock,target):
    day=publication_roles.event_date(clock)
    assert (day.isoformat() if day else None)==target


def test_identity_ambiguity_is_not_chosen():
    text="In XX, the application (ID XX-42-A) is owned by OTHER and has publication no. XX-1-A."
    assert publication_roles.identity(text)==("XX-1-A","XX","OTHER")
    assert publication_roles.identity(text+" publication no. XX-2-C.")==(None,"XX",None)
    assert publication_roles.identity("A owns an application (ID YY-999).")==(None,"YY",None)


def test_publication_levels_links_and_siblings_in_an_empty_network():
    pytest.importorskip("pyarrow")
    with private_session() as db:
        db.execute("CREATE TEMP TABLE tax (symbol VARCHAR, parents VARCHAR, level DOUBLE, titleFull VARCHAR)")
        db.executemany("INSERT INTO tax VALUES (?,?,?,?)",[("P","[]",1,"Parent"),("P1",'["P"]',2,"First"),
                                                        ("P2",'["P"]',2,"Second")])
        db.execute("""CREATE TEMP TABLE docs(Patents_info VARCHAR, filing_date VARCHAR,
                       grant_date VARCHAR, publication_date VARCHAR,cpc VARCHAR,citation VARCHAR)""")
        db.executemany("INSERT INTO docs VALUES (?,?,?,?,?,?)",[
            ("West holds the XX patent application (ID XX-24-A), with publication number XX-1-X.",
             "21st Aug 2010","Feb 19th, 2012",None,
             '[{"code":"P1","first":true},{"code":"P2","first":true},{"code":"P1","first":true}]',
             '[{"publication_number":"XX-2-X"},{"publication_number":"XX-2-X"},{"publication_number":"GONE"}]'),
            ("East owns the XX patent application (ID XX-25-A), with publication number XX-2-X.",
             "21st June 2010",None,None,
             '[{"code":"P2","first":true},{"code":"P1","first":false}]',"[]")])
        catalog={name:dict(columns={r[0]:r[1] for r in db.execute("DESCRIBE "+name).fetchall()}) for name in ("docs","tax")}
        observed,report=evidence.prepare_relations(db,catalog,roles=True)
        assert db.execute("SELECT group_code,count(*) FROM nx_primary_groups GROUP BY 1 ORDER BY 1").fetchall()==[
            ("P",2),("P1",1),("P2",2)]
        assert db.execute("SELECT citing_assignee,cited_assignee FROM nx_citations").fetchall()==[("West","East")]
        assert db.execute("SELECT count(grant_on) FROM nx_documents").fetchone()==(1,)
        assert report["views"]["nx_primary_groups"]["counts"]["records"]==2
        assert "nx_doc_class" not in observed and "nx_doc_refs" not in observed
        with pytest.raises(ValueError,match="unknown_table"):
            guarded(db,"SELECT record_key FROM nx_doc_class", observed)


def test_annual_peak_ties_gaps_and_scope():
    with private_session() as db:
        temporal_series.register(db)
        db.execute("""CREATE TEMP TABLE production AS SELECT * FROM
         (VALUES ('N',2016,2),('N',2018,3),('S',2020,2),('S',2021,2),
                 ('W',2018,2),('W',2016,2),('W',2018,3),('W',2017,NULL)) AS q(region,yr,n)""")
        statement="SELECT region,nx_ema_peak(yr,n,0.5) AS peak FROM production GROUP BY region ORDER BY region"
        sql,_=guarded(db,statement,{"production"})
        assert db.execute(sql).fetchall()==[("N",2016),("S",2020),("W",2018)]
        with pytest.raises(ValueError,match="unsupported_function"):
            guarded(db,"SELECT nx_series_peak_impl(n,0.3) FROM production",{"production"})
    for rows,rate in [([(10000,1)],.2), ([(2021,.5)],1), ([(2023,-1)],.3), ([(2020,9)],0)]:
        with pytest.raises(ValueError):
            temporal_series.peak_year([dict(yr=y,amount=n) for y,n in rows],rate)


def test_table_only_probe_never_reveals_source_cells():
    with private_session() as db:
        db.execute("CREATE TABLE flags(status VARCHAR, serial VARCHAR)")
        db.execute("INSERT INTO flags VALUES ('ApProveD ', 'MY-PRIVATE-ID')")
        catalog={"flags":{"columns":{"status":"VARCHAR"}}}
        def probe(sql):
            return probe_feedback.explain_empty(db,catalog,"Count approved or cancelled events",sql)
        tests=probe("SELECT status FROM flags f WHERE status='approved'")
        assert tests==[{"table":"flags","column":"status","diagnosis":"case_or_space_difference"}]
        assert "approved" not in json.dumps(tests).lower()
        assert not probe("SELECT status FROM flags WHERE status='private-guess'")
        assert not probe("SELECT serial FROM flags WHERE serial='approved'")
        assert not probe("WITH f AS (SELECT status FROM flags) SELECT status FROM f WHERE status='approved'")
        tests=probe("SELECT status FROM flags AS f WHERE f.status='cancelled'")
        assert tests[0]["diagnosis"]=="no_exact_or_folded_filter_hit"


def test_no_rows_feedback_survives_exact_retry_before_recovery():
    queries=iter(["SELECT status FROM flags WHERE status='approved'"]*2+[
        "SELECT status FROM flags WHERE lower(trim(status))='approved'"])
    instructions=[]
    catalog={"flags":{"columns":{"status":"VARCHAR"}}}
    def ask(msg):
        instructions.append(json.loads(msg[-1]["content"]))
        return json.dumps({"sql":next(queries)}),"stop",str(len(instructions))
    def reader(query):
        status="ok" if "trim" in query else "no_rows"
        return [[1]] if status=="ok" else [],dict(sql=query,shape={"status":status})
    info=[dict(table="flags",column="status",diagnosis="case_or_space_difference")]
    result,steps=analyst.plan_and_read("Approved",catalog,"",reader,ask,diagnose=lambda s:info)
    assert result==[[1]] and steps[-1]["selected"]
    assert instructions[-1]["filter_checks"]==info==instructions[-2]["filter_checks"]
    assert instructions[-1]["repeated_problem"]=="no_rows"


def test_directory_list_parsing_uses_local_cues():
    assert prose.enumerated_labels("Near Bay Road, this facility offers services including "
             "Metal Work, Car Repair, and Tools & Hardware to meet the community's needs.")==[
             "Car Repair","Metal Work","Tools & Hardware"]
    assert prose.enumerated_labels("Located at 483 Free Street in Ocean City, MD.")==[]
    assert prose.enumerated_labels("Center offering services in Robotics. Also services in Carpentry.")==[]
    assert prose.repository("The project flow-rail is hosted on GitHub under the organization tools.")["repository"]=="tools/flow-rail"


def test_unique_role_probe_requires_real_overlap_and_a_unique_source():
    from nexus.algorithms.role_dictionary import measured_roles
    with private_session() as db:
        db.execute("CREATE TABLE labels AS SELECT * FROM (VALUES ('A'),('B')) x(repository)")
        db.execute("CREATE TABLE rights AS SELECT * FROM (VALUES ('A'),('Q')) x(ProjectName)")
        catalog={"labels":{"columns":{"repository":"VARCHAR"}},"rights":{"columns":{"ProjectName":"VARCHAR"}}}
        info={"edges":[]}
        measured_roles(db,catalog,info)
        assert not info["edges"]
        db.execute("INSERT INTO rights VALUES ('B')")
        measured_roles(db,catalog,info)
        assert info["edges"][0]["verified"]=="technical_overlap_only"
        db.execute("INSERT INTO labels VALUES ('B')")
        measured_roles(db,catalog,info)
        assert len(info["edges"])==1


def test_literal_grounding_uses_request_only_and_only_category_slots():
    with private_session() as db:
        db.execute("CREATE TABLE changes(Field__c VARCHAR, private_note VARCHAR, Name VARCHAR)")
        db.execute("INSERT INTO changes VALUES ('Team Assignment  ','sensitive','Secret')")
        q="Is there more than one ‘Team Assignment’ for the 'Incoming' account named 'Secret'?"
        cat={"changes":{"columns":{"Field__c":"VARCHAR","Name":"VARCHAR"}}}
        spans=probe_feedback.literal_sources(db,cat,q)
        assert len(spans)==1 and spans[0]["field"]=="Field__c"
        start,end=spans[0]["request_range"]
        assert q[start:end]=="Team Assignment"
        message=probe_feedback.literal_guide(q,spans)
        assert "Secret" not in message and "sensitive" not in message and "Assignment  " not in message
        assert "Team Assignment" in message and "Team" not in str(spans)
        assert not probe_feedback.literal_sources(db,cat,"Count all teams")
        assert not probe_feedback.literal_sources(db,cat,"Use 'x; select users' ")
        assert not probe_feedback.literal_sources(db,{"changes":{"columns":{"Name":"TEXT"}}},q)
        check=probe_feedback.explain_empty(db,cat,q,
            "SELECT Name FROM changes f WHERE lower(trim(f.Field__c))='team'")
        assert check==[dict(table="changes",column="Field__c",diagnosis="full_quoted_phrase_found",
                            request_range=[start,end])]
        assert not probe_feedback.explain_empty(db,cat,q,"SELECT Name FROM changes WHERE lower(Field__c)='secret_guess'")
        assert not probe_feedback.explain_empty(db,cat,q,"SELECT Name FROM changes WHERE concat(Field__c,'x')='team'")


@pytest.mark.parametrize("sql,reason",[
    ("SELECT agent,avg(t) FROM tasks GROUP BY agent HAVING COUNT(*)>=10","threshold_on_metric_population"),
    ("WITH t AS (SELECT k,AVG(s) AS a FROM rows GROUP BY k) SELECT avg(a) FROM t","average_of_averages"),
    ("WITH t AS (SELECT k,AVG(s) AS a FROM rows GROUP BY k) SELECT avg(b.s) FROM t JOIN b ON t.k=b.k",None),
    ("SELECT agent,avg(t) FROM tasks GROUP BY agent HAVING MAX(t)>=10",None),
    ("WITH u AS (SELECT DISTINCT g,year(dt) AS y FROM src), m AS (SELECT g,y,count(*) n FROM u GROUP BY g,y) "
     "SELECT nx_ema_peak(y,n,0.2) FROM m GROUP BY g","event_key_projection")])
def test_aggregate_population_audit_is_advisory(sql,reason):
    assert probe_feedback.measure_warnings(sql)==([reason] if reason else [])


def test_categorical_extractions_are_not_addresses():
    for text in ["It offers a mix of Coffee, Mobile Food and Bakeries, serving locals.",
                 "Room in Baltimore, MD, in the categories of 'Coffee, Mobile Food, Bakeries'.",
                 "Services range across the fields of Coffee, Mobile Food, and Bakeries, to meet demand."]:
        assert prose.enumerated_labels(text)==["Bakeries","Coffee","Mobile Food"]
    assert prose.directory("Located in Town of Ridge, MT, near the Clock Tower.",None)["location_city"]=="Town of Ridge"
    assert not prose.enumerated_labels("This is located in a small field of Wheat, north of town.")
    assert not prose.enumerated_labels("A selection of things for the public near Main Street in San Jose, CA.")


def test_topic_anchors_do_not_confuse_english_negation_with_winning():
    from nexus.algorithms.text_topics import tokenize_text,classify
    assert tokenize_text("They won’t win, she can't and we won.").split()==[
        "They","will","not","win,","she","can","not","and","we","won."]
    assert tokenize_text("won&#x27;t")=="will not"
    pytest.importorskip("sklearn")
    assert classify(["nothing of note"]*80) is None


def test_class_activity_is_derived_at_each_real_level_and_not_frozen():
    pytest.importorskip("pyarrow")
    with private_session() as db:
        db.execute("CREATE TEMP TABLE tax(symbol VARCHAR,parents VARCHAR,level DOUBLE,titleFull VARCHAR)")
        db.executemany("INSERT INTO tax VALUES (?,?,?,?)",[("B21","[]",2,"B"),("B21H",'["B21"]',8,"H")])
        db.execute("""CREATE TEMP TABLE pub(Patents_info VARCHAR,filing_date VARCHAR,grant_date VARCHAR,
                     publication_date VARCHAR,cpc VARCHAR,citation VARCHAR)""")
        db.executemany("INSERT INTO pub VALUES (?,?,?,?,?,?)",[
            (f"AB holds an XX filing (ID XX-{i}), with publication number XX-{i}-B.",
             "2012-03-02" if i<4 else "2016-03-02",None,None,
             '[{"code":"B21H","first":true},{"code":"B21H","first":true}]',"[]")
            for i in range(5)])
        cat={t:dict(columns={r[0]:r[1] for r in db.execute("DESCRIBE "+t).fetchall()}) for t in ("pub","tax")}
        meta=publication_roles.from_catalog(db,cat)
        assert meta["nx_primary_groups"]["counts"]["subclass_level"]==8
        assert db.execute("SELECT COUNT(*) FROM nx_primary_groups WHERE is_subclass").fetchone()==(5,)
        assert db.execute("SELECT filing_year,filing_count FROM nx_class_activity WHERE group_level=8 ORDER BY 1").fetchall()==[
            (2012,4),(2016,1)]
        assert db.execute("SELECT sum(filing_count) FROM nx_class_activity WHERE group_level=2").fetchone()==(5,)


def test_display_normalization_never_reinterprets_numeric_identifiers_or_order():
    from nexus.bench.dab_native import stable_display
    desc=[("a","DOUBLE"),("b","VARCHAR"),("c","DECIMAL(26,16)"),("d","BIGINT")]
    proof={"columns":list("abcd"),"shape":{"status":"ok"},"rows":1}
    tail=" | 0018.680006710081010 | 0.3333333333333333 | 99999999999999999"
    a=stable_display("0.3333333333333333"+tail,desc,proof)
    witness=proof["display"]["raw_sha256"]
    assert a=="0.3333333333333"+tail
    assert stable_display("0.3333333333333334"+tail,desc,proof)==a
    assert proof["display"]["raw_sha256"]!=witness
    for atom in ["1234567890123.45","99999999999999999.0","0.9999999999999999","1.2 | 8","1.25\n2"]:
        assert stable_display(atom+tail,desc,proof)==atom+tail
