"""Business constraints are checked against the proposed operations, not task IDs."""
import pytest
from nexus.algorithms import metric_scope, offer_windows as windows, query_contracts as contracts


def check(request,sql,profile=None):
    flags=metric_scope.requirements(request)
    return contracts.check(request,sql,flags,metric_scope.inspect(flags,sql),profile or {})


def test_measure_and_explicit_tiebreaker():
    assert check("Top 3 crews with more accepted than returned orders",
                 "SELECT crew_name FROM totals ORDER BY crew_name LIMIT 3")=="sort_by_display_attribute"
    assert not check("Top 3 crews with more accepted than returned orders ranked by name",
                     "SELECT crew_name FROM totals ORDER BY crew_name LIMIT 3")
    assert check("Highest rated stores open on weekends",
                 "SELECT company FROM d WHERE state_code IS NOT NULL")=="unrequested_location_filter"
    assert not check("Highest rated stores in each state open on weekends",
                     "SELECT company FROM d WHERE state_code IS NOT NULL")
    assert check("Which rule does this policy violate?",
                 "SELECT rule_id FROM flags ORDER BY rule_id LIMIT 1")=="arbitrary_policy_order"
    assert not check("Which rule does this policy violate?",
                     "SELECT rule_id FROM flags ORDER BY severity DESC, rule_id LIMIT 1")


def test_calendars_and_history():
    assert check("过去3季度发出的货物", "SELECT * FROM log WHERE d>CURRENT_DATE-INTERVAL 3 MONTH")=="period_unit_conflict"
    assert not check("past 3 quarters","SELECT * FROM log WHERE d>CURRENT_DATE - INTERVAL 9 MONTH")
    assert not check("past 3 quarters compared to past 3 months",
                     "SELECT * FROM log WHERE d>CURRENT_DATE - INTERVAL 3 MONTH")
    assert check("peak year by EMA","SELECT y,sum(n*power(.7,y-first_yr)) FROM rates GROUP BY y")=="insufficient_series_history"
    assert not check("peak year by EMA","SELECT item,nx_ema_peak(y,n,0.3) FROM rates GROUP BY item")


def test_sales_anchors_cannot_multiply_orders_on_customer():
    sql="SELECT sum(line_amount) FROM crm_order_item_fact i join nx_opportunity d on d.accountid=i.account_id"
    assert check("Value of orders",sql,{"crm_order_item_fact":{}})=="unlinked_transactions"
    assert not check("Value of orders per opportunity",sql,{"crm_order_item_fact":{}})
    assert not check("Value of orders",sql+" and i.order_id=d.order_id",{"crm_order_item_fact":{}})


def test_service_windows_are_not_interchangeable():
    source=("'Polar Shield Plan' is available within 90 days after purchase.\n"
            "The Polar Shield Plan is valid for 180 days after activation.")
    items=windows.windows(source)
    names=set(r["offer"] for r in items)
    assert names=={"polar shield plan"}
    assert windows.proposals("I suggest the Polar Shield Plan.",names)==[("polar shield plan",1)]
    assert not windows.proposals("I cannot recommend the Polar Shield Plan.",names)
    assert not windows.proposals("> We recommend Polar Shield Plan.",names)
    assert not windows.proposals("I recommend the Polar Shield Planets.",names)
    assert not windows.proposals("You might like the Polar Shield.",names)
    rows=windows.check(items,"2024-05-01","2024-01-01")
    assert [x["window_status"] for x in rows]==["outside_window","missing_clock"]
    assert windows.check(items,"2024-05-01","2024-02-01","2024-02-10")[1]["window_status"]=="within_window"
    assert windows.check(items,"2024-05-01","2024-02-01")[0]["window_status"]=="within_window"


def test_waiting_period_does_not_become_expiry():
    items=windows.windows("The Summer Pass Upgrade is available starting 42 days after purchase.")
    assert windows.check(items,"2026-10-01","2026-03-12")[0]["window_status"]=="within_window"
    assert windows.check(items,"2026-03-15","2026-03-12")[0]["window_status"]=="outside_window"
    items=windows.windows("The Summer Pass Upgrade is available 42 days after purchase.")
    result=windows.check(items,"2026-10-01","2026-03-12")[0]
    assert result["window_status"]=="interpretation_needed" and result["needs_review"]
