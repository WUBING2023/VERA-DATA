import duckdb
import pytest
from nexus.algorithms import monthly_activity as ma


def test_calendar_scope_comparison_uses_observed_zero_and_skips_unavailable_time():
    with duckdb.connect() as db:
        db.execute("""create table incidents(delivery_id text,station_code text,registered_at timestamp);
          insert into incidents values ('s','F117','2025-08-06'),('s','F117','2025-08-06'),
           ('u','F117','2025-07-06'),('v','F117','2025-07-06'),
           ('w','F117','2025-07-06'),('t','F117','2025-07-06'),
           ('a','E127','2025-06-06'),('b','E127','2025-05-06'),
           ('c','F117','2025-03-06'),('x','F117','2025-08-21')""")
        fields=dict(delivery_id="text",station_code="text",registered_at="timestamp")
        catalog=dict(incidents=dict(columns=fields))
        query=("Which month had an unusually high spike in delivery counts over the past 6 months? "
               "Station code F117. Return only the month name. Current date 2025-08-20.")
        plan=ma.for_request(query,catalog)
        assert plan and not plan.evidence()["formal_test"]
        arg=dict(table="incidents",event_column="delivery_id",filter_column="station_code",
                 filter_value="F117",months=6,as_of="2025-08-20",event_time="registered_at")
        sql=plan.compile(arg,catalog)
        assert db.execute(sql).fetchall()==[("July",)]
        with pytest.raises(ValueError):
            plan.compile(dict(arg,filter_value="E127"),catalog)
        db.execute("delete from incidents where station_code='E127'")
        assert not db.execute(sql).fetchall()
        assert not ma.for_request(query+" Use a 99% confidence interval.",catalog)
        assert not ma.for_request(query+" But exclude holidays.",catalog)
        assert not ma.for_request(query,dict(catalog,other=dict(columns=fields)))


def test_count_noun_is_not_an_additional_identifier():
    columns={"visit_id":"VARCHAR","site_id":"VARCHAR","opened_at":"TIMESTAMP"}
    cat={"admissions":{"columns":columns}}
    request=("In the past 10 months, is there a month in which the number of visits "
             "significantly exceeds the rest? Site Id is N208. Return the month name. 2024-02-08")
    assert ma.for_request(request,cat).subject=="N208"
    assert ma.for_request(request+" Region code is East.",cat) is None
