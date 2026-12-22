"""Extract conjunctive item requirements from authorised catalogue and policy text.

The unit of comparison is a single, completely identified set (e.g. a packing
list). A missing rule is never affirmative evidence of compliance. Reject
unrecognised suffixes instead of returning half a compound requirement.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import html
import re
import unicodedata

from .sql_checks import require


def clean(s):
    return " ".join(unicodedata.normalize("NFC",html.unescape(s)).split()).casefold()


_FORBID=re.compile(
    r"\b(?:may|might|can|could|consider|recommended|recommend|except|exceptions?|exempt|unless|if|only|optional|alternatively|"
    r"without|instead|or|any|either|not|no|approval|perhaps|sometimes|alternative|replace|subject to|waiver|"
    r"at least|at most|one of|depending|when(?! (?:buying|purchasing|ordering)))\b"
    r"|若|如果|除非|例外|建议|可选|无需|不必|不需要|不含|至少|任一|或|替换|替代|仅当|豁免|批准|特批|备选|不得|任选|禁止|情形|也可|经同意|酌情|视情况|某些|限于|适用范围|选配",
    re.I)
_NEEDED=re.compile(
    r"\b(?:must (?:also )?(?:include|contain|purchase|order|acquire|be (?:accompanied by|paired with|bundled with))|"
    r"(?:requires?|necessitates?) (?:the inclusion of )?|(?:it['’]s |it is )?essential to (?:purchase|include|order))\b"
    r"|(?:须|需|必须|务必)(?:要|同时|一并|随单|一同|配套|另行|一齐)*(?:配有|包含|包括|随附|搭配|采购|购买|配备|附带|加配|提供|提交|附上|携带|配套|配|附|带|含)",
    re.I)
_SECTION=re.compile(r"^\s*(?:\d{1,3}[.)、]\s*|[-•]\s*)?")
_CONNECTOR=re.compile(r"\s*(?:(?:,\s*)?(?:\band\b|&)\s+|[,，、及和与])\s*(?:the\s+)?",re.I)
_END=re.compile(r"(?:in (?:the|their|your) (?:package|bundle|order|kit)|as part of (?:its|the) (?:package|bundle)|as well)?[。.!]?\s*$",re.I)
_LEAD=re.compile(r"^(?:when (?:buying|ordering|purchasing) |(?:purchasing|buying|ordering|to acquire|to purchase) (?:the )?|"
                 r"采购|选购|购买|订购|使用|申请|领取|申领|发放|配送|配置|启用|办理|安装|开通)?",re.I)
_BRIDGE=re.compile(r"^(?:\s*(?:[，,]\s*)?(?:(?:customers?|users?|buyers?|purchasers?|you|purchaser)\s*)?|时[，,]?|的订单[，,]?|[：:])$")


@dataclass(frozen=True)
class Rule:
    line: int
    subject: str
    requires: tuple[str,...]


class Catalogue:
    """Use the exact catalogue namespace. Even whitespace collisions are reviewed."""

    def __init__(self,items):
        code_to_title={}
        names=defaultdict(set)
        for raw,title in items:
            require(raw is not None and isinstance(title,str) and 0<len(title)<=180 and
                    str(raw).strip() and clean(title),"invalid_catalogue")
            code=str(raw)
            require(code not in code_to_title,"duplicate_code")
            code_to_title[code]=title
            names[clean(title)].add(code)
        require(0<len(code_to_title)<=4096,"invalid_catalogue")
        self.items=code_to_title
        self.buckets=defaultdict(list)
        for label,codes in names.items():
            key=next(iter(codes)) if len(codes)==1 else None
            self.buckets[label[0]].append((label,key))
        for bucket in self.buckets.values():
            bucket.sort(key=lambda x:-len(x[0]))

    def item(self,text):
        if text:
            for label,code in self.buckets.get(text[0],()):
                if text.startswith(label):
                    return code,text[len(label):].strip()
        return None,text

    def parse(self,raw):
        if not isinstance(raw,str) or not raw.strip():
            return [],0
        require(len(raw)<=100000,"large_policy")
        found=[]
        rejected=0
        for line_no,raw_line in enumerate(raw.replace("\\n","\n").splitlines(),1):
            line=clean(_SECTION.sub("",raw_line,1).replace("**",""))
            if not line:
                continue
            if not _NEEDED.search(line):
                continue
            if len(line)>4096 or _FORBID.search(line):
                rejected+=1
                continue
            # Read one positive rule per line. Narrative after a sentence
            # cannot provide a missing required object.
            clause=re.split(r"(?<=[.!])\s+|。",line,1)[0]
            rule=self._clause(clause,line_no)
            if not rule:
                rejected+=1
                continue
            found.append(rule)
        return found,rejected

    def _clause(self,text,line):
        headed=None
        if ":" in text:
            title,body=text.split(":",1)
            if title.endswith((" bundle"," kit"," package")):
                headed,rest=self.item(title.rsplit(" ",1)[0])
                if not headed or rest:
                    return
                text=body.strip()
        pos=_LEAD.match(text).end()
        subject,tail=self.item(text[pos:])
        if not subject or (headed and subject!=headed):
            return
        match=_NEEDED.search(tail)
        if not match or not _BRIDGE.fullmatch(tail[:match.start()].strip()):
            return
        rest=re.sub(r"^(?:the\s+|[：:]\s*)","",tail[match.end():].strip())
        needs=[]
        while True:
            code,rest=self.item(rest)
            if not code or code in needs or code==subject:
                return
            needs.append(code)
            if _END.fullmatch(rest):
                return Rule(line,subject,tuple(needs))
            connector=_CONNECTOR.match(rest)
            if not connector or len(needs)>=16:
                return
            rest=rest[connector.end():]


def compare(catalogue, policies, baskets):
    """No pooling across rows from different scopes. Expects full-scope tuple keys."""
    rules=defaultdict(list)
    seen=set()
    skipped=0
    for ref,body in policies:
        require(ref is not None and str(ref).strip() and str(ref) not in seen,"invalid_policy")
        seen.add(str(ref))
        parsed,unread=catalogue.parse(body)
        skipped+=unread
        for rule in parsed:
            rules[rule.subject].append((str(ref),rule))
    rows=[]
    counts=dict(sets=len(baskets),articles=len(seen),unresolved_clauses=skipped,
                requirements=sum(len(v) for v in rules.values()),checked_sets=0,missing=0)
    for scope,basket in baskets.items():
        require(scope and all(x is not None and str(x).strip() for x in scope),"incomplete_identifier")
        require(all(k in catalogue.items for k in basket),"unknown_item")
        used=False
        for product in sorted(basket):
            for document,rule in rules.get(product,[]):
                used=True
                for need in rule.requires:
                    missing=need not in basket
                    counts["missing"]+=int(missing)
                    rows.append([*scope,document,rule.line,product,need,"缺少" if missing else "已列出"])
                    require(len(rows)<=100000,"excessive_combinations")
        counts["checked_sets"]+=int(used)
    counts["rows"]=len(rows)
    return rows,counts


def bind_quotes(f):
    """Materialize for the whole schema, independent of the question or quote."""
    import duckdb

    db=f.db
    identities=db.execute("SELECT Id, Name FROM nx_Product2 LIMIT 4097").fetchall()
    try:
        index=Catalogue(identities)
    except ValueError:
        return

    def clauses(text):
        if text is None or len(text)>100000:
            return []
        rules,_=index.parse(text)
        return [dict(line_no=k.line,product_id=k.subject,required_id=need)
                for k in rules for need in k.requires]

    fields={"line_no":"INTEGER","product_id":"VARCHAR","required_id":"VARCHAR"}
    db.create_function("nx_required_components",clauses,["VARCHAR"],
                       duckdb.list_type(duckdb.struct_type(fields)),null_handling="special")
    f.add("required_components",["nx_Knowledge__kav","nx_Product2"],
          "Explicit conjunctive bundle clauses with source line and catalogue IDs. No assumptions for "
          "optional, conditional or unknown names. No row does not prove compliance.",
          """WITH items AS (SELECT Id AS article_id,unnest(nx_required_components(FAQ_Answer__c)) AS clause_item
                            FROM nx_Knowledge__kav)
             SELECT article_id,clause_item.line_no,clause_item.product_id,clause_item.required_id FROM items""",materialize=True)
    f.add("quote_component_checks",["required_components","crm_quote_item_fact","nx_Product2"],
          "Mandatory bundle or setup checks for every quote. A missing required item in that same quote "
          "violates a documented bundle rule. Compare these alongside numeric limits for quote compliance. "
          "Use article_id of the applicable policy. NULL is unresolved; not evidence for a support case.",
          """WITH positive AS (
               SELECT DISTINCT quote_id,product_id FROM crm_quote_item_fact
               WHERE quantity>0 AND quote_id IS NOT NULL),
             unresolved AS (
               SELECT DISTINCT a.quote_id FROM crm_quote_item_fact a LEFT JOIN nx_Product2 p ON a.product_id=p.Id
               WHERE a.quantity IS NULL OR a.quantity<0 OR p.Id IS NULL)
             SELECT a.quote_id,b.article_id,b.line_no,b.product_id,b.required_id,
                    CASE WHEN u.quote_id IS NULL THEN r.product_id IS NULL END AS is_violation
             FROM positive a JOIN required_components b USING(product_id)
             LEFT JOIN positive r ON a.quote_id=r.quote_id AND b.required_id=r.product_id
             LEFT JOIN unresolved u ON u.quote_id=a.quote_id""",materialize=True)
