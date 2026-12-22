"""Counterexamples must apply to the requested parent cohort, not all aggregates."""
import sqlite3
from contextlib import closing

import pytest
from nexus.harness import cohort,local_sql
from nexus.harness.databases import load_tables
from nexus.harness.local import LocalWorkspace

BAD="""WITH eligible AS (SELECT z.hub AS centre,z.invoice AS item FROM forms z WHERE status='open'),
fee AS (SELECT zone AS centre,SUM(CASE WHEN type='void' THEN -cash ELSE cash END) AS net
        FROM fees WHERE active=1 GROUP BY zone),
counts AS (SELECT centre, COUNT(*) AS n FROM eligible GROUP BY centre)
SELECT c.centre,c.n,f.net FROM counts c LEFT JOIN fee f ON c.centre=f.centre"""
SAFE="""WITH eligible AS (SELECT z.hub AS centre,z.invoice AS item FROM forms z WHERE status='open'),
fee AS (SELECT zone,reference,SUM(CASE WHEN type='void' THEN -cash ELSE cash END) AS net
        FROM fees WHERE active=1 GROUP BY zone,reference)
SELECT c.centre,COUNT(*),SUM(f.net) FROM eligible c LEFT JOIN fee f ON c.centre=f.zone
AND c.item=f.reference GROUP BY c.centre"""


def setup(tmp_path):
    with closing(sqlite3.connect(tmp_path/"samples.db")) as db:
        db.executescript("""
            CREATE TABLE forms(hub TEXT,invoice TEXT,status TEXT, PRIMARY KEY(hub,invoice));
            INSERT INTO forms VALUES('East','1','open'),('East','2','closed'),
                                    ('West','1','closed'),('West','2','open');
            CREATE TABLE fees(zone TEXT,reference TEXT,num INT,type TEXT,cash INT,active INT,
                               PRIMARY KEY(zone,reference,num));
            INSERT INTO fees VALUES('East','1',1,'add',14,1),('East','1',2,'void',1,1),
                                   ('East','2',1,'add',99,1),('East','2',2,'add',40,0),
                                   ('West','1',1,'void',4,1),('West','1',2,'add',0,1),
                                   ('West','2',1,'add',2,1);
        """)
    cfg=LocalWorkspace.model_validate(dict(sources={
        name:dict(file="samples.db",table=name,columns=dict.fromkeys(fields),primary=fields[:n])
        for name,fields,n in [("forms",["hub","invoice","status"],2),
                              ("fees",["zone","reference","num","type","cash","active"],3)]}))
    return cfg,load_tables(cfg,tmp_path)


def inspect(tmp_path,sql):
    cfg,tables=setup(tmp_path)
    with local_sql.private_session() as db:
        catalog=local_sql.materialize(db,tables,[],cfg)
        def read(sql):
            stmt,_=local_sql.guarded(db,sql,catalog,aggregate_only=True)
            return local_sql._run(db,stmt)[1][0][0]
        return cohort.inspect(sql,tables,cfg,{t:t for t in tables},read)


def test_late_meeting_of_rollups_has_nonzero_outside_lines(tmp_path):
    issue=inspect(tmp_path,BAD)
    assert issue==dict(check="outside_cohort",nonzero_lines_outside_cohort=2,
            detail="fees",parent="forms",possible_fields=[["zone","hub"],["reference","invoice"]],
            meaning_certified=False)


def test_alternate_status_selects_one_nonzero_outside_line(tmp_path):
    # The closed East invoice has an inactive movement for 40.
    result=inspect(tmp_path,BAD.replace("active=1","active=0"))
    assert result["nonzero_lines_outside_cohort"]==1


@pytest.mark.parametrize("sql",[
    SAFE, BAD.replace(" WHERE status='open'",""), BAD.replace("active=1","active=1 AND cash=0"),
    BAD.replace("COUNT(*)","COUNT(DISTINCT item)"),
    BAD.replace("z.invoice AS item","z.invoice || 'xx' AS item")])
def test_do_not_report_an_unmeasured_counterexample(tmp_path,sql):
    assert inspect(tmp_path,sql) is None


@pytest.mark.parametrize("text",["单量和全站流水", "这些单的金额与其他单据分别独立统计",
                                 "These fees have independent payments for the selected offices",
                                 "独立统计符合条件的单据的金额","汇总所有单据和实收"])
def test_only_when_the_user_binds_the_populations(text):
    assert not cohort.requested(text)


def test_an_explicitly_linked_group():
    assert cohort.requested("只算仍在途的货单，列出这批单据的费用。")
    assert cohort.requested("Report amounts for the selected shipments.")
