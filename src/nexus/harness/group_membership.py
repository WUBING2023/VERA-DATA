"""Cross-check a grouped count of documents versus distinct printed numbers.

Use only explicit, approved roles, a requested literal and a measured
many-to-one path. Decline ambiguous scopes; never emit the measured counts
to the planner, create permissions, or supply a query result.
"""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re

from .output_grain import _requested


ADVICE = ("Recompute distinct membership at the final requested group. Join each matching event "
          "to its grouping attribute by the registered scope, preserving local key parts in all "
          "joins. Deduplicate across the full group before counting. Do not sum distinct counts "
          "previously computed in smaller groups or deduplicate amounts.")

_TYPED = re.compile(r"([\u3400-\u9fff]{1,8})内([\u3400-\u9fff]{2,12}?)(?:编码|代码|编号|号码|序号|号)")
_EXCLUDED = re.compile(r"大于|不含|排除|未出现|不曾|以外|少于|不同时间|没有|从未|汇总金额|排名|前几|"
                       r"按月|各月|某日|不合并|每月|某个|分别比较|按天|每年|无需关联|仅用|或者|之一|以及|"
                       r"两次|三次|至少两|[0-9]|且|仅限|截至|最近|总额|平均")


@dataclass(frozen=True)
class Membership:
    roles: dict
    totals: dict
    verified_lookup: str | None = None

    def matches(self, rows):
        if len(rows)!=len(self.totals):
            return False
        seen=set()
        for row in rows:
            if len(row)!=2 or type(row[1]) not in (int,Decimal):
                return False
            key=str(row[0])
            if key in seen or self.totals.get(key)!=row[1]:
                return False
            seen.add(key)
        return True


def _number_mode(q,scope,noun,label):
    area=re.escape(scope)
    if (label in q and re.search(r"多少种|几种|不同的?|种数|去重",q)
            and (re.search(rf"(?:忽略|不分|不区分|不考虑)(?:每个)?{area}",q)
                 or re.search(rf"(?:同一|相同).{{0,9}}不同{area}.{{0,7}}(?:只|算作)",q))):
        return "distinct_number"
    event=re.escape(noun)
    if (re.search(rf"(?:多少|几)(?:笔|张|次|份|件){event}|{event}(?:笔数|数量|张数|件数)",q)
            and re.search(r"至少有?一次|有过|至少有?一条|任意一次|任一条",q)
            and re.search(r"只(?:能)?(?:算|计|统计)一次|只计一笔|去重",q)
            and not re.search(r"忽略|不分|不区分|不考虑|按号码|按编号",q)):
        return "distinct_scoped_document"


def _stated(request, name, table, cfg):
    for col,label in cfg.labels.items():
        if col not in table.fields or col in cfg.primary or table.fields[col].namespace:
            continue
        match=re.search(re.escape(label.strip())+r"(?:是|为|等于)",request)
        if not match or not label.strip() or table.fields[col].type!="text":
            continue
        if re.search(r"非|不是|不为|不等于|不包括|不算",request[max(0,match.start()-3):match.start()]):
            continue
        after=request[match.end():]
        observed={rec["data"][col] for rec in table.records}
        if len(observed)>64 or len(observed)<2:
            continue
        words=[w for w in observed if isinstance(w,str) and 1<len(w)<=16
               and after.startswith(w) and re.match(r"(?:的|[，。；？,;?]|$)",after[len(w):])]
        if len(words)==1:
            yield name,col,words[0]


def verify(request, workspace, tables, aliases):
    if (not workspace.allow_row_tables or not 2<=len(tables)<=3
            or sum(len(t.records) for t in tables.values())>100000 or _EXCLUDED.search(request)
            or not re.search(r"种数|多少种|笔数|张数|多少笔|多少张|多少件|几种",request)
            or not re.search(r"(?:只|仅)(?:列|返回|给|输出|显示)",request)):
        return
    terms=[item for t,data in tables.items() for item in _stated(request,t,data,workspace.sources[t])]
    groups=[(t,c) for t,data in tables.items() for c,label in workspace.sources[t].labels.items()
            if c in data.fields and not data.fields[c].namespace and _requested(label,request)]
    if len(terms)!=1 or len(groups)!=1:
        return
    events,predicate,value=terms[0]
    lookup,dimension=groups[0]
    if lookup==events or len(workspace.sources[lookup].primary)!=1:
        return
    master=workspace.sources[lookup].primary[0]
    scope_id=tables[lookup].fields[master].namespace
    if not scope_id:
        return
    scope=[c for c,f in tables[events].fields.items() if f.namespace==scope_id]
    if len(scope)!=1:
        return
    serials=[]
    for col,label in workspace.sources[events].labels.items():
        match=_TYPED.fullmatch(label.strip())
        if not match or col not in tables[events].fields or not tables[events].fields[col].namespace:
            continue
        prefix,event=match.groups()
        if not all(prefix in workspace.sources[t].labels.get(c,"") for t,c in ((events,scope[0]),(lookup,master))):
            continue
        mode=_number_mode(request,prefix,event,label)
        if mode:
            serials.append((col,mode))
    if len(serials)!=1:
        return
    serial,mode=serials[0]
    number_id=tables[events].fields[serial].namespace
    if number_id==scope_id:
        return
    # If a separate registry is selected, require the complete event key
    # to reference exactly one of its authorized document rows.
    registry=None
    optional=None
    for name in set(tables)-{lookup,events}:
        cfg=workspace.sources[name]
        keys={tables[name].fields[c].namespace:c for c in cfg.primary}
        if len(cfg.primary)!=2 or set(keys)!={scope_id,number_id}:
            return
        registry={(r["data"][keys[scope_id]],r["data"][keys[number_id]]) for r in tables[name].records}
        if len(registry)!=len(tables[name].records) or any(None in k for k in registry):
            return
        # The requested number exists on the event itself. A matching
        # registry row provides corroboration only, unless a join, its name,
        # any additional attribute, or a different population was requested.
        mentioned=[name,getattr(cfg,"label",None),*(label for c,label in cfg.labels.items() if c not in cfg.primary)]
        if (mode=="distinct_number" and not any(s and s.casefold() in request.casefold() for s in mentioned)
                and not re.search(r"联[接查结]|关联|跨[表库源]|多[表库源]|三张|同时使用|匹配|核对|来自|全表|join|combine",request,re.I)):
            optional=name
    by_scope={}
    for rec in tables[lookup].records:
        row=rec["data"]
        if (row[master] is None or row[master] in by_scope
                or not isinstance(row[dimension],str) or not row[dimension].strip()):
            return
        by_scope[row[master]]=row[dimension]
    targets=defaultdict(set)
    for rec in tables[events].records:
        row=rec["data"]
        if row[predicate]!=value:
            continue
        key=row[scope[0]],row[serial]
        if (None in key or key[0] not in by_scope or (registry is not None and key not in registry)):
            return
        targets[by_scope[key[0]]].add(key[1] if mode=="distinct_number" else key)
    if not targets or set(targets)!=set(by_scope.values()):
        return
    roles=dict(dimension=[aliases[lookup],dimension],events=aliases[events],
               qualifier=[predicate,value],identity=[scope[0],serial],measure=mode)
    return Membership(roles,{k:len(s) for k,s in targets.items()},optional)
