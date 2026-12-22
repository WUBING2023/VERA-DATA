"""Read-only bindings from a CRM source to reusable document and speech tools."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from . import offer_windows, operating_terms as terms, work_evidence as speech


def install(f):
    _conversations(f)
    _work(f)
    _workload(f)
    if not (f.matches(nx_Knowledge__kav="Id Title FAQ_Answer__c")
            and f.distinct("nx_Knowledge__kav","Id")):
        return
    schedules, service, service_offers = {}, {}, defaultdict(list)
    for key, title, text in f.db.execute("SELECT Id,Title,FAQ_Answer__c FROM nx_Knowledge__kav").fetchall():
        discounts = terms.discount_bands(text)
        if discounts and discounts[0]["checkout"]:
            schedules[key] = discounts
        volumes = terms.service_bands(title, text)
        if volumes:
            service[key] = volumes
        for condition in offer_windows.windows(text):
            service_offers[condition["offer"]].append((key,condition))
    if schedules and "crm_quote_item_fact" in f.tables:
        _checkout(f, schedules)
    _quote_findings(f)
    if service or service_offers:
        _durations(f, service, service_offers)


def _workload(f):
    if "crm_case_owner_event" not in f.tables:
        return
    f.add("agent_case_events", ["crm_case_owner_event"],
          "One dated action per agent role. A reassignment creates a receipt for the new owner and a "
          "handoff for the previous owner. COUNT(DISTINCT received_case) is assigned workload. "
          "SUM(outgoing) is observed transfers (null if none observed); use COALESCE to include inactive "
          "senders as zero. Restrict assigned_at consistently before grouping.",
          """SELECT to_agent_id AS agent_id, assigned_at, assignment_id, case_id AS received_case,
                    NULL::VARCHAR AS sent_case, NULL::INTEGER AS outgoing
             FROM crm_case_owner_event WHERE to_agent_id IS NOT NULL
             UNION ALL
             SELECT from_agent_id,assigned_at,assignment_id,NULL,case_id,1
             FROM crm_case_owner_event WHERE is_transfer""")


def _conversations(f):
    if not (f.matches(nx_Lead="Id FirstName LastName",
                      nx_VoiceCallTranscript__c="Id LeadId__c Body__c parsed_EndTime__c parsed_CreatedDate")
            and f.distinct("nx_Lead", "Id") and f.distinct("nx_VoiceCallTranscript__c", "Id")):
        return
    # Rank before extraction. If the latest call is not attributable, do
    # not silently substitute a legible earlier call for that discussion.
    items = f.db.execute("""
        WITH talks AS (
          SELECT t.LeadId__c AS lead_id,t.Id AS call_id,t.Body__c,
                 concat_ws(' ',trim(l.FirstName),trim(l.LastName)) AS buyer,
                 coalesce(t.parsed_EndTime__c,t.parsed_CreatedDate) AS recorded_at
          FROM nx_VoiceCallTranscript__c t JOIN nx_Lead l ON l.Id=t.LeadId__c
          WHERE nullif(trim(l.FirstName),'') IS NOT NULL AND nullif(trim(l.LastName),'') IS NOT NULL)
        SELECT lead_id,call_id,buyer,Body__c,
              recorded_at IS NOT NULL AND count(recorded_at) OVER w=count(*) OVER w AND
              rank() OVER (PARTITION BY lead_id ORDER BY recorded_at DESC)=1 AND
              count(*) OVER (PARTITION BY lead_id,recorded_at)=1 AS unique_latest
        FROM talks WINDOW w AS (PARTITION BY lead_id)""").fetchall()
    f.observations("call_qualification_evidence", ["nx_VoiceCallTranscript__c", "nx_Lead"],
        "One BANT factor per speaker-matched lead conversation. Opposed means a direct negative statement "
        "by the lead. Supported is a favorable signal, unknown means no such evidence, conflict means both. "
        "For current qualification use unique_latest. No seller claim by itself qualifies a lead. "
        "Line numbers refer to the call transcript. No authority is delegated.",
        dict(lead_id="VARCHAR",call_id="VARCHAR",unique_latest="BOOLEAN",factor="VARCHAR",
             disposition="VARCHAR",supported_line="INTEGER",opposed_line="INTEGER"),
        (dict(lead_id=lid,call_id=cid,unique_latest=recent,**point)
         for lid,cid,name,text,recent in items for point in speech.buyer_evidence(name,text)),
        transform="work_evidence.buyer_evidence")


def _work(f):
    if not (f.matches(nx_Task="Id WhatId parsed_ActivityDate Status Subject Description",
                      nx_Opportunity="Id StageName") and f.distinct("nx_Task","Id")
            and f.distinct("nx_Opportunity","Id")):
        return
    plans = defaultdict(list)
    for oid, saved, *activity in f.db.execute("""
        SELECT o.Id,o.StageName,t.Id,t.parsed_ActivityDate,t.Status,t.Subject,t.Description
        FROM nx_Opportunity o JOIN nx_Task t ON t.WhatId=o.Id""").fetchall():
        plans[(oid,saved)].append(activity)
    f.observations("opportunity_work_plan",["nx_Opportunity","nx_Task"],
        "One interpretable opportunity. task_focus is the stage represented by its dated task sequence. "
        "registered_stage is the separately stored stage. A future agenda indicates planned work only. "
        "Do not infer closed sales, signed contracts or completed work from a plan.",
        dict(opportunity_id="VARCHAR", registered_stage="VARCHAR",task_focus="VARCHAR",rule="VARCHAR",
             supporting_tasks="INTEGER",commercial_tasks="INTEGER",last_activity="DATE"),
        (dict(opportunity_id=oid,registered_stage=saved,**focus) for (oid,saved),rows in plans.items()
         if (focus:=speech.activity_stage(rows))), transform="work_evidence.activity_stage")


def _checkout(f, schedules):
    # Do not infer a percentage from a subset of a partially parsed basket.
    totals = f.db.execute("""
        SELECT quote_id,sum(quantity*unit_price),sum(source_total_price)
        FROM crm_quote_item_fact
        GROUP BY quote_id
        HAVING count(*)=count(DISTINCT quote_line_id) AND count(*)=count(quantity)
          AND count(*)=count(unit_price) AND count(*)=count(source_total_price)
          AND count(discount)=count(*) AND min(quantity)>0 AND min(unit_price)>=0
          AND min(discount)>=0 AND max(discount)<=100
          AND max(abs(source_total_price - quantity*unit_price*(1-discount/100)))<=0.01
          AND NULLIF(trim(quote_id),'') IS NOT NULL""").fetchall()

    def observations():
        for qid,gross,net in totals:
            for key,bands in schedules.items():
                rate = terms.discount_preview(bands,gross,net)
                if not rate:
                    continue
                line = max((p for p in bands if p["reduction_pct"]==rate and p["floor_amount"]<=min(gross,net)),
                           key=lambda p:p["floor_amount"],default=None)
                if not line:
                    continue
                difference = net-gross*(100-rate)/100
                yield dict(quote_id=qid,article_id=key,line_no=line["line_no"],policy_currency=line["currency"],
                           basket_gross=gross,basket_net=net,checkout_discount_pct=rate,
                           extra_at_checkout=difference.quantize(Decimal("0.00000001")),
                           discount_shortfall=difference>Decimal("0.01"), competing_schedules=len(schedules)>1)

    f.observations("quote_checkout_preview",["nx_Knowledge__kav","crm_quote_item_fact"],
        "One prospective quote cost comparison per checkout policy. discount_shortfall means the entire quote "
        "would charge more than the documented tier permits on conversion to purchase in policy currency. "
        "Both gross and net agree on the tier. For commercial approval distinguish cost discrepancies from "
        "item setup rules. No evidence that payment occurred. Verify currency, competing schedules and exceptions.",
        dict(quote_id="VARCHAR",article_id="VARCHAR",line_no="INTEGER",policy_currency="VARCHAR",
             basket_gross="DECIMAL(30,8)",basket_net="DECIMAL(30,8)",checkout_discount_pct="DECIMAL(20,4)",
             extra_at_checkout="DECIMAL(30,8)",discount_shortfall="BOOLEAN",competing_schedules="BOOLEAN"),
        observations(),transform="operating_terms.discount_preview")


def _quote_findings(f):
    """Preserve all concerns at their actual scope, including competing articles."""
    checks = {
        "quote_checkout_preview": ("cost", "checkout", "discount_shortfall AND NOT competing_schedules"),
        "quote_component_checks": ("component", "configuration", "is_violation"),
        "quote_limit_checks": ("metric", "configuration", "is_violation"),
    }
    queries = []
    parents = []
    for table,(kind,scope,condition) in checks.items():
        if table not in f.tables:
            continue
        expression = kind if kind=="metric" else f"'{kind}'"
        parents.append(table)
        queries.append(f"SELECT quote_id, article_id, {expression} AS aspect, '{scope}' AS scope_level,"
                       f" line_no FROM {table} WHERE {condition}")
    if not parents:
        return
    f.add("quote_review_findings",parents,
          "Commercial policy review by quote, scope and article. aspect = cost refers to the entire "
          "checkout amount; component, quantity, unit price or discount are item configuration issues. "
          "An approval may have multiple findings. Match the requested aspect and grain. The number of "
          "lines affected or lexical ordering of an ID is not policy priority. Preserve all for review.",
          "WITH candidates AS ("+" UNION ALL ".join(queries)+""")
           SELECT quote_id,article_id,aspect,scope_level,count(*) AS instances,min(line_no) AS first_clause
           FROM candidates GROUP BY 1,2,3,4""", materialize=True)


def _durations(f, service, service_offers):
    if not ({"crm_case_fact","crm_order_item_fact"} <= f.tables.keys()
            and f.matches(nx_EmailMessage="Id ParentId FromAddress TextBody parsed_MessageDate",nx_User="Id Email",nx_Contact="Id Email")
            and f.distinct("nx_EmailMessage","Id")):
        return
    # A single staff account, no address shared with a contact. Use only
    # the linked item, never all of this customer's unrelated purchases.
    records=f.db.execute("""
        WITH staff AS (
              SELECT lower(trim(Email)) AS sender,min(Id) AS agent
              FROM nx_User WHERE NULLIF(trim(Email),'') IS NOT NULL GROUP BY 1 HAVING count(*)=1)
        SELECT c.case_id,m.Id,s.agent,c.order_item_id,i.quantity,m.TextBody,m.parsed_MessageDate,i.effective_at
        FROM nx_EmailMessage m JOIN staff s ON lower(trim(m.FromAddress))=s.sender
        JOIN crm_case_fact c ON c.case_id=m.ParentId
        JOIN crm_order_item_fact i ON i.order_item_id=c.order_item_id AND i.account_id=c.account_id
        WHERE NOT EXISTS (SELECT 1 FROM nx_Contact p WHERE lower(trim(p.Email))=s.sender)
          AND i.quantity>0""").fetchall()

    named_cases=set()
    def named_terms():
        for case,mid,agent,item,qty,text,sent,purchased in records:
            for name,line in offer_windows.proposals(text,service_offers):
                rules=service_offers[name]
                keys={k for k,_ in rules}
                if len(keys)!=1:
                    continue
                named_cases.add(case)
                for result in offer_windows.check([r for k,r in rules],sent,purchased):
                    yield dict(case_id=case,message_id=mid,agent_id=agent,order_item_id=item,
                               message_line=line,article_id=next(iter(keys)),**result)

    f.observations("case_offer_windows",
        ["crm_case_fact","crm_order_item_fact","nx_EmailMessage","nx_Contact","nx_User","nx_Knowledge__kav"],
        "One clause for an offer made by identified staff. Matched by exact service in message and policy. "
        "article_id identifies the offer policy. days is the clause duration, elapsed_days is counted from "
        "the stated anchor to the message. window_status separates outside_window, within_window, "
        "interpretation_needed (minimum vs maximum unclear), conflict, missing_clock. "
        "exceeds_stated_days is a screening flag, not proof of a breach. Do not impute activation from purchase.",
        dict(case_id="VARCHAR",message_id="VARCHAR",agent_id="VARCHAR",order_item_id="VARCHAR",
             message_line="INTEGER",article_id="VARCHAR",offer="VARCHAR",anchor="VARCHAR",mode="VARCHAR",
             days="INTEGER",policy_line="INTEGER",elapsed_days="INTEGER",window_status="VARCHAR",
             exceeds_stated_days="BOOLEAN",needs_review="BOOLEAN"),
        named_terms(),transform="offer_windows.check")

    def messages():
        for case,mid,agent,item,qty,text,_,_ in records:
            for statement in terms.duration_statements(text):
                for key, schedule in service.items():
                    limits = terms.duration_review(schedule,qty,statement)
                    if not limits:
                        continue
                    yield dict(case_id=case,message_id=mid,agent_id=agent,order_item_id=item,
                               separate_service_offered=case in named_cases,
                               quantity=qty,article_id=key,message_line=statement["line_no"],
                               service=statement["service"],stated_min_days=statement["min_days"],
                               stated_max_days=statement["max_days"],estimate=statement["estimate"],**limits)

    f.observations("case_service_policy_checks",
        ["crm_case_fact","crm_order_item_fact","nx_EmailMessage","nx_Contact","nx_User","nx_Knowledge__kav"],
        "Attributed service communications compared with the documented volume schedule on the linked item. "
        "exceeds_range is a timing discrepancy: even the stated minimum exceeds the higher neighboring "
        "duration. article_id identifies the conflicting policy. Estimates, in-between volumes and conditions "
        "require review of service scope and applicability. A separate service offered in the thread may have "
        "its own scope; ordered quantity does not establish service quantity. No finding of misconduct.",
        dict(case_id="VARCHAR",message_id="VARCHAR",agent_id="VARCHAR",order_item_id="VARCHAR",
             quantity="DECIMAL(20,4)",article_id="VARCHAR",message_line="INTEGER",service="VARCHAR",
             stated_min_days="INTEGER",stated_max_days="INTEGER",estimate="BOOLEAN",
             lower_units="INTEGER",upper_units="INTEGER",lower_days="INTEGER",upper_days="INTEGER",
             exact_volume="BOOLEAN",exceeds_range="BOOLEAN",requires_review="BOOLEAN",separate_service_offered="BOOLEAN"),
        messages(),transform="operating_terms.duration_review")
    _case_referrals(f)


def _case_referrals(f):
    """Retain document conflicts and their actual scope of applicability.

    A comparative alert is eligible for document retrieval. A decision on
    conduct requires a verified exception, not just the retrieved document.
    An unrelated service's volume is never the new service's volume.
    """
    streams={
      "case_offer_windows":"""
        SELECT case_id,message_id,agent_id,order_item_id,message_line,article_id,
               'named_offer' AS scope_level,
               CASE WHEN window_status='outside_window' THEN 'direct'
                    WHEN window_status='interpretation_needed' AND exceeds_stated_days THEN 'conditional'
                    WHEN window_status IN ('missing_clock','conflict') THEN 'unresolved'
                    ELSE 'no_discrepancy' END AS evidence_status, window_status AS basis
        FROM case_offer_windows""",
      "case_service_policy_checks":"""
        SELECT case_id,message_id,agent_id,order_item_id,message_line,article_id,
               'base_schedule' AS scope_level,
               CASE WHEN NOT exceeds_range THEN 'no_discrepancy'
                    WHEN separate_service_offered THEN 'unresolved'
                    WHEN estimate OR NOT exact_volume OR requires_review THEN 'conditional'
                    ELSE 'direct' END AS evidence_status,
               CASE WHEN separate_service_offered THEN 'verify_service_scope'
                    WHEN NOT exact_volume THEN 'verify_volume'
                    WHEN estimate THEN 'estimate' ELSE 'schedule' END AS basis
        FROM case_service_policy_checks"""
    }
    sources=[name for name in streams if name in f.tables]
    if not sources:
        return
    f.add("case_review_findings",sources,
        "Source-linked policy review by case and article. One row per document and communication. "
        "For article retrieval, review_priority 1 indicates the most specific relevant discrepancy. "
        "Direct observations precede conditional discrepancies. Null priority means no attributable "
        "discrepancy. Unresolved clocks are preserved. A referral is not a verdict: verified_exception "
        "requires a direct observation without unresolved conditions. Do not act on a referral alone.",
        "WITH entries AS ("+" UNION ALL ".join(streams[name] for name in sources)+"""),
          by_message AS (
            SELECT case_id,message_id,agent_id,order_item_id,article_id,scope_level,
                   min(message_line) AS first_message_line,
                   string_agg(DISTINCT basis,',' ORDER BY basis) AS checks,
                   bool_or(evidence_status='direct') AS direct_exception,
                   bool_or(evidence_status='conditional') AS conditional_exception,
                   bool_or(evidence_status='unresolved') AS unresolved
            FROM entries GROUP BY 1,2,3,4,5,6),
          assessed AS (
            SELECT *,direct_exception AND NOT unresolved AND NOT conditional_exception AS verified_exception,
                   CASE WHEN direct_exception AND NOT unresolved AND NOT conditional_exception THEN 0
                        WHEN direct_exception OR conditional_exception THEN 1 END AS severity
            FROM by_message)
        SELECT * EXCLUDE (severity), CASE WHEN severity IS NOT NULL THEN dense_rank() OVER
            (PARTITION BY case_id ORDER BY severity ASC NULLS LAST, (scope_level='named_offer') DESC)
            END AS review_priority
        FROM assessed""",materialize=True)
