"""Prove the grain of a single total and test nested counts without changing join permissions."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import re

from sqlglot import exp, parse_one

from ..algorithms.sql_checks import quote,require
from ..store import digest


MEMBERSHIPS = "nx_membership_counts"


def global_id(label):
    return bool(not re.search("非|不|仅|局部|可能|未确认|待核|临时",label) and re.fullmatch(
        r"(?:[\u3400-\u9fff]{1,16})?全局(?:唯一)?(?:编号|标识|编码|ID)"
        r"|global [a-z ]{1,32}(?:id|identifier|code)",label,re.I))


def prepare_memberships(db,workspace,tables,request):
    """A measured incidence relation. Only a catalogue-declared global identifier can bridge locations.

    No location, subject identifier or source row is projected. Every number
    in the new view is replicated independently from the original snapshot.
    The user/analyst still determines the population threshold and the metrics.
    """
    if len(tables)!=1 or not single_total(request) or re.search(
            r"(?:仅限|排除|状态|截至|发生在|最近|当地|局部|本地|不同系统|日期|月份|\d+年|"
            r"[上下本今明去昨当近前后](?:周|年|月|天|季度|星期)|\d{4}[-/]\d|\d+\s*(?:周|月|日|天|小时|季度)|"
            r"\b(?:today|yesterday|last|week|months?|year|quarter|filtered|after|before|during)\b|"
            r"分别按|不跨|不去重|不合并|不含|忽略|只看|仅看|[=<>]|"
            r"\b(?:exclude|within|status|since|between|only for)\b)",request,re.I):
        return
    source,=tables
    data=tables[source]
    cfg=workspace.sources[source]
    labels=getattr(cfg,"labels",{})
    if len(cfg.primary)!=1 or not re.search(r"去重|非重复|\b(?:unique|distinct|deduplication)\b",request,re.I):
        return
    members=[]
    axes=[]
    for key,description in labels.items():
        field=data.fields[key]
        if not field.namespace or field.type not in ("text","integer"):
            continue
        if global_id(description):
            members.append(key)
        stem=re.sub(r"(?:编号|代码|编码|标识|号码| (?:number|code|id))$","",description,flags=re.I)
        if len(stem)>=2 and re.search(r"(?:跨|\bacross (?:different )?)"+re.escape(stem),request,re.I):
            axes.append(key)
    if len(members)!=1 or len(axes)!=1 or members==axes:
        return
    member,axis=members[0],axes[0]
    if data.fields[member].namespace==data.fields[axis].namespace:
        return
    groups=defaultdict(set)
    for rec in data.records:
        a,b=rec["data"][member],rec["data"][axis]
        if any(v is None or not str(v).strip() or str(v)!=str(v).strip() for v in (a,b)):
            return
        groups[a].add(b)
    if not groups:
        return
    sql=(f"SELECT COUNT(DISTINCT {quote(axis)}) AS dimension_count "
         f"FROM {quote(source)} GROUP BY {quote(member)}")
    db.execute(f"CREATE TEMP VIEW {quote(MEMBERSHIPS)} AS {sql}")
    observed=Counter(r[0] for r in db.execute(f"SELECT dimension_count FROM {quote(MEMBERSHIPS)}").fetchall())
    require(observed==Counter(map(len,groups.values())),"membership_projection_conflict")
    return dict(table=source,group_by=member,distinct=axis,operation="count_distinct",
                statement_sha256=digest(sql),verified="independent_sets")


def membership_read(sql, refs):
    if MEMBERSHIPS not in {s.casefold() for s in refs}:
        return False
    tree=parse_one(sql,read="duckdb")
    # Do not allow joins, a shadowing CTE, or a lookup by an unprojected identifier.
    require(len(refs)==1 and isinstance(tree,exp.Select)
            and not tree.find(exp.Join,exp.With,exp.Subquery)
            and len(list(tree.find_all(exp.Table)))==1 and reducing_total(sql),
            "identity_scope")
    return True

def single_total(request):
    """Only an explicit grand total. One row per group still needs its real key."""
    if re.search(r"每[^，。；]{0,32}一行|各[^，。；]{0,14}一行|按.{0,20}分组|一行(?:代表|对应)|不要.{0,8}一行|"
                 r"\b(?:per|each|top|group by|without|not)\b",request,re.I):
        return False
    return bool(re.search(r"(?:只|仅)(?:需|要)?(?:返回|输出|给出|显示)(?:一|1)行|(?:汇总|合计|总计)(?:为|成)?(?:一|1)行"
                          r"|\b(?:exactly|only|in|return|output) (?:one|a single|1) (?:summary )?row\b",request,re.I)
                and re.search(r"统计|合计|次数|数量|汇总|总数|人数|总计|总额|笔数|\b(?:sum|totals?|counts?)\b",request,re.I))


def reducing_total(sql):
    """A row limit, singleton dimension or constant is not a proven total."""
    root=parse_one(sql,read="duckdb")
    if (not isinstance(root,exp.Select) or root.args.get("group") or root.args.get("qualify")
            or root.find(exp.Limit,exp.Offset)):
        return False
    for item in root.selects:
        if item.find(exp.Subquery,exp.Window) or not any(
            isinstance(a,(exp.Count,exp.Sum,exp.Avg)) and a.find_ancestor(exp.Query) is root
            for a in item.find_all(exp.AggFunc)
        ):
            return False
    return bool(root.selects)


def group_evidence(tables,aliases,request):
    """Return only structural counterexamples, no member values or population totals."""
    if not re.search(r"至少|或更多|整[次个段]|全程|多于|不同.{0,8}去重|\b(?:at least|entire|more than)\b",request,re.I):
        return []
    result=[]
    for name,data in tables.items():
        ids=[k for k,f in data.fields.items() if f.namespace]
        if not 2<=len(ids)<=8 or len({data.fields[k].namespace for k in ids})!=len(ids):
            continue
        for key in ids:
            groups=defaultdict(list)
            for row in data.records:
                groups[row["data"][key]].append(row["data"])
            if None in groups or "" in groups or len(groups) == len(data.records):
                continue
            spans=[]
            for attr in ids:
                if attr != key and any(len({r[attr] for r in members})>1 for members in groups.values()):
                    spans.append(attr)
            if spans:
                result.append({"source":aliases[name],"repeated":key,"varies_within_group":spans})
    return result[:12]


GUIDE = (
    "Some authorized identifiers span several rows. These are observed variations, not business definitions. "
    "For group eligibility use one path through the base rows. For counts at multiple levels, first group "
    "by the full inner identity, carry counts and the necessary dimensions, apply HAVING there, then "
    "aggregate those eligible groups once in an outer SELECT. To retain each original row use a window "
    "in a CTE and filter it in the next SELECT. Do not join a partial list of keys back to the source, "
    "or mix scalar subqueries. Keep declared scopes together. A count of groups differs from the sum "
    "of their sizes. Do not lose zero-event records."
)

ABSENCE = (
    "No events anywhere in a group is stronger than finding one member with no events. "
    "First keep every eligible member, LEFT JOIN the event summary on all approved key parts, "
    "and reject a group with ANY positive events using HAVING on the complete group. "
    "Do not filter out matched members before the group test. Then roll up the eligible groups."
)


def whole_absence(workspace, tables, request):
    """Independent anti-existence probe, only for a clear, unfiltered, named hierarchy."""
    if len(tables)!=2 or not single_total(request):
        return None
    negative=re.search(r"(?:都|均|全部)(?:没有|无|未出现)(?:任何|一条)?([\u3400-\u9fff]{2,14})",request)
    if not negative or re.search(r"仅限|(?:最近|过去)\d|(?:日期|时期|期间为|地区为|在.+?之间)|\d+年|[=<>]",request):
        return None
    counted=[k for k in tables if getattr(workspace.sources[k],"event_count",None)]
    if len(counted)!=1:
        return None
    detail=counted[0]
    parent=next(k for k in tables if k!=detail)
    events,master=workspace.sources[detail],workspace.sources[parent]
    if len(master.primary)!=1 or len(events.primary)!=1:
        return None
    rid,eid=master.primary[0],events.primary[0]
    ns=tables[parent].fields[rid].namespace
    if not ns or ns!=tables[detail].fields[eid].namespace:
        return None
    title=events.labels.get(events.event_count.output,"")
    event_term=negative[1].split("的",1)[0]
    if len(event_term)<2 or event_term not in title:
        return None
    terms={c:re.sub(r"(?:编号|序号|标识|号码|代码|ID)$","",label,flags=re.I)
           for c,label in master.labels.items() if tables[parent].fields[c].namespace}
    if not terms.get(rid) or not re.search(r"所有"+re.escape(terms[rid]),request):
        return None
    parents=[k for k,v in terms.items() if k!=rid and v and re.search("整(?:个|次|段)"+re.escape(v),request)]
    if len(parents)!=1:
        return None
    group,=parents
    columns={}
    for key in (group,rid):
        names=re.findall(re.escape(terms[key])+r"(?:次数|数量|笔数|总数|数)\s*([A-Za-z]\w*)",request,flags=re.ASCII)
        if len(set(names))!=1:
            return None
        columns[key]=names[0]
    if len(set(columns.values()))!=2:
        return None
    with_event={r["data"][eid] for r in tables[detail].records}
    flags=defaultdict(list)
    for item in tables[parent].records:
        row=item["data"]
        if row[group] in (None,""):
            raise ValueError("group_identity_missing")
        flags[row[group]].append(row[rid] in with_event)
    negative_groups=[len(g) for g in flags.values() if not any(g)]
    return {"expected":{columns[group]:len(negative_groups), columns[rid]:sum(negative_groups)},
            "mixed":any(any(g) and not all(g) for g in flags.values())}


def absence_matches(probe, heading, rows):
    if len(rows)!=1 or len(rows[0])!=len(heading):
        return False
    row=dict(zip(heading,rows[0],strict=True))
    try:
        return all(k in row and Decimal(str(row[k]))==v for k,v in probe["expected"].items())
    except (InvalidOperation,ValueError):
        return False
