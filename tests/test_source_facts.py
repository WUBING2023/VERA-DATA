"""Run on deliberately different examples. No benchmark input, judge or API."""
import math

import duckdb
import pytest
from nexus.algorithms import fact_commerce, fact_measures, track_aliases
from nexus.algorithms.fact_catalog import compile_facts
from nexus.algorithms.sql_checks import checked_select
from nexus.bench.dab_native import ordered_output
from nexus.harness.local_sql import private_session


def bind(db, statements):
    names=[]
    for name, sql in statements.items():
        db.execute('CREATE TEMP TABLE "' + name + '" AS ' + sql)
        names.append(name)
    schema={name:{"columns":{r[0]:r[1] for r in db.execute('DESCRIBE "' + name + '"').fetchall()}} for name in names}
    proof={"views":{},"library":{},"exclusions":[]}
    return compile_facts(db,schema,proof),proof


def test_unlocked_session_is_never_a_fact_source():
    with duckdb.connect() as db, pytest.raises(ValueError,match="source_session_not_locked"):
        compile_facts(db,{},{"views":{},"library":{},"exclusions":[]})


def test_relation_is_not_inferred_from_a_lookalike_column():
    with private_session() as db:
        observed,proof=bind(db,{"ledger":"select '17' as token_purchase_id,1 as rating",
                                "master":"select '17' as token_book_id"})
        assert list(observed)==["ledger","master"]
        assert proof["views"]=={}


def _books(rows):
    return {"nx_books_info":"""SELECT 'id-'||a AS book_id,t AS title,
                '[''Novel'', ''Drama'']' AS categories,'published in 1953, written in French and German' AS details,
                a AS token_book_id FROM (VALUES """+rows+""") b(a,t)""",
            "nx_review":"""SELECT * FROM (VALUES ('03',3,DATE '2009-10-09'),('03',1,DATE '2011-10-05'),
                       ('3',4,DATE '2011-04-11')) r(token_purchase_id,rating,parsed_review_time)"""}


def test_review_grain_distinguishes_similar_suffixes_and_bilingual_editions():
    with private_session() as db:
        observed,proof=bind(db,_books("('03','Mila'),('3','Lima')"))
        assert list(observed)==["book_review_facts"]
        assert db.execute("""SELECT title,avg(rating),publication_decade FROM book_review_facts
                    WHERE list_contains(languages,'german') AND list_contains(categories,'drama')
                    GROUP BY title,publication_decade ORDER BY 1""").fetchall()==[
                        ("Lima",4.0,"1950s"),("Mila",2.0,"1950s")]
        assert proof["library"]["fact_constraints"][-1]["missing"]==0
        assert proof["views"]["book_review_facts"]["tables"]==["nx_books_info","nx_review"]
        with pytest.raises(ValueError,match="unknown_table"):
            checked_select("select rating from nx_review","duckdb",observed)
        with pytest.raises(ValueError,match="unknown_table"):
            checked_select("select title from book_review_facts union select title from nx_books_info","duckdb",observed)


@pytest.mark.parametrize("edition",["('03','a'),('03','b'),('3','c')","('03','a')","(null,'b'),('3','c')"])
def test_fanout_or_unmatched_role_never_replaces_observations(edition):
    with private_session() as db:
        observed,proof=bind(db,_books(edition))
        assert set(observed)=={"nx_books_info","nx_review"}
        assert proof["exclusions"]==[]


def test_bad_nested_metadata_and_ambiguous_publication_year_do_not_become_facts():
    item=fact_commerce.book_attributes("published in 1996 or issued in 2006","['Novel', 3]")
    assert item=={"categories":None,"publication_year":None,"languages":None}
    assert fact_commerce.book_attributes(None,"["*30000)["categories"] is None
    assert not fact_commerce.service_labels("Tools","Body treatments",False)
    assert "dental" in fact_commerce.service_labels("Dental studio","",None)


def test_song_aliases_preserve_sale_amount_even_with_multiple_units_and_no_match():
    with private_session() as db:
        rows,_=track_aliases.aliases([(31,"Orbit","Zoë Lu","A"),(32,"Orbit","Zoe Lu","B"),(33,"Orbit","Xue Lin","C")])
        assert len({r["song_id"] for r in rows})==2
        assert {r["song_id"] for r in rows if "zoe lu" in r["artist_keys"]}=={31}
        credit=track_aliases.normalize("Zoë Lu")
        assert credit=="zoe lu"
        observed,_=bind(db,{"nx_tracks":"""SELECT * FROM (VALUES
             (31,'s1','orbit',['zoe lu'],'Orbit','Orbit by Zoë Lu'),
             (32,'s1','orbit',['zoe lu'],'Orbit','Orbit by Zoë Lu'),
             (33,'s2','orbit',['xue lin'],'Orbit','Orbit by Xue Lin'))
             t(track_id,song_id,title_key,artist_keys,song_title,song_display)""",
             "sales":"""SELECT * FROM (VALUES (1,31,'JA','A',5,1.01),(2,32,'ET','A',2,1.99),
                (3,33,'ET','A',1,4.26),(4,37,'ET','A',1,0.07)) s(sale_id,track_id,country,store,units_sold,revenue_usd)"""})
        assert list(observed)==["music_sales_facts"]
        assert db.execute("""SELECT count(*),sum(revenue_cents),
             sum(revenue_cents) FILTER(WHERE list_contains(artist_keys,?)),
             count(song_id) FROM music_sales_facts""",[credit]).fetchone()==(4,733,300,3)


@pytest.mark.parametrize("copies",[1,3])
def test_release_ordinal_is_measured_before_join_and_duplicate_edges_do_not_inflate(copies):
    with private_session() as db:
        observed,_=bind(db,{
            "nx_project_info":f"""SELECT 'north/A' AS repository,111 AS reported_stars,33 AS reported_forks,
                                      3 AS reported_open_issues,['BSD'] AS license_tags FROM range({copies})""",
            "project_packageversion":"""SELECT * FROM (VALUES ('A','out','9','north/A','GitHub','source','p'),
               ('A','out','9','north/A','GitHub','issues','p'),('B','out','9','north/A','GitHub','t','p'))
               m(System,Name,Version,ProjectName,ProjectType,RelationType,RelationProvenance)""",
            "nx_packageinfo":f"""SELECT p.* FROM (VALUES ('A','out','9','GPL',true,9),
                  ('A','out','10','GPL',true,10),('B','out','9','MIT',true,22),
                  ('B','out','10','MIT',false,23)) p(System,Name,Version,Licenses,is_release,version_ordinal)
                  CROSS JOIN range({copies})"""})
        assert list(observed)==["package_project_facts","package_release_facts"]
        assert db.execute("SELECT SupportingLinks,RelationTypes FROM package_project_facts WHERE System='A'"
                         ).fetchone()==(2,['issues','source'])
        assert db.execute("SELECT count(*),sum(GitHubStars) FROM package_release_facts").fetchone()==(2,222)
        assert db.execute("""SELECT System,AtHighestReleaseOrdinal,ProjectLicenseIds,PackageLicenses
                         FROM package_project_facts ORDER BY 1""").fetchall()==[
                         ('A',False,['BSD'],'GPL'),('B',True,['BSD'],'MIT')]


def test_conflicting_descriptions_are_not_an_extra_link_or_an_arbitrary_version():
    with private_session() as db:
        bind(db,{
            "nx_project_info":"""SELECT 'mirror/A' AS repository,k AS reported_stars,
                   1 AS reported_forks,2 AS reported_open_issues,['Apache'] AS license_tags
                   FROM range(2) q(k)""",
            "project_packageversion":"""SELECT * FROM (VALUES ('Z','lib','11','mirror/A','GitHub','src','p'))
                   m(System,Name,Version,ProjectName,ProjectType,RelationType,RelationProvenance)""",
            "nx_packageinfo":"""SELECT * FROM (VALUES ('Z','lib','11','GPL',true,4),
                   ('Z','lib','11','ISC',true,5)) p(System,Name,Version,Licenses,is_release,version_ordinal)"""})
        assert db.execute("""SELECT SupportingLinks,GitHubStars,GitHubForks,PackageLicenses,VersionOrdinal,
                AtHighestReleaseOrdinal FROM package_project_facts""").fetchall()==[(1,None,1,None,None,None)]
        assert db.execute("SELECT ProjectCount FROM package_release_facts").fetchall()==[(1,)]


def test_binary_pearson_checks_exclude_invalid_tables():
    # Two groups have counts (18,12) and (3,7); expected positives 15.75 and 5.25.
    expected=2.25**2*sum(1/x for x in [15.75,14.25,5.25,4.75])
    assert math.isclose(fact_measures.pearson_binary([18,3],[30,10]),expected)
    for p,n in (([1],[4]),([4,2],[4,2]),([0,0],[2,3]),([0,2,0],[0,3,4]),([2,None],[2,3]),
                ([3,4],[2,5]),([0,1],[3])):
        assert fact_measures.pearson_binary(p,n) is None


def test_cohort_denominators_expression_and_carrier_grain():
    with private_session() as db:
        observed,_=bind(db,{
            "nx_clinical_info":"""SELECT * FROM (VALUES ('C1','A','male','alive','[Unknown]'),
                 ('C2','A','male','alive','clear'),('C3','A','female','alive','clear'))
                 p(participant_token,unambiguous_Patient_description_code,sex_text,vital_status_text,histological_type)""",
            "Mutation_Data":"""SELECT * FROM (VALUES ('c2','X','LOW'),('c2','X','PASS'),('C3','Y','PASS'))
                    m(ParticipantBarcode,Hugo_Symbol,"FILTER")""",
            "RNASeq_Expression":"""SELECT * FROM (VALUES ('C2','a','b','k','X',9.0),('C2','a','c','k','X',0.0),
                                     ('C3','v','w','k','X',-2.0))
                    r(ParticipantBarcode,SampleBarcode,AliquotBarcode,SampleType,Symbol,normalized_count)"""})
        assert "clinical_cohort" in observed
        assert db.execute("""SELECT count(*),count_if(m.has_pass_record) FROM clinical_cohort c
               LEFT JOIN gene_mutation_carrier m ON c.participant_id=m.participant_id AND m.gene_symbol='X'
               WHERE c.histology_known AND c.histology_unbracketed""").fetchone()==(2,1)
        assert db.execute("SELECT avg(log10_count_plus_one),count_if(valid_normalized_count) FROM expression_observation"
                          ).fetchone()==(0.5,2)
        assert "histology_code" not in observed["clinical_cohort"]["columns"]


def test_registry_evidence_uses_separate_code_and_rechecks_the_selected_proposal():
    from nexus.bench.dab_native import Read
    from nexus.bench.dab_verify import check_selected
    from nexus.algorithms.analyst import plan_and_read
    import json
    with private_session() as db:
        catalog,proof=bind(db,{
            "nx_clinical_info":"""SELECT * FROM (VALUES
                 ('P1','S','m','active','short',' 0101/3 ','Z9'),
                 ('P2','S','m','active','short','0191/3','Z9'),
                 ('P3','T','m','active','alt','0191/3','Z9'),
                 ('P4','T','m','active','[Unknown]','not an ID','Z2'))
                 p(participant_token,unambiguous_Patient_description_code,sex_text,vital_status_text,
                   histological_type,icd_o_3_histology,icd_o_3_site)""",
            "Mutation_Data":"""SELECT 'p1' ParticipantBarcode,'GEN' Hugo_Symbol,'PASS' AS "FILTER" """,
            "RNASeq_Expression":"""SELECT 'p2' ParticipantBarcode,'sample' SampleBarcode,'part' AliquotBarcode,
                   'main' SampleType,'GEN' Symbol,9.0 normalized_count"""})
        assert db.execute("SELECT participant_id,histology_code FROM clinical_cohort ORDER BY 1").fetchall()==[
            ("P1","0101/3"),("P2","0191/3"),("P3","0191/3"),("P4",None)]
        class Host:
            def select(self,sql):
                data=db.execute(sql)
                cols=[x[0] for x in data.description]
                rows=data.fetchall()
                return "\n".join(" | ".join(map(str,r)) for r in rows),dict(
                    sql=sql,rows=len(rows),columns=cols,shape={"status":"ok","column_count":len(cols)})
        host=Host()
        host.catalog=catalog
        request="For cohort S count people per histological category"
        reader=Read(host,question=request)
        query="SELECT {} AS category,COUNT(*) AS n FROM clinical_cohort WHERE cohort_code='S' GROUP BY 1 ORDER BY 1"
        plans=iter([{"sql":query.format("histology")},{"sql":query.format("histology_code")},{"keep":True}])
        def ask(messages):
            assert "0101/3" not in str(messages) and "0191/3" not in str(messages)
            return json.dumps(next(plans)),"stop",str(len(messages))
        value,steps=plan_and_read(request,catalog,"",reader.select,ask)
        assert [s["shape"]["status"] for s in steps]==["category_use_code","ok","audit_kept"]
        assert value=="0101/3 | 1\n0191/3 | 1" and steps[1]["selected"]
        check_selected(reader,steps[1],value)
        steps[1]["proof"]["category_check"]["pairs"]=0
        with pytest.raises(ValueError,match="Selected SQL"):
            check_selected(reader,steps[1],value)
        explicit=Read(host,question="Group by the histology display names")
        assert explicit.select(query.format("histology"))[0]=="short | 2"
        assert explicit.select(query.format("histology_code"))[1]["shape"]["status"]=="category_use_display"


def test_stable_output_preserves_explicit_primary_sort_and_ties():
    with private_session() as db:
        db.execute("CREATE TEMP TABLE t AS SELECT * FROM (VALUES ('Q',1),('Z',7),('A',7),('A',7)) t(name,n)")
        for query in ("select * from t","select name from t limit 1",
                      "select name from t order by all","select n from t union select 3 from t",
                      "select distinct on (n) name from t order by n"):
            assert ordered_output(query)==query
        sql="select name,n from t order by n desc limit 3"
        assert db.execute(ordered_output(sql)).fetchall()==[("A",7),("A",7),("Z",7)]
        assert db.execute(ordered_output("select n, row_number() over(order by n desc) rn from t order by rn desc")
                          ).fetchall()[0]==(1,4)


def test_policy_number_parsing_honors_units_exceptions_and_scope():
    from nexus.algorithms.policy_limits import limits
    rows=limits("1. **Beacon** - A maximum order quantity of 120 units applies.\n"
                "Exceptions require permission.\n2. **Auditor** - Order up to 1,250 units.\n"
                "**标签机**：数量不得超过92件。\n**灯具**：单价最多78元。\n"
                "**工单**：折扣率不超过13%。若获批准可增加。")
    assert [i['scope_name'] for i in rows]==['Beacon','Auditor','标签机','灯具','工单']
    assert [i['conditional'] for i in rows]==[True,False,False,False,True]
    assert [i['bound'] for i in rows]==[120,1250,92,78,13]
    assert rows[-1]['unit']=='percent' and rows[-2]['unit']=='元'
    assert not limits("maximum discount 309%. At most 19 days. Minimum quantity of 2.65 units.")
    assert limits("Minimum quantity of 5 items")[0]["scope_name"] is None


def test_policy_applicability_is_verified_for_each_product_in_a_document():
    from nexus.algorithms.fact_catalog import Facts
    from nexus.algorithms.policy_limits import install
    with private_session() as db:
        db.execute("CREATE TEMP TABLE nx_Knowledge__kav(Id VARCHAR,Title VARCHAR, FAQ_Answer__c VARCHAR)")
        db.executemany("INSERT INTO nx_Knowledge__kav VALUES (?,?,?)",[
             ("r","Outer","**A** - Up to 6 units per order.\n**B** - Maximum quantity 8 units.\n"
                          "**C** - With approval, maximum quantity 12 units.\n**D** - Up to 7 units."),
             ("s","Conditional","**B** - Maximum quantity 9 units.\n**E** - Up to 18 units.")])
        db.execute("""CREATE TEMP TABLE nx_Product2 AS SELECT * FROM (VALUES (1,'A'),(2,'B'),(3,'C'),
                     (4,'D'),(5,'D'),(6,'E'),(7,'F')) n(Id,Name)""")
        db.execute("""CREATE TEMP TABLE lines AS SELECT * FROM (VALUES ('P',1,'A',5,0),('P',1,'A',2,0),
                     ('Q',1,'A',6,0),('P',2,'B',19,0),('P',3,'C',21,0),('Q',4,'D',9,0),
                     ('Q',6,'E',null,0),('Q',7,'F',112,0)) t(quote_id,product_id,product_name,quantity,discount)""")
        f=Facts(db,{name:{"columns":{r[0]:r[1] for r in db.execute('DESCRIBE '+name).fetchall()}}
                    for name in ("nx_Knowledge__kav","nx_Product2","lines")})
        f.add("crm_quote_item_fact",["lines"],"One line","select * from lines")
        install(f)
        assert db.execute("""SELECT quote_id,product_id,is_violation FROM quote_limit_checks
                        ORDER BY product_id,quote_id""").fetchall()==[
                         ('P',1,True),('Q',1,False),('P',2,None),('P',2,None),('P',3,None),('Q',6,None)]


def test_observation_feedback_exposes_only_physical_names_and_does_not_guess_ctes():
    from nexus.algorithms.probe_feedback import misplaced_fields,analysis_warnings
    roles={"lines":{"columns":{"id":"INT","qty":"INT"}},"items":{"columns":{"id":"INT","name":"TEXT"}}}
    assert misplaced_fields("WITH x AS (SELECT l.name FROM lines l) SELECT x.name FROM x",roles)==[
        {"absent_from":"lines","known_field":"name","present_in":["items"]}]
    assert not misplaced_fields("WITH x AS (SELECT qty AS name FROM lines) SELECT x.name FROM x",roles)
    assert not misplaced_fields("SELECT l.privateValue FROM lines l",roles)
    assert analysis_warnings("omit groups with small marginal counts",
                             "SELECT * FROM t WHERE n>8 AND yes_count>8")==["contingency_margin"]
    assert analysis_warnings("filter on both conditions","SELECT * FROM t WHERE n>8 AND yes_count>8")==[]


def test_wrong_table_explanation_reaches_next_model_call_without_a_raw_row_or_error():
    import json
    from nexus.algorithms.analyst import plan_and_read
    from nexus.harness.local_sql import guarded
    with private_session() as db:
        roles,_=bind(db,{"lines":"SELECT 7 AS id,2 AS qty","items":"SELECT 7 AS id,'internal' AS name"})
        def read(sql):
            text,_=guarded(db,sql,roles)
            answer=db.execute(text).fetchone()
            return answer,dict(sql=text,shape=dict(status="ok",rows=1,column_count=1))
        feedback=[]
        def ask(messages):
            if len(messages)==2:
                return json.dumps({"sql":"SELECT l.name FROM lines l"}),"stop",1
            feedback.append(json.loads(messages[-1]["content"]))
            return json.dumps({"sql":"SELECT i.name FROM items i"}),"stop",2
        value,history=plan_and_read("Show the item name",roles,"",read,ask,attempts=2)
        assert value==("internal",) and len(history)==2 and history[-1]["selected"]
        assert feedback[0]["known_owners"]==[dict(absent_from="lines",known_field="name",present_in=["items"])]
        assert "physical owners" in feedback[0]["instruction"]
        assert "internal" not in json.dumps(feedback) and "Binder Error" not in json.dumps(feedback)


def test_adapter_transient_failure_spends_a_turn_and_never_retries_denials():
    from nexus.algorithms.analyst import plan_and_read
    from copy import deepcopy
    states=[]
    def read(sql):
        return 'value',dict(sql=sql,shape=dict(status='ok',rows='one',column_count=1))
    def request(msg):
        states.append(deepcopy(msg))
        if len(states)==1:return "",'temporary_failure','a'
        return '{"sql":"SELECT count(*) FROM logs"}','stop','b'
    args=("count incidents",{"logs":{"columns":{"key":"VARCHAR"}}},"",read)
    value,trace=plan_and_read(*args,request,attempts=2)
    assert value=="value" and states[0]==states[1]
    assert trace[0]["shape"]["status"]=="gateway_failure" and trace[1]["selected"]
    for status,n in [('temporary_failure',2),('unavailable',1)]:
        value,trace=plan_and_read(*args,lambda _msg:("",status,"failure"),attempts=4)
        assert not value and len(trace)==n
