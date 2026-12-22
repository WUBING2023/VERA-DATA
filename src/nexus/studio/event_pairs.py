"""A bounded compiler for local, model-free and MCP users.

The model path may propose any guarded query, subject to the independent
membership test. Here there is no model. Compile only if every part of the
request is covered, including the subject, both sources and all conditions.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from ..algorithms.sql_checks import quote, require
from ..harness import paired_events


def _names(title):
    if not title or not re.fullmatch(r"[\u3400-\u9fffA-Za-z_]{2,24}", title):
        return set()
    stem = re.sub(r"(?:主表|台账|清单|登记|明细|流水|记录|表)$", "", title)
    return {title, stem} if len(stem) >= 2 else {title}


def _choice(words):
    return "(?:"+"|".join(re.escape(x) for x in sorted(words, key=lambda k:(-len(k),k)))+")"


def _covered(text, cfg, bound):
    """Account for all text. A station, period or unbound adjective cannot disappear."""
    text = re.sub(r"\s+", "", text)
    owner = cfg.sources[bound["parent"]]
    group = owner.labels[bound["group"]]
    subjects = _names(owner.label)
    if not subjects:
        return False
    occurrences = set()
    for k in owner.primary:
        key = re.fullmatch(r"(.{1,6}内)?([\u3400-\u9fff]{2,10}?)(?:编号|单号|序号|号|标识)",
                           owner.labels.get(k,""))
        if key and (key[1] or len(owner.primary)==1) and key[2] in text:
            # A key noun can qualify a table's short name. Never infer a
            # count of the scope alone from the second part of a compound key.
            occurrences.add(key[2])
            subjects |= {s+key[2] for s in _names(owner.label)}
    subject = _choice(subjects)
    t = re.match(r"按"+re.escape(group)+r"(?:统计|汇总|计算)",text)
    if not t:
        return False
    text = text[t.end():]
    spans = list(paired_events._RANGE.finditer(text))
    if len(spans) != 2 or "\x01" in text or "\x02" in text:
        return False
    sources = []
    for event, span in zip(bound["events"],spans,strict=True):
        spec = cfg.sources[event["source"]]
        detail = _names(spec.label)
        if not detail or any(words & detail for words in sources):
            return False
        sources.append(detail)
        anchor = paired_events._TIME.fullmatch(spec.labels[event["offset"]].strip())[1]
        clause = re.escape(anchor + span[0] + event["literal"]) + "的?" + _choice(detail)
        text,n = re.subn(clause, chr(len(sources)), text)
        if n != 1:
            return False
    text = re.sub(r"[，。、；：,.;:（）()]", "", text)
    unit = r"(?:总数|次数|数量|单数|笔数|数)"
    count = subject + "的?" + unit
    left = r"(?:符合(?:以下|这)?(?:两个|两项)条件的?)?"
    conjunction = r"(?:且|并且|同时|以及|并|但)"
    pair = "\x01" + conjunction + "\x02"
    main = re.match(r"(?:"+left+r"(?:"+count+pair+"|"+pair+"的?"+count+"))",text)
    if not main:
        return False
    remainder = text[main.end():]
    inclusive = r"(?:两(?:个区间|个时段|个时间段|段))?(?:都|均)?(?:含首尾|含两端|含两头|包含边界|闭区间)"
    once = (r"(?:同一|每|一)(?:个|次|笔|张|份)?(?:"+_choice(subjects | occurrences)+r"|记录|单据|业务)?"
            r"(?:只|仅)(?:计|算|记)(?:作)?一(?:次|个|笔|张|份)")
    if bound["events"][1]["role"]=="absent":
        include = r"没有"+_choice(sources[1])+r"(?:的)?也(?:包括在内|计入|算在内|保留)"
        remainder = re.sub(include,"",remainder,count=1)
    return bool(re.fullmatch("(?:"+inclusive+once+"|"+once+inclusive+")",remainder))


def detect(workspace, tables, text, edges):
    if (len(tables)!=3 or workspace.rulebook or not workspace.allow_row_tables
            or any(x.event_count for x in workspace.sources.values())):
        return
    visible = {t:{"columns":src.fields} for t,src in tables.items()}
    claim = paired_events.bind(text,workspace,tables,{t:t for t in tables},visible)
    if not claim or not _covered(text,workspace,claim.binding):
        return
    b = claim.binding
    for e in b["events"]:
        paths = [link for link in edges if link.parent==b["parent"] and link.child==e["source"]]
        require(len(paths)==1 and paths[0].usable and list(paths[0].left)==e["keys"]
                and list(paths[0].right)==b["primary"],"relationship_incomplete")
    parent = workspace.sources[b["parent"]]
    return BoundEvents(claim,[parent.labels[b["group"]],parent.label+"数"])


def multiple_scopes(text):
    return len(paired_events._RANGE.findall(re.sub(r"\s+", "", text))) >= 2


@dataclass
class BoundEvents:
    claim: paired_events.Membership
    labels: list[str]

    @property
    def sources(self):
        b = self.claim.binding
        return [b["parent"],*[e["source"] for e in b["events"]]]

    def task(self):
        return dict(action="investigate",sources=self.sources)

    def compile(self,observed):
        def table(name):
            key = name if name in observed else "nx_"+name
            require(key in observed,"source_projection_changed")
            return quote(key)
        b = self.claim.binding
        joins = []
        exclude = ""
        for i,e in enumerate(b["events"]):
            key = ", ".join("d."+quote(c) for c in e["keys"])
            state = "d."+quote(e["field"])
            term = e["literal"].replace("'","''")
            offset = "TRY_CAST(d."+quote(e["offset"])+" AS BIGINT)"
            lo,hi = e["bounds"]
            src = (f"SELECT DISTINCT {key} FROM {table(e['source'])} AS d "
                   f"WHERE {state} = '{term}' AND {offset} BETWEEN {lo} AND {hi}")
            how = "INNER"
            if e["role"]=="absent":
                how = "LEFT"
                exclude = " WHERE h"+str(i)+"."+quote(e["keys"][0])+" IS NULL"
            on = " AND ".join(f"p.{quote(a)} = h{i}.{quote(c)}"
                              for a,c in zip(b["primary"],e["keys"],strict=True))
            joins.append(f" {how} JOIN ({src}) AS h{i} ON {on}")
        group = "p."+quote(b["group"])
        return (f"SELECT {group} AS bucket, COUNT(*) AS metric FROM {table(b['parent'])} AS p"
                +"".join(joins)+exclude+f" GROUP BY {group} ORDER BY {group}")

    def verify(self, value):
        proof = self.claim.proof()
        require(value.get("checks",{}).get("paired_events")==proof
                and self.claim.matches(value["rows"]), "independent_check_failed")
        return dict(proof,labels=self.labels,groups=len(value["rows"]))
