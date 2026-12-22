"""Independent check for counts of parent identities under two event conditions.

Only bind a closed interval on a registered relative-time field plus a literal
category already used by the caller. The model sees a schema binding, never the
locally computed sets or a count. Missing a matching event is an anti-join, not
the existence of an event with a different state.
"""
from collections import Counter
from dataclasses import dataclass
import re


ADVICE = ("Use both exact category equalities in the corresponding detail WHERE clauses, "
          "with each requested inclusive offset range. Cast textual offsets to numbers. "
          "Select DISTINCT complete parent keys separately for each detail before joining. "
          "For absent, exclude the set with a matching event using a LEFT JOIN on all key parts "
          "and IS NULL on its key. Keep parents with no such detail. Do not count nonmatching "
          "detail rows, invent synonyms or relax filters. Count each parent at most once per group.")

_RANGE = re.compile(
    r"后(?:的)?(?:第)?([0-9]{1,6})(?:至|到|~|～|－|—|-)([0-9]{1,6})(分钟|小时|日|天|周)"
    r"(?:内)?(从未有过|从未有|从未|没有任何|没有|未曾|至少有一次|有过|有)")
_TIME = re.compile(r"(?:距离|距)(.{1,18}?)(分钟|小时|天|日|周)数")
_STATE = re.compile(r"(状态|结果|阶段|类别|类型)$")


@dataclass(frozen=True)
class Membership:
    binding: dict
    expected: dict
    groups: frozenset

    def matches(self, rows):
        """Allow suppressed zeroes, never arbitrary extra groups or duplicates."""
        for i in (0, 1):
            counts = {}
            for row in rows:
                if len(row) != 2 or row[i] not in self.groups or row[i] in counts:
                    break
                n = row[1-i]
                if type(n) is not int or n < 0:
                    break
                counts[row[i]] = n
            else:
                if {k:v for k,v in counts.items() if v} == self.expected:
                    return True
        return False

    def proof(self):
        return dict(method="independent_parent_sets", operation=self.binding["events"][1]["role"],
                    compared="all_group_counts", complete_key_parts=len(self.binding["primary"]),
                    verified=True)


def _keys(src, namespace, visible):
    fields = []
    for role in namespace:
        cols = [c for c,f in src.fields.items() if f.namespace == role and c in visible]
        if len(cols) != 1:
            return
        fields.append(cols[0])
    return fields


def _quoted_values(src, col, following):
    """A closed domain, and the exact value must start right after the quantifier."""
    seen = set()
    for item in src.records:
        v = item["data"].get(col)
        if v is None or v == "":
            continue
        if not isinstance(v, str) or not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9_]{1,24}", v):
            return []
        seen.add(v)
        if len(seen) > 64:
            return []
    # A prefix of a longer state (e.g. accepted / acceptance failed) is not a
    # binding, even when the longer wording is absent in this snapshot.
    if len(seen) < 2:
        return []
    return [v for v in seen if following.startswith(v) and
            not re.match(r"失败|未|不了|不成|无效|撤销|取消|或|以外|之外",following[len(v):])]


def _offset(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,12}", value):
        return int(value)


def _event(request, span, child, cfg, alias, visible, namespace):
    keys = _keys(child, namespace, visible)
    if not keys:
        return
    low, high = int(span[1]), int(span[2])
    if high < low:
        return
    times, terms = [], []
    for c, label in (getattr(cfg, "labels", None) or {}).items():
        if c not in visible or c not in child.fields or child.fields[c].namespace or c in cfg.primary:
            continue
        clock = _TIME.fullmatch(label.strip())
        if clock and clock[2] == span[3] and request[:span.start()].endswith(clock[1]):
            times.append(c)
        if _STATE.search(label) and child.fields[c].type == "text":
            terms.extend((c, v) for v in _quoted_values(child,c,request[span.end():]))
    if len(times) != 1 or len(terms) != 1:
        return
    field, literal = terms[0]
    return dict(source=alias, keys=keys, offset=times[0], bounds=[low,high],
                field=field, literal=literal,
                role="present" if span[4] in {"有","有过","至少有一次"} else "absent")


def bind(request, workspace, tables, aliases, observed):
    """Do not infer a missing role, clock, business definition, or join key."""
    if len(tables) != 3:
        return
    text = re.sub(r"\s+", "", request)
    grouping = re.findall(r"按([\u3400-\u9fffA-Za-z_]{1,16}?)(?:统计|汇总|计算)", text)
    spans = list(_RANGE.finditer(text))
    if (len(spans) != 2 or len(grouping) != 1 or
            not re.search(r"(?:含(?:首尾|两端|两头)|包含边界|闭区间)", text) or
            not re.search(r"(?:只|仅)(?:算|记|计)(?:作)?一(?:次|笔|张|份|个)|去重计数", text) or
            not re.search(r"(?:且|并|但|同时|以及)",text[spans[0].end():spans[1].start()]) or
            re.search(r"或者|或|任选|任一|不含|不包含|除外|不包括|二选一|不算|仅限|只限|排除|"
                      r"日期|排序|平均|比例|至少两|恰好|不超过|最多|分别统计|[<>%≥≤]|[0-9]", _RANGE.sub("",text))):
        return
    parents = [(t,c) for t in tables
               for c,name in (getattr(workspace.sources[t],"labels",None) or {}).items()
               if name == grouping[0] and c in tables[t].fields and
               c in observed[aliases[t]]["columns"]]
    if len(parents) != 1:
        return
    parent, group = parents[0]
    source = tables[parent]
    primary = list(workspace.sources[parent].primary)
    if (not primary or group in primary or source.fields[group].type != "text" or
            not set(primary) <= source.fields.keys() & set(observed[aliases[parent]]["columns"])):
        return
    namespace = [source.fields[c].namespace for c in primary]
    if not all(namespace) or len(set(namespace)) != len(namespace):
        return
    groups = {}
    for row in source.records:
        data = row["data"]
        key = tuple(data.get(c) for c in primary)
        if (key in groups or any(v is None or v == "" for v in key)
                or not isinstance(data.get(group),str) or not data[group]):
            return
        groups[key] = data[group]
    events, matched, used = [], [], set()
    for span in spans:
        options = []
        for name, child in tables.items():
            if name != parent:
                alias = aliases[name]
                event = _event(text,span,child,workspace.sources[name],alias,
                               observed[alias]["columns"],namespace)
                if event:
                    options.append((name,event))
        if len(options) != 1 or options[0][0] in used:
            return
        name, event = options[0]
        if not events and event["role"] != "present":
            return
        included = set()
        lo, hi = event["bounds"]
        for row in tables[name].records:
            data = row["data"]
            key = tuple(data.get(c) for c in event["keys"])
            if key not in groups:
                return
            if data.get(event["field"]) != event["literal"]:
                continue
            v = data.get(event["offset"])
            if v is None or v == "":
                continue
            offset = _offset(v)
            if offset is None:
                return
            if lo <= offset <= hi:
                included.add(key)
        events.append(event)
        matched.append(included)
        used.add(name)
    ids = (matched[0] & matched[1] if events[1]["role"] == "present" else matched[0] - matched[1])
    return Membership(dict(parent=aliases[parent], primary=primary, group=group, events=events),
                      dict(Counter(groups[k] for k in ids)), frozenset(groups.values()))
