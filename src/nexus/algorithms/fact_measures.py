"""Unit-bearing numerical observations and population-preserving aggregations.

Reimplements the V12 source views from stockmarket_year_facts,
replay_stockmarket_issuer_names and typed_followup_facts. Source codes are
interpreted under their documented exchange dictionary only.
"""
from __future__ import annotations
import math
import re

_EXCHANGES = {"A":"nyse mkt","N":"nyse","P":"nyse arca","Z":"bats global markets","V":"iexg","Q":"nasdaq"}
_TIERS = {"Q":"nasdaq global select market","G":"nasdaq global market","S":"nasdaq capital market"}
_AFFIX = r"(?:Inc(?:orporated)?\.?|Corp(?:oration)?\.?|Ltd\.?|Limited|L\.L\.C\.|LLC|P\.L\.C\.|PLC|S\.A\.|N\.V\.)"
_START = re.compile(rf"^([A-Z][\w&’'.,/ -]{{1,120}}?\s+{_AFFIX})(?=\s|,|$)")
_EXTRA = re.compile(r"^([^\r\n]{2,175}?)\s+(?:includes|supplies|targets|exposes|generates|"
                    r"enables|distributes|facilitates|trades|gives|allows)\b")
_APPOSITIVE = re.compile(r",\s*(?:based in|headquartered in|which is based in)\b", re.I)


def issuer(name,text):
    text=(text or "").strip()
    hit=_EXTRA.match(text)
    if hit and (not name or len(hit[1])<len(name)):
        name=hit[1]
    if name:
        return _APPOSITIVE.split(name,1)[0].strip()
    if m:=_START.match(text):
        if not re.search(r" (?:specializes|offers|provides|trades) ",m[1]):
            return m[1]
    return None


def market(f):
    if not (f.matches(nx_all_shards="Date Symbol Open High Low Close Volume",nx_stockinfo="Symbol ETF company_name")
            and "Adj Close" in f.inputs["nx_all_shards"]["columns"]
            and {"Company Description","Listing Exchange","Market Category","Financial Status"} <=
                f.inputs["nx_stockinfo"]["columns"].keys() and f.distinct("nx_stockinfo","Symbol")):
        return

    def translate(field,items):
        return f'CASE "{field}" '+ " ".join(f"WHEN '{a}' THEN '{b}'" for a,b in items.items())+" END"
    f.db.create_function("nx_clean_issuer",issuer,["VARCHAR","VARCHAR"],"VARCHAR",null_handling="special")
    f.add("listed_securities",["nx_stockinfo"],
          "One security per symbol. company_name is the inferred display name from description. market_tags "
          "contains exact lowercase exchange and segment names: "+", ".join([*_EXCHANGES.values(),*_TIERS.values()])+
          ". financially_troubled means delinquent or deficient by the listing status code. Missing stays NULL.",
          f"""SELECT Symbol AS symbol,nx_clean_issuer(company_name,"Company Description") AS company_name,
                     "Company Description" AS description,
                     CASE WHEN ETF IN ('Y','N') THEN ETF='Y' END AS is_etf,
                     "Listing Exchange" AS listing_code,{translate('Market Category',_TIERS)} AS market_category,
                     list_sort(list_distinct([{translate('Listing Exchange',_EXCHANGES)},market_category])) AS market_tags,
                     CASE WHEN "Financial Status" IN ('D','E','G','H','J','K') THEN true
                          WHEN "Financial Status" IN ('N','Q') THEN false END AS financially_troubled
              FROM nx_stockinfo""",materialize=True)
    # Keep the day series in a lazy projection. Annual aggregates never have to allocate
    # one array per instrument per year over all history.
    f.add("security_days",["nx_all_shards"],
          "One original security day. intraday_range_fraction=(high-low)/low for positive lows. "
          "Use symbol to join listed_securities before reporting issuer names or exchange labels.",
          """SELECT Symbol AS symbol,"Date" AS traded_on,year("Date") AS trading_year,
                    "Open","Close","Low","High","Adj Close" AS adjusted_close,"Volume",
                    CASE WHEN "Low">0 THEN ("High"-"Low")/"Low" END AS intraday_range_fraction
             FROM nx_all_shards""")
    f.add("security_year_facts",["listed_securities","security_days"],
          "One row per matched ticker and observed calendar year. Includes listed_securities metadata. "
          "Use list_contains(market_tags, lowercase_label) for exchange and segment. up_days count close>open, "
          "down_days close<open, net_up_days=up_days-down_days. peak_adjusted_close is the year maximum. "
          "average_daily_volume ignores nulls. Use security_days for any individual day threshold.",
          """WITH annual AS (
               SELECT symbol,trading_year,count(*) AS trade_days,count_if("Close">"Open") AS up_days,
                 count_if("Close"<"Open") AS down_days,up_days>down_days AS more_up_than_down,
                 up_days-down_days AS net_up_days,max(adjusted_close) AS peak_adjusted_close,
                 avg("Volume") AS average_daily_volume
               FROM security_days GROUP BY symbol,trading_year)
             SELECT m.*,a.* EXCLUDE(symbol) FROM listed_securities m JOIN annual a USING(symbol)""")
    f.replace("nx_stockinfo","nx_all_shards")


def pearson_binary(positive, totals):
    """Pearson independence statistic on a k-by-2 table. Empty marginals are undefined."""
    if not positive or not totals or len(positive)!=len(totals) or not 2<=len(totals)<=100000:
        return None
    if any(p is None or n is None or not (0<=p<=n and n>0) for p,n in zip(positive,totals)):
        return None
    successes,total=sum(positive),sum(totals)
    if not 0<successes<total:
        return None
    return math.fsum((p*total-n*successes)**2/(n*successes*(total-successes)) for p,n in zip(positive,totals))


def observations(f):
    if not f.matches(nx_clinical_info="participant_token unambiguous_Patient_description_code sex_text "
                     "vital_status_text histological_type",Mutation_Data="ParticipantBarcode Hugo_Symbol FILTER",
                     RNASeq_Expression="ParticipantBarcode SampleBarcode AliquotBarcode SampleType Symbol normalized_count"):
        return
    if not f.distinct("nx_clinical_info","participant_token"):
        return
    f.db.create_function("nx_pearson_binary",pearson_binary,["BIGINT[]","BIGINT[]"],"DOUBLE",null_handling="special")
    # Keep the registry value separate from the display name and site.
    # Suppress invalid keys, never a participant or an observation.
    code, note = "", ""
    if f.matches(nx_clinical_info="icd_o_3_histology"):
        code = (", CASE WHEN regexp_full_match(trim(icd_o_3_histology),'[0-9]{4}/[0-9]') "
                "THEN trim(icd_o_3_histology) END AS histology_code")
        note = ("histology is the source display name. histology_code is the separate ICD-O-3 morphology "
                "identifier. Group by the requested representation. With no explicit preference, the registry "
                "policy prefers codes only when they strictly refine names without conflict or missing values "
                "among the included records. Otherwise use names. Return a single grouping dimension. ")
        f.constraints.append(dict(table="clinical_cohort",code="histology_code",display="histology",
                                  source_code="icd_o_3_histology",source_display="histological_type",
                                  policy="lossless_refinement"))
    f.add("clinical_cohort",["nx_clinical_info"],
          "One participant. "+note+"cohort_code uses only disease names unambiguously defined by the documentation. "
          "sex and vital_status are lowercase. histology_known excludes missing markers, histology_unbracketed "
          "excludes bracketed labels. Join by participant_id. For a k-by-2 Pearson statistic, after grouping "
          "and filtering marginal totals use nx_pearson_binary(list(positives ORDER BY category),"
          "list(totals ORDER BY category)) using integer counts and the same category order. A row category's "
          "marginal total is the number in that category across BOTH outcomes. Individual cells, including "
          "zero cells, are not marginal totals. Apply any marginal threshold to the category size.",
          r"""WITH c AS (SELECT participant_token AS participant_id,unambiguous_Patient_description_code AS cohort_code,
                          sex_text AS sex,vital_status_text AS vital_status,nullif(trim(histological_type),'') AS histology
                         """+code+r""" FROM nx_clinical_info)
              SELECT *,histology IS NOT NULL AND lower(trim(regexp_replace(histology,'^\[(.*)\]$','\1')))
                         NOT IN ('','unknown','not reported','not available','not applicable','n/a') AS histology_known,
                       histology IS NOT NULL AND NOT regexp_full_match(histology,'\[.*\]') AS histology_unbracketed
              FROM c""",materialize=True)
    f.add("expression_observation",["RNASeq_Expression"],
          "One original expression observation. log10_count_plus_one is log10(normalized_count+1) for each "
          "finite nonnegative count, including zero. Invalid observations have a null transform.",
          """SELECT upper(trim(ParticipantBarcode)) AS participant_id,SampleBarcode AS sample_barcode,
                    AliquotBarcode AS aliquot_barcode,SampleType AS sample_type,Symbol AS gene_symbol,
                    normalized_count,coalesce(isfinite(normalized_count) AND normalized_count>=0,false)
                    AS valid_normalized_count,CASE WHEN valid_normalized_count THEN log10(normalized_count+1)
                    END AS log10_count_plus_one FROM RNASeq_Expression""")
    f.add("gene_mutation_carrier",["Mutation_Data"],
          "One row for each observed participant and gene. has_pass_record indicates at least one reliable "
          "FILTER PASS record. For prevalence, start from eligible participants and LEFT JOIN the selected gene "
          "in ON. Absence of a carrier record does not remove a participant from the denominator.",
          """SELECT upper(trim(ParticipantBarcode)) AS participant_id,Hugo_Symbol AS gene_symbol,
                    coalesce(bool_or(upper(trim("FILTER"))='PASS'),false) AS has_pass_record
             FROM Mutation_Data WHERE nullif(trim(ParticipantBarcode),'') IS NOT NULL
             AND nullif(trim(Hugo_Symbol),'') IS NOT NULL GROUP BY 1,2""")
    f.replace("nx_clinical_info","Mutation_Data","RNASeq_Expression")
