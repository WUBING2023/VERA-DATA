"""Evidence boundaries for service incidents and descriptive product lookups.

Only pre-authorised relations and strings from the original request can enter
the probes. A vocabulary match never attests the owner's identity.
"""
import json
import re
from threading import Timer

from .sql_checks import quote


def key(name):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]","",name.casefold().removesuffix("__c"))


def incident_scope(request,catalog):
    """Avoid crossing from one support incident to unrelated sales activity.

    Only activate for incident conduct when case-linked evidence is available.
    Without a declared path, neither account nor product is a document key.
    """
    if not (re.search(r"\b(?:case|ticket|incident)\b|工单|投诉单",request,re.I)
            and re.search(r"\b(?:breach\w*|violat\w*|compliance|misconduct)\b|违规|违反|合规",request,re.I)
            and not re.search(r"\b(?:quot(?:e[ds]?|ation[s]?)|proposal[s]?)\b|报价",request,re.I)):
        return {}
    direct=[]
    blocked=[]
    for table,spec in catalog.items():
        cols=set(map(key,spec["columns"]))
        incident=not cols.isdisjoint({"caseid","ticketid","incidentid","工单号","投诉单号"})
        sales=not cols.isdisjoint({"quoteid","quotationid","报价单号"})
        if incident and sales:
            return {}
        if incident and not cols.isdisjoint({"messageid","body","textbody","message","correspondence",
                                              "正文","沟通内容","录音转写"}):
            direct.append(table)
        if (sales or re.fullmatch(r"(?:(?:nx|crm))?(?:quote|quotation)(?:lineitem|s|lines?)?|报价单(?:明细)?",key(table))):
            if incident:
                return {}
            blocked.append(table)
    if not direct or not blocked:
        return {}
    return dict(primary=sorted(direct),excluded=sorted(blocked))


INCIDENT_RULE=("\nThis is an incident-specific conduct check. Select the requested incident first. "
               "Use its own case messages and linked transaction with the applicable policy. "
               "Sales quotes are not linked to this incident; shared customer, agent or product alone "
               "does not establish that a sale is its subject. For article ID retrieval identify the "
               "most specific measured policy discrepancy, including conditional referrals. A verdict "
               "on actual conduct requires verified evidence. "
               "Lack of evidence does not certify compliance. Incident messages: ")


# Probe only noun-like spans immediately attached to a purchase verb.
_DESC=re.compile(
    r"\b(?:(?:the|an?|which|what|that|my)\s+)?"
    r"(?P<desc>[a-z]{2,22}(?:\s+[a-z]{2,22}){0,5}?)"
    r"\s+(?:(?:that|which)\s+)?(?:i|we|they|the (?:buyer|customer))\s+"
    r"(?:(?:have|had)\s+)?(?:purchased|ordered|bought|bought back)\b",re.I)
_IGNORED=frozenset("what who which was are have from show give send find tell can could would please me "
                   "of is our the that for this one any where did all id my product products item items".split())
_NEG=re.compile(r"""["“”‘’]|(?<!\w)'|\b(?:except|exclude\w*|not|without|excluding|never|instead|only named|exact\w*|"""
                r"""called|named|sku|serial|model|must|code|literal\w*|either|and|or)\b|精确|除了|排除|型号|必须""",re.I)


def purchase_spans(text):
    sentence=re.split(r"[?？。!\n]",text,maxsplit=1)[0]
    if _NEG.search(text) or re.search(r"\d|[-_+]",sentence):
        return []
    m=_DESC.search(sentence)
    if not m:
        return []
    spans=[(i.start(),i.end()) for i in re.compile("[a-z]{2,22}",re.I).finditer(text,*m.span("desc"))
           if i[0].casefold() not in _IGNORED]
    return spans if 2<=len(spans)<=5 else []


def purchase_terms(db,catalog,request):
    """Return positions + support for user-provided tokens, never cell values."""
    import duckdb
    spans=purchase_spans(request)
    if not spans:
        return []
    fields=[]
    for t,meta in catalog.items():
        for c,kind in meta["columns"].items():
            if (key(c) in {"productterms","itemterms","productkeywords","itemkeywords"}
                    and str(kind).upper() in {"VARCHAR[]","TEXT[]"}):
                fields.append((0,t,c))
            elif (key(c) in {"productname","itemname","producttitle","itemtitle","productdescription","itemdescription"}
                    and str(kind).upper() in {"TEXT","VARCHAR"}):
                fields.append((1,t,c))
    if not fields:
        return []
    # A single aggregated scan, bound values, and no row result release.
    choices=[]
    clock=Timer(2.5,db.interrupt)
    clock.daemon=True
    clock.start()
    try:
        for scalar,table,column in sorted(fields)[:3]:
            col=quote(column)
            words=(rf"regexp_extract_all(lower({col}), '[\p{{L}}\p{{N}}]+')" if scalar else
                   f"list_transform({col},word -> lower(word))")
            probes=[f"bool_or(list_contains({words},?))" for _ in spans]
            result=db.execute("SELECT "+",".join(probes)+" FROM "+quote(table),
                              [request[a:b].lower() for a,b in spans]).fetchone()
            if any(result) and not all(result):
                choices.append(dict(table=table,field=column,is_list=not scalar,terms=[
                    dict(span=[a,b],present=bool(ok)) for (a,b),ok in zip(spans,result,strict=True)]))
            if not scalar and any(result):
                break
    except duckdb.Error:
        return []
    finally:
        clock.cancel()
        clock.join()
    return choices


def purchase_guide(request,measurements):
    if not measurements:
        return ""
    data=[dict(table=x["table"],field=x["field"],tokens=[
        [request[t["span"][0]:t["span"][1]].lower(),t["present"]] for t in x["terms"]])
          for x in measurements]
    return ("\nDescriptive purchase lookup. Only words in the request were tested against "
            "approved fields (lowercase token, observed anywhere). The description is not a formal "
            "title. Prefer all supported tokens as whole words in the designated field, using "
            "list_contains for typed word lists. An absent token cannot be an exact word filter. "
            "Retain the purchaser link and purchase-date window. Only identify an unambiguous candidate "
            "within that scope. If distinct products remain, do not choose one by guessing. "
            "Account linkage does not prove personal ownership. "+json.dumps(data,ensure_ascii=False))
