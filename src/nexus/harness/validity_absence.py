"""Independent range-union count for a declared single-population coverage gap.

Only a validated explicit calendar and a registered identity can enter here.
This can veto the query; it never supplies the model with the expected count.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re

from .validity_window import _day


ADVICE = ("The scalar disagrees with a separate interval-coverage check. Start from the "
          "filtered events on the left. LEFT JOIN the schedule on every shared identity part "
          "and both validity comparisons. Keep only rows where a right identity IS NULL. "
          "Use COUNT(*) on those events, not COUNT(the null field), and no INNER JOIN.")

_ABSENT = re.compile(
    r"(?:找不到|没有|未找到|没找到|未匹配|不具备|缺少).{0,20}(?:有效|适用|生效|匹配|覆盖)"
    r"|(?:有效|适用).{0,16}(?:缺失|未覆盖|不存在)"
    r"|\b(?:no|without|missing)\s+(?:a\s+)?(?:matching|applicable|valid)\b", re.I)
_NUMBER = re.compile(r"多少(?:笔|条|次|张|件|份|单)|笔数|总数|条数|几笔|how many|count of",re.I)
_EXCLUDE = re.compile(
    r"分组|明细|分别|每个|逐个|不同|去重|唯一|占比|比例|总额|均值|平均|合计|排名|或|"
    r"跳过|大于|小于|至少|超过|不足|剔除|忽略|排除掉|之外|以外|(?:上|本|近|下)(?:个)?(?:周|月|年|季度)|"
    r"\d|[=+%]|(?:\bby\b|\bper\b|distinct|exclude rows|except|greater than)",re.I)


@dataclass(frozen=True)
class Absence:
    expected: int
    identity_parts: int

    def matches(self, rows):
        if len(rows) != 1 or len(rows[0]) != 1:
            return False
        n = rows[0][0]
        return type(n) in (int,Decimal) and n == self.expected

    def proof(self):
        return dict(method="interval_union", identity_parts=self.identity_parts, verified=True)


def _uncovered(ranges, events, lower, upper):
    """A prefix maximum handles nested, touching and overlapping intervals."""
    grouped = defaultdict(list)
    for key, start, end in ranges:
        grouped[key].append((start,end))
    lookup = {}
    for key, periods in grouped.items():
        starts, furthest = [], []
        for begin, finish in sorted(periods):
            starts.append(begin)
            furthest.append(max(finish,furthest[-1]) if furthest else finish)
        lookup[key] = (starts,furthest)
    position = bisect_right if lower == ">=" else bisect_left
    for key, when in events:
        starts, ends = lookup.get(key, ((),()))
        ix = position(starts,when)-1
        yield ix < 0 or (when >= ends[ix] if upper == "<" else when > ends[ix])


def count_missing(ranges, events, lower, upper):
    return sum(_uncovered(ranges,events,lower,upper))

@dataclass(frozen=True)
class Reconciled:
    roles: dict
    results: dict

    def matches(self,rows):
        if len(rows)!=len(self.results):
            return False
        seen=set()
        for row in rows:
            name=None
            if self.roles.get("group"):
                if len(row)<2 or type(row[0]) is not str:
                    return False
                name,row=row[0],row[1:]
            if (name in seen or any(type(n) not in (int,Decimal) for n in row)
                    or self.results.get(name)!=tuple(row)):
                return False
            seen.add(name)
        return True

    def proof(self):
        return dict(method="measured_event_membership",roles=self.roles,verified=True)

    def guidance(self):
        base=("This is an interval membership question. A document may overlap several schedules. "
              "Filter the source events first, then use both endpoints in that JOIN ON. ")
        if self.roles["population"]=="uncovered":
            base+=("Make a first CTE selecting event fields FROM eligible events LEFT JOIN schedules "
                   "and WHERE the schedule scope key IS NULL. Do not first build a list of covered keys. ")
        else:
            base+=("Make a CTE with SELECT DISTINCT on all event identity columns and fields needed "
                   "from the events after an INNER JOIN on scope and both bounds. ")
        return (base+"Aggregate only in an OUTER SELECT from this CTE. Never SUM(DISTINCT the measure). "
                "Join group labels after establishing membership. Use this order of output columns. ")


def _coverage_targets(text,event,src,ref,rule,workspace,tables,aliases,qualifiers):
    """Recognize only explicit totals over a single eligibility condition."""
    from .output_grain import _requested
    if (not rule.get("scope_keys") or len(tables) not in (2,3) or
            re.search(r"排名|按年|按月|明细|除外|不包括|不含|平均|比例|占比|除了|重复计算|分别比较|或|[0-9]|只使用|不算|无需|对比",text)):
        return
    # Interpret a coverage noun only when the schedule itself is labeled
    # accordingly. Ignore a setup question about whether a contract applies.
    owner=(getattr(workspace.sources[ref],"label",None) or "")
    noun="保障" if "保障" in owner and "保障" in text and "覆盖" not in text else "覆盖"
    clauses=re.split(r"[。；，,]",text)
    terms=[s for s in clauses if noun in s and "是否" not in s]
    if len(terms)!=1:
        return
    test,=terms
    negative=bool(re.search(r"(?:没有|未被|未获|未能|不被|无|缺少).{0,10}"+noun,test))
    positive=bool(re.search(r"(?<!没)有.{0,10}"+noun+r"|被.{1,10}"+noun+r"的",test)) and not negative
    if not negative and not positive:
        return
    fields=workspace.sources[src].labels
    values=[c for c,s in fields.items() if s and len(s)>=2 and c in tables[src].fields
            and not tables[src].fields[c].namespace and c not in workspace.sources[src].primary
            and c not in (qualifiers[0]["field"],rule["event"][1])
            and re.search(rf"(?:总|合计|汇总){re.escape(s)}|{re.escape(s)}(?:的)?(?:合计|总额|总和)",text)]
    counts=bool(re.search(r"总数|(?:几|多少)(?:笔|次|条|件|张|份|单|班|场|个记录)|次数|笔数|单数|条数|记录数",text))
    if len(values)>1 or not (values or counts):
        return
    measure=values[0] if values else None
    if measure and counts and text.find(fields[measure])<text.find(noun):
        return
    roles=dict(population="uncovered" if negative else "covered",source=event,identities=list(workspace.sources[src].primary),
               scope=list(rule["scope_keys"]),schedule=aliases[ref],metrics=["count"] if counts else [])
    if measure:
        roles["metrics"].append("sum")
        roles["measure"]=measure
    group={}
    others=set(tables)-{src,ref}
    if others:
        table,=others
        cfg=workspace.sources[table]
        key=cfg.primary
        selected=[c for c,label in cfg.labels.items() if c in tables[table].fields and
                  not tables[table].fields[c].namespace and _requested(label,text)]
        if len(key)!=1 or len(selected)!=1:
            return
        ns=tables[table].fields[key[0]].namespace
        match=[c for c,f in tables[src].fields.items() if ns and f.namespace==ns]
        if len(match)!=1 or not any(tables[ref].fields[c].namespace==ns for c in rule["scope_keys"]):
            return
        roles["group"]=[aliases[table],selected[0]]
        roles["group_key"]=match[0]
        for rec in tables[table].records:
            k=rec["data"][key[0]]
            label=rec["data"][selected[0]]
            if k is None or k in group or not isinstance(label,str) or not label.strip():
                return
            group[k]=label
    elif re.search("统计各|分组|按.{1,9}统计",text):
        return
    return roles,group


def _targets_for_rows(mode,matched,rows):
    roles,group=mode
    totals=defaultdict(lambda:[0,0])
    for miss,record in zip(matched,rows,strict=True):
        if miss!=(roles["population"]=="uncovered"):
            continue
        label=None
        if "group" in roles:
            label=group.get(record[roles["group_key"]])
            if label is None:
                return
        totals[label][0]+=1
        if "measure" in roles:
            x=record[roles["measure"]]
            if type(x) not in (int,str) or not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,16})",str(x)):
                return
            totals[label][1]+=int(x)
    if not totals or (group and set(group.values())!=set(totals)):
        return
    return Reconciled(roles,{k:tuple(vals[int(metric=="sum")] for metric in roles["metrics"])
                             for k,vals in totals.items()})




def prepare(request, rule, qualifiers, workspace, tables, aliases):
    if (not rule or not workspace.allow_row_tables or len(qualifiers)!=1
            or rule["lower"] not in (">",">=") or rule["upper"] not in ("<","<=")):
        return
    names={v:k for k,v in aliases.items()}
    event, day=rule["event"]
    ref, start=rule["start"]
    other, end=rule["end"]
    q=qualifiers[0]
    if (q["source"]!=event or ref!=other or event==ref or not {ref,event}<=set(names)
            or q["value"] not in request):
        return
    left,right=names[event],names[ref]
    mode=_coverage_targets(request,event,left,right,rule,workspace,tables,aliases,qualifiers)
    if not mode and (len(tables)!=2 or not _NUMBER.search(request) or
                     not _ABSENT.search(request) or _EXCLUDE.search(request)):
        return
    facts,periods=tables[left],tables[right]
    cfg=workspace.sources[left]
    if not cfg.primary or q["field"] not in facts.fields:
        return
    if not cfg.labels.get(q["field"],"").endswith(("状态","status")):
        return
    if not mode and any(s and len(s)>=2 and s in request for c,s in cfg.labels.items()
           if c not in (q["field"],day) and c not in cfg.primary and not facts.fields[c].namespace):
        return
    keys=rule.get('scope_keys') or [c for c in workspace.sources[right].primary if c!=start]
    roles=[periods.fields[c].namespace for c in keys]
    if not keys or not all(roles) or len(set(roles))!=len(roles):
        return
    event_key=[]
    for role in roles:
        parts=[col for col,f in facts.fields.items() if f.namespace==role]
        if len(parts)!=1:
            return
        event_key.append(parts[0])
    def identifier(data,cols):
        return tuple(data[k] for k in cols)
    # Only directly comparable identifiers are in scope. No inferred trimming,
    # formatting or numeric coercion of codes, including their leading zeroes.
    ranges=[]
    kinds=None
    for row in periods.records:
        data=row["data"]
        key=identifier(data,keys)
        types=tuple(map(type,key))
        if (not all(t in (str,int) for t in types) or (kinds is not None and types!=kinds)
                or not _day(data[start]) or not _day(data[end]) or data[start]>data[end]):
            return
        kinds=types
        ranges.append((key,data[start],data[end]))
    selected=[]
    selected_rows=[]
    unique=set()
    for row in facts.records:
        data=row["data"]
        if data[q["field"]]!=q["value"]:
            continue
        row_id=identifier(data,cfg.primary)
        key=identifier(data,event_key)
        if (None in row_id or row_id in unique or tuple(map(type,key))!=kinds or not _day(data[day])):
            return
        unique.add(row_id)
        selected.append((key,data[day]))
        if mode:
            selected_rows.append(data)
    if selected and ranges:
        if mode:
            flags=_uncovered(ranges,selected,rule["lower"],rule["upper"])
            return _targets_for_rows(mode,flags,selected_rows)
        return Absence(count_missing(ranges,selected,rule["lower"],rule["upper"]),len(keys))
