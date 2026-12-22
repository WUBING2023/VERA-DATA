"""Typed versions, repository assets and operational event facts.

V12: dab_package_project_facts, github_repository_facts, typed_followup_facts
and crm_lifecycle_facts. Recompute per connection, never read their caches.
"""
from __future__ import annotations


def packages(f):
    if not f.matches(nx_packageinfo="System Name Version Licenses is_release version_ordinal",
                     project_packageversion="System Name Version ProjectName ProjectType RelationType RelationProvenance",
                     nx_project_info="repository reported_stars reported_forks reported_open_issues license_tags"):
        return
    # Metadata can contain repeated snapshots of the same identity. Collapse
    # each side *before* counting observations on the link table. A conflicting
    # attribute has no single value; never pick a winner by input order.
    f.add("package_project_facts",["nx_packageinfo","project_packageversion","nx_project_info"],
          "One row per documented package-version/project link with matching metadata. ProjectLicenseIds is "
          "a list for the project. PackageLicenses belongs to the version. Multiple evidence paths such as "
          "source and issue links are collapsed into RelationTypes. One project can appear in multiple releases. "
          "Rank DISTINCT projects by ProjectName for project questions. Use package_release_facts for package questions.",
          """WITH projects AS MATERIALIZED (
               SELECT repository,
                      CASE WHEN count(DISTINCT row(reported_stars))=1 THEN min(reported_stars) END reported_stars,
                      CASE WHEN count(DISTINCT row(reported_forks))=1 THEN min(reported_forks) END reported_forks,
                      CASE WHEN count(DISTINCT row(reported_open_issues))=1 THEN min(reported_open_issues) END reported_open_issues,
                      CASE WHEN count(DISTINCT row(license_tags))=1 THEN min(license_tags) END license_tags
               FROM nx_project_info WHERE repository IS NOT NULL GROUP BY repository),
             links AS MATERIALIZED (
               SELECT m.System,m.Name,m.Version,m.ProjectName,m.ProjectType,m.RelationType,m.RelationProvenance,
                      p.reported_stars AS GitHubStars,p.reported_forks AS GitHubForks,
                      p.reported_open_issues AS OpenIssues,p.license_tags AS ProjectLicenseIds
               FROM project_packageversion m JOIN projects p ON m.ProjectName=p.repository
               WHERE m.System IS NOT NULL AND m.Name IS NOT NULL AND m.Version IS NOT NULL),
             versions AS (
               SELECT p.System,p.Name,p.Version,
                      CASE WHEN count(DISTINCT row(p.Licenses))=1 THEN min(p.Licenses) END AS Licenses,
                      CASE WHEN count(DISTINCT row(p.is_release))=1 THEN min(p.is_release) END AS is_release,
                      CASE WHEN count(DISTINCT row(p.version_ordinal))=1 THEN min(p.version_ordinal) END AS version_ordinal,
                      count(DISTINCT row(p.is_release,p.version_ordinal))>1 AS disputed
               FROM nx_packageinfo p SEMI JOIN links l USING(System,Name)
               GROUP BY p.System,p.Name,p.Version),
             family AS (
               SELECT *,CASE WHEN NOT bool_or(disputed) OVER releases
                             THEN max(version_ordinal) FILTER(WHERE is_release) OVER releases END AS last_release
               FROM versions WINDOW releases AS (PARTITION BY System,Name))
             SELECT l.System,l.Name AS PackageName,l.Version AS PackageVersion,
                    l.ProjectName,l.ProjectType,l.GitHubStars,l.GitHubForks,l.OpenIssues,l.ProjectLicenseIds,
                    list_sort(list(DISTINCT l.RelationType)) AS RelationTypes,
                    list_sort(list(DISTINCT l.RelationProvenance)) AS EvidenceSources,
                    count(*) AS SupportingLinks,
                    p.Licenses AS PackageLicenses,p.is_release AS IsRelease,
                    p.version_ordinal AS VersionOrdinal,
                    CASE WHEN p.version_ordinal IS NOT NULL THEN p.is_release AND
                       p.version_ordinal=p.last_release END AS AtHighestReleaseOrdinal
             FROM links l JOIN family p USING(System,Name,Version) GROUP BY ALL""",materialize=True)
    f.add("package_release_facts",["package_project_facts"],
          "One row per (System,PackageName,PackageVersion), all linked versions. AtHighestReleaseOrdinal=true "
          "marks latest releases using ALL versions including unlinked ones before joining. GitHubStars and "
          "GitHubForks are maximum observed values across linked GitHub projects. Tied versions remain "
          "separate. Use the project-level relation for filtering by project license or identifying projects.",
          """SELECT System,PackageName,PackageVersion,bool_and(IsRelease) AS IsRelease,
                max(VersionOrdinal) AS VersionOrdinal,bool_and(AtHighestReleaseOrdinal) AS AtHighestReleaseOrdinal,
                count(DISTINCT ProjectName) AS ProjectCount,
                max(GitHubStars) FILTER(WHERE upper(ProjectType)='GITHUB') AS GitHubStars,
                max(GitHubForks) FILTER(WHERE upper(ProjectType)='GITHUB') AS GitHubForks
             FROM package_project_facts GROUP BY System,PackageName,PackageVersion""")
    f.replace("nx_packageinfo","nx_project_info","project_packageversion")


def repositories(f):
    if not f.matches(files="repo_name path ref mode symlink_target id",
                     contents="id sample_repo_name sample_ref sample_path sample_symlink_target content repo_data_description",
                     commits="repo_name commit subject message", licenses="repo_name license",
                     languages="repo_name language_description",nx_repository_languages="repo_name language byte_count",
                     nx_repository_files="repo_name file_id path ref symlink_target file_name extension is_binary copy_count content"):
        return
    if not f.distinct("contents","id"):
        return
    # Filter the directory to observed repository keys before parsing prose.
    # This avoids expanding millions of unrelated language rows in memory.
    f.add("repository_metadata",["files","contents","commits","languages","licenses"],
          "One row per observed repository. languages and licenses are lowercase lists. main_language is the "
          "language with most bytes (NULL on tie). Unknown language profiles are NULL.",
          r"""WITH k AS MATERIALIZED (
                 SELECT repo_name FROM files WHERE repo_name IS NOT NULL
                 UNION SELECT repo_name FROM commits WHERE repo_name IS NOT NULL
                 UNION SELECT sample_repo_name FROM contents WHERE sample_repo_name IS NOT NULL),
              docs AS MATERIALIZED (
                 SELECT repo_name,CASE WHEN count(distinct language_description)=1 THEN min(language_description)
                                  END AS language_description FROM languages SEMI JOIN k USING(repo_name)
                 GROUP BY repo_name),
              prose AS (SELECT repo_name,regexp_replace(regexp_replace(regexp_replace(language_description,
                '^(The codebase includes: |This repository is mainly written in |The majority of the code is in |While most of the project is built in |This project is built entirely in |Nearly all of the code is in )',''),
                ', (with additional code in |followed by |it also incorporates )',', ','g'),
                ', totaling ([0-9,]+) bytes\.', ' (\1 bytes)') AS body FROM docs),
              parsed AS (SELECT repo_name,unnest(regexp_extract_all(body,
                '(?:^|, )([^,]+?) \(([0-9,]+) bytes(?: of code)?\)', ['lang','amount'])) AS kv FROM prose),
              tags AS (SELECT repo_name,lower(trim(kv.lang)) AS lang,try_cast(replace(kv.amount,',','') AS BIGINT) AS n
                       FROM parsed),
              usage AS (SELECT *,max(n) OVER (PARTITION BY repo_name) AS peak FROM tags),
              classified AS (SELECT repo_name,list(lang ORDER BY lang) AS languages,
                     CASE WHEN count_if(n=peak)=1 THEN max(lang) FILTER(WHERE n=peak) END AS main_language
                     FROM usage GROUP BY repo_name HAVING count(*)=count(DISTINCT lang) AND count(*)=count(n)),
              license_info AS (SELECT repo_name,list_sort(list(DISTINCT lower(license))) AS licenses
                             FROM licenses SEMI JOIN k USING(repo_name) WHERE nullif(trim(license),'') IS NOT NULL
                             GROUP BY repo_name)
              SELECT k.repo_name AS repository,c.languages,c.main_language,l.licenses,d.language_description
              FROM k LEFT JOIN docs d USING(repo_name) LEFT JOIN classified c USING(repo_name)
              LEFT JOIN license_info l USING(repo_name)""",materialize=True)
    notes=(" languages and licenses are lowercase lists (list_contains), main_language by most bytes, "
           "NULL when unknown. Lowercase file_name and extension (including the leading dot), original path. "
           "copy_count counts occurrences reported in blob metadata, independent of the sample file rows.")
    f.add("repository_files",["nx_repository_files","repository_metadata"],
          "One actual files-table path occurrence. file_id identifies a possibly shared blob. "
          "Blob details and content are optional. content already comes from the unique blob by ID. "
          "For content-defined prevalence use only rows with content IS NOT NULL and known eligibility. "
          "There is no need to join the sample repository. A file is identified by file_id, with path as its readable "
          "name and repository as its enclosing owner. Join by occurrence repository."+notes,
          """SELECT t.repo_name AS repository,t.file_id,t.path,t.file_name,t.extension,t.ref,t.symlink_target,
                    t.is_binary,t.copy_count,t.content,t.repo_data_description AS file_description,
                    m.* EXCLUDE(repository)
             FROM nx_repository_files t LEFT JOIN repository_metadata m ON t.repo_name=m.repository""")
    f.tables["repository_files"]["row_origin"]="files"
    f.add("repository_blobs",["contents","repository_metadata"],
          "One row per contents blob. The sample path and repository belong to its example. "
          "Use repository_files for actual files occurrences."+notes,
          r"""SELECT b.sample_repo_name AS repository,b.id AS file_id,b.sample_path AS path,
                     lower(regexp_extract(replace(b.sample_path,chr(92),'/'),'[^/]+$')) AS file_name,
                     lower(nullif(regexp_extract(b.sample_path,'(\.[a-zA-Z0-9]+)$',1),'')) AS extension,
                     b.sample_ref AS ref,b.sample_symlink_target AS symlink_target,
                     CASE WHEN regexp_matches(b.repo_data_description,'(?i)\bnon[- ]binary\b') THEN false
                          WHEN regexp_matches(b.repo_data_description,'(?i)\bbinary\b') THEN true END AS is_binary,
                     try_cast(replace(regexp_extract(b.repo_data_description,'(?i)\b([0-9][0-9,]*)\s+(?:times|copies)\b',1),
                               ',','') AS BIGINT) AS copy_count,b.content,b.repo_data_description AS file_description,
                     m.* EXCLUDE(repository)
              FROM contents b LEFT JOIN repository_metadata m ON b.sample_repo_name=m.repository""")
    f.tables["repository_blobs"]["row_origin"]="contents"
    f.add("repository_commits",["commits","repository_metadata"],
          "One original commit. message_length counts message characters. languages and licenses are lowercase "
          "lists, main_language by most bytes, NULL on ties or missing information.",
          """SELECT c.repo_name AS repository,c."commit" AS commit_id,c.subject,c.message,
                     length(c.message) AS message_length,m.* EXCLUDE(repository)
              FROM commits c LEFT JOIN repository_metadata m ON c.repo_name=m.repository""")
    f.replace("nx_repository_files","nx_repository_languages","contents","files","commits","licenses","languages")


def operations(f):
    if not f.matches(nx_Case="Id AccountId ContactId OwnerId IssueId__c OrderItemId__c parsed_CreatedDate parsed_ClosedDate",
                     nx_CaseHistory__c="Id CaseId__c OldValue__c NewValue__c Field__c parsed_CreatedDate",
                     nx_User="Id",nx_OrderItem="Id OrderId Product2Id Quantity UnitPrice",nx_Account="Id ShippingState",
                     nx_Contact="Id AccountId",nx_Product2="Id Name Description",nx_Order="Id AccountId OwnerId parsed_EffectiveDate",
                     nx_Opportunity="Id OwnerId AccountId ContactId ContractID__c parsed_CreatedDate parsed_CloseDate",
                     nx_Contract="Id parsed_CompanySignedDate"):
        return
    # Do not fan out cases, lines or opportunities on dirty master-data keys.
    if not all(f.distinct(t,"Id") for t in ("nx_Case","nx_User","nx_Account","nx_Contact","nx_OrderItem",
                                            "nx_Product2","nx_Order","nx_Opportunity","nx_Contract")):
        return
    f.add("crm_case_owner_event",["nx_CaseHistory__c","nx_User"],
          "One Owner Assignment history event. Initial assignment has no previous agent. A transfer has "
          "two distinct users: from_agent_id gave the case to to_agent_id. IDs are trimmed source IDs.",
          """SELECT h.Id AS assignment_id,h.CaseId__c AS case_id,h.parsed_CreatedDate AS assigned_at,
                 prev.Id AS from_agent_id,nxt.Id AS to_agent_id,coalesce(prev.Id<>nxt.Id,false) AS is_transfer
             FROM nx_CaseHistory__c h
             LEFT JOIN nx_User prev ON ltrim(trim(h.OldValue__c),'#')=prev.Id
             LEFT JOIN nx_User nxt ON ltrim(trim(h.NewValue__c),'#')=nxt.Id
             WHERE h.Field__c='Owner Assignment'""",materialize=True)
    f.add("crm_case_fact",["nx_Case","nx_Account","nx_OrderItem","crm_case_owner_event"],
          "One case. Product from its order item, shipping_state from its account. closure_seconds is elapsed "
          "time between opening and closing. assignment_events includes initial assignment. transfer_events "
          "counts changes between agents. Case owner is the current owner.",
          """WITH a AS (SELECT case_id,count(*) AS n,count_if(is_transfer) AS transfers
                         FROM crm_case_owner_event GROUP BY case_id)
             SELECT c.Id AS case_id,c.AccountId AS account_id,c.ContactId AS contact_id,c.OwnerId AS owner_id,
                    c.IssueId__c AS issue_id,c.OrderItemId__c AS order_item_id,i.OrderId AS order_id,
                    i.Product2Id AS product_id,upper(trim(b.ShippingState)) AS shipping_state,
                    c.parsed_CreatedDate AS opened_at,c.parsed_ClosedDate AS closed_at,
                    date_diff('second',opened_at,closed_at) AS closure_seconds,
                    coalesce(a.n,0) AS assignment_events,coalesce(a.transfers,0) AS transfer_events
             FROM nx_Case c LEFT JOIN nx_OrderItem i ON c.OrderItemId__c=i.Id
             LEFT JOIN nx_Account b ON c.AccountId=b.Id LEFT JOIN a ON c.Id=a.case_id""",materialize=True)
    if f.matches(nx_EmailMessage="Id ParentId Subject TextBody parsed_MessageDate"):
        f.add("case_correspondence",["crm_case_fact","nx_EmailMessage"],
              "Authoritative message-to-support-case link by the parent ID. For agent policy conduct, use "
              "commitments in the specific case communications and that case's transaction if applicable. "
              "A different quote for the same product is never evidence of a breach by this agent.",
              """SELECT m.ParentId AS case_id,m.Id AS message_id,m.parsed_MessageDate AS sent_at,
                        m.Subject AS subject,m.TextBody AS body,c.order_id,c.order_item_id,c.product_id
                 FROM nx_EmailMessage m JOIN crm_case_fact c ON c.case_id=m.ParentId""")
    f.add("crm_case_agent_lifecycle",["crm_case_fact","crm_case_owner_event"],
          "One distinct participating agent and case, including current owner, initial assignee and transfers. "
          "COUNT(*) measures handled case workload. handle_seconds is attributable duration for closed, "
          "single-assignment cases without transfers. Missing duration does not remove workload.",
          """WITH participants AS (SELECT case_id,owner_id AS agent_id FROM crm_case_fact
                   UNION SELECT case_id,from_agent_id FROM crm_case_owner_event
                   UNION SELECT case_id,to_agent_id FROM crm_case_owner_event)
             SELECT p.case_id,p.agent_id,c.opened_at,c.closed_at,c.assignment_events,c.transfer_events,
                    CASE WHEN p.agent_id=c.owner_id AND c.assignment_events=1 AND c.transfer_events=0
                    AND c.closure_seconds>=0 THEN c.closure_seconds END AS handle_seconds
             FROM participants p JOIN crm_case_fact c USING(case_id) WHERE nullif(p.agent_id,'') IS NOT NULL""")
    f.add("crm_order_item_fact",["nx_OrderItem","nx_Order","nx_Product2"],
          "One order line, linked to order by order_id. Purchase date is order effective_at. line_amount is "
          "quantity times unit price. Owner and account come from the order, product label from product master.",
          """SELECT i.Id AS order_item_id,i.OrderId AS order_id,o.AccountId AS account_id,o.OwnerId AS order_owner_id,
                    i.Product2Id AS product_id,p.Name AS product_name,o.parsed_EffectiveDate AS effective_at,
                    try_cast(i.Quantity AS DECIMAL(20,4)) AS quantity,try_cast(i.UnitPrice AS DECIMAL(20,4)) AS unit_price,
                    try_cast(i.Quantity AS DECIMAL(20,4))*try_cast(i.UnitPrice AS DECIMAL(20,4)) AS line_amount
             FROM nx_OrderItem i LEFT JOIN nx_Order o ON i.OrderId=o.Id LEFT JOIN nx_Product2 p ON i.Product2Id=p.Id""",
          materialize=True)
    if f.matches(nx_ProductCategoryProduct="ProductId ProductCategoryId",nx_ProductCategory="Id Name"):
        f.add("crm_contact_purchase_evidence",["nx_Contact","crm_order_item_fact","nx_Product2",
                                                "nx_ProductCategoryProduct","nx_ProductCategory"],
              "One contact and item through a common account. Indicates an account purchase, which does not "
              "prove individual ownership. Purchased_at is the order effective date. product_terms is a sorted "
              "list of lowercase words from name, description and categories. Match exact names for formal titles.",
              r"""WITH tags AS (SELECT m.ProductId AS product_id,string_agg(DISTINCT c.Name,' ') AS labels
                       FROM nx_ProductCategoryProduct m JOIN nx_ProductCategory c ON m.ProductCategoryId=c.Id
                       GROUP BY m.ProductId)
                  SELECT c.Id AS contact_id,c.AccountId AS account_id,i.order_id,i.order_item_id,
                         i.effective_at AS purchased_at,i.product_id,i.product_name,
                         list_sort(list_distinct(regexp_extract_all(lower(concat_ws(' ',i.product_name,p.Description,t.labels)),
                                                     '[\p{L}\p{N}]+'))) AS product_terms
                  FROM nx_Contact c JOIN crm_order_item_fact i ON c.AccountId=i.account_id
                  LEFT JOIN nx_Product2 p ON i.product_id=p.Id LEFT JOIN tags t ON i.product_id=t.product_id""")
    f.add("crm_opportunity_cycle",["nx_Opportunity","nx_Contract"],
          "One opportunity. Keep creation, opportunity close, and company contract signature separate. "
          "days_to_company_signature measures elapsed calendar days from opening to company_signed_at. "
          "For completed signature cycles restrict company_signed_at to the reporting period, excluding "
          "incomplete and negative durations. Restrict opened_at instead for an explicitly opened cohort.",
          """SELECT o.Id AS opportunity_id,o.OwnerId AS agent_id,o.AccountId AS account_id,o.ContactId AS contact_id,
                    o.ContractID__c AS contract_id,o.parsed_CreatedDate AS opened_at,o.parsed_CloseDate AS opportunity_closed_at,
                    c.parsed_CompanySignedDate AS company_signed_at,
                    date_diff('day',opened_at,company_signed_at) AS days_to_company_signature
             FROM nx_Opportunity o LEFT JOIN nx_Contract c ON o.ContractID__c=c.Id""")
    if f.matches(nx_Quote="Id OpportunityId parsed_CreatedDate",
                 nx_QuoteLineItem="Id QuoteId Product2Id Quantity UnitPrice Discount TotalPrice OpportunityLineItemId PricebookEntryId") and f.distinct("nx_Quote","Id"):
        f.add("crm_quote_item_fact",["nx_QuoteLineItem","nx_Quote","nx_Product2"],
              "One quote line including source_total_price as recorded, quantity, unit price, discount, and "
              "the original price and product relationships. Discount is a percentage, unit price is before "
              "the discount, source_total_price is after it. created_at is quote creation.",
              """SELECT l.Id AS quote_line_id,l.QuoteId AS quote_id,q.OpportunityId AS opportunity_id,
                     l.OpportunityLineItemId AS opportunity_line_id,l.PricebookEntryId AS pricebook_entry_id,
                     l.Product2Id AS product_id,p.Name AS product_name,try_cast(l.Quantity AS DECIMAL(20,4)) AS quantity,
                     try_cast(l.UnitPrice AS DECIMAL(20,4)) AS unit_price,try_cast(l.Discount AS DECIMAL(20,4)) AS discount,
                     try_cast(l.TotalPrice AS DECIMAL(20,4)) AS source_total_price,q.parsed_CreatedDate AS created_at
                 FROM nx_QuoteLineItem l LEFT JOIN nx_Quote q ON l.QuoteId=q.Id LEFT JOIN nx_Product2 p ON l.Product2Id=p.Id""")
        from . import policy_limits
        policy_limits.install(f)
        f.replace("nx_QuoteLineItem")
