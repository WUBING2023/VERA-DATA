"""Small, falsifiable contracts for ordinary analytical requests.

These checks do not supply a join, a conversion, or a correct query. They
challenge a proposal whose arithmetic or aggregation loses an explicit
requirement. Read probes only through the caller's guarded aggregate reader.
"""
from decimal import Decimal,InvalidOperation
import re

from sqlglot import exp,parse_one
from sqlglot.optimizer.scope import traverse_scope

from ..algorithms.relation_proof import _before
from .scoped_groups import _counterexample,_partitions


_DAY_UNIT=re.compile(
    r"(?:人|床|设备|机器|车辆|车|表|站|账号|用户|客户|门店|产品|资产|工位|台)(?:日|天)(?:数|量)"
    r"|(?:间夜|床日|人天|人日)(?=[数量，。；、\s]|$)"
    r"|\b(?:device|patient|machine|person|account|vehicle|member|store|user)[ -]days\b"
    r"|\b(?:room|bed)[ -]nights\b",re.I)
_CALENDAR=re.compile(r"(?:自然|日历)(?:日|日期|天)|不重复的?日期|不同(?:的)?日期|"
                     r"\b(?:calendar days|distinct dates)\b",re.I)
_ONCE_DAILY=re.compile(
    r"(?:每(?:一)?天|每日|同日|同一天|同一自然日|同一日期)[^，。；\n]{0,16}"
    r"(?:(?:只|仅|最多|算作|按|记为)(?:应|能)?(?:算|计|记|算作|算为|计为)?(?:一|1)(?:次|天|日|笔|个)|去重)"
    r"|\bonce (?:each|per|a) (?:calendar )?day\b|\b(?:count|deduplicate)\b.{0,30}\bon the same day\b",re.I)
_PRODUCT=re.compile(
    r"(?:直接|按|用|取|等于|为|就是|=)\s*[\w.]{1,16}\s*(?:乘以?|×|\*)\s*[\w.]{1,16}"
    r"|\b(?:multiply|product of)\s+[\w. ]{1,30}\s+(?:by|and)\s+[\w. ]{1,30}\b",re.I)
_SCALE_ELSEWHERE=re.compile(
    r"换算|折算|转成|转换为|除以|再除|再乘|扣税|折扣|折让|费率调整|百分比|[/%÷]\s*\d|"
    r"\b(?:divide|convert|discount|percentage|tax|multiplier)\b",re.I)


def requested_measures(text):
    claims=[]
    if (_ONCE_DAILY.search(text) and not re.search(
            r"不是每天|不要.{0,5}去重|滚动.{0,4}小时|时区|营业日|(?:跨|夜)班|\b(?:timezone|rolling|business day|shift)\b",
            text,re.I)):
        claims.append("once_daily")
    if _DAY_UNIT.search(text) and not _CALENDAR.search(text):
        claims.append("entity_day")
    if _PRODUCT.search(text) and not _SCALE_ELSEWHERE.search(text):
        claims.append("direct_product")
    return claims


ADVICE={
    "cross_partition_interval":(
        "The request states that identifiers can repeat in different scopes. Some candidate time-window "
        "pairs match across distinct owners. Check whether the two measured scope fields express the "
        "requested business boundary. If so, enforce the full scoped identifier in the interval join, "
        "including for any exclusion. Preserve the requested time endpoints. Otherwise abstain."),
    "once_daily":(
        "The request counts each entity at most once per calendar day. Several time stamps on one date "
        "can belong to the same entity. After eligibility checks reduce the timestamp to the calendar date "
        "for this count. Keep all parts of the entity key and do not collapse different entities."),
    "disconnected_measure":(
        "The proposed inner equality has zero common values even BEFORE filtering. A later union, "
        "outer join or default zero can hide that loss. Recheck the measured two-hop path, including "
        "the intermediary's requested eligibility. Preaggregate details by the full identity before "
        "adding measures. The path describes possible coverage, not permission or meaning. If the "
        "business relationship is not justified, abstain. Do not force a match or weaken criteria."),
    "entity_day":(
        "The unit is one entity on one day. Distinct calendar dates alone can collapse different "
        "entities. After applying the requested eligibility, versions and intervals, count each "
        "complete entity/date identity once, including the local identifier scope."),
    "direct_product":(
        "The user specified the product of two measures as the requested output. Check the exact "
        "output unit. Do not insert an extra power-of-ten conversion into that product unless the "
        "user calls for a further conversion. Keep integer precision."),
}


def _power(value):
    while isinstance(value,(exp.Paren,exp.Cast)):
        value=value.this
    if not isinstance(value,exp.Literal) or value.is_string or len(value.this)>32:
        return False
    try:
        scale=Decimal(value.this)
    except InvalidOperation:
        return False
    return scale in {Decimal(10)**m for m in range(-8,9) if m}


def _scaled_products(tree):
    """Look on the same multiplication path, never at unrelated numeric literals."""
    def walk(node):
        while isinstance(node,(exp.Paren,exp.Cast,exp.Sum,exp.Filter)):
            node=node.this
        if isinstance(node,exp.Column):
            return {node.sql(dialect="duckdb")},False
        if isinstance(node,exp.Mul):
            a,x=walk(node.this)
            b,y=walk(node.expression)
            return a|b,x or y or _power(node.this) or _power(node.expression)
        if isinstance(node,exp.Div):
            a,x=walk(node.this)
            return a,x or _power(node.expression)
        return set(),False

    for term in tree.find_all(exp.Mul,exp.Div):
        columns,factor=walk(term)
        if factor and len(columns)==2:
            return True
    return False


def _calendar_conflict(stmt,read):
    """Measure repeated dates within the actual requested grouping, not across groups."""
    for level in traverse_scope(stmt):
        select=level.expression
        if not isinstance(select,exp.Select) or any(select.args.get(k) for k in (
                "qualify","having","windows","distinct")):
            continue
        for item in select.selects:
            count=item.unalias()
            if not (isinstance(count,exp.Count) and isinstance(count.this,exp.Distinct)
                    and len(count.this.expressions)==1):
                continue
            day,=count.this.expressions
            if not isinstance(day,exp.Column) or not re.search(
                    r"(?:^|_)(?:day|date|dt|night)$|日期$|时间$",day.name,re.I):
                continue
            keys=next((cols for op,cols in _partitions(select) if op=="group"),[])
            if not all(isinstance(k,exp.Column) for k in keys):
                continue
            probe=select.copy()
            for k in ("order","limit","offset"):
                probe.set(k,None)
            probe.set("with_",_before(select))
            probe.set("expressions",[exp.Literal.number(1).as_("one")])
            probe.set("group",exp.Group(expressions=[k.copy() for k in keys]+[day.copy()]))
            probe.set("having",exp.Having(this=exp.GT(
                this=exp.Count(this=day.copy()),expression=exp.Literal.number(1))))
            query=exp.select("COUNT(*) AS repeats").from_(probe.subquery(alias="by_date"))
            collisions=read(query.sql(dialect="duckdb",comments=False))
            if collisions:
                return collisions
    return 0


def _instant_overlap(tree,read):
    """Look for real repeated instants within one entity and calendar date.

    Work on the already-filtered relation. Plain date values and normalized
    dates are never challenged. Limit this proof to timezone-free ISO stamps.
    """
    probes=0
    for scope in traverse_scope(tree):
        node=scope.expression
        if not isinstance(node,exp.Select) or any(node.args.get(k) for k in ("having","qualify","windows")):
            continue
        for operation,keys in _partitions(node):
            if operation!="count_distinct" or not keys or not isinstance(keys[-1],exp.Tuple):
                continue
            parts=keys[-1].expressions
            if not 2<=len(parts)<=5 or not all(isinstance(v,exp.Column) for v in keys[:-1]+parts):
                continue
            for i,field in enumerate(parts):
                probes+=1
                if probes>8:return 0
                day=exp.TryCast(this=field.copy(),to=exp.DataType.build("DATE"))
                text=exp.Cast(this=field.copy(),to=exp.DataType.build("VARCHAR"))
                actual=exp.Anonymous(this="regexp_matches",expressions=[text,exp.Literal.string(
                    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?$")])
                condition=exp.and_(actual,exp.Not(this=exp.Is(this=day.copy(),expression=exp.Null())))
                stamp=exp.Case(ifs=[exp.If(this=condition,true=field.copy())])
                group=keys[:-1]+parts[:i]+parts[i+1:]+[day]
                repeated=read(_counterexample(node,group,stamp))
                if repeated:return repeated
    return 0


def contradicts(claims,stmt,read):
    if not claims:
        return
    tree=parse_one(stmt,read="duckdb")
    if "direct_product" in claims and _scaled_products(tree):
        return dict(check="direct_product",extra_factor_detected=True)
    if "once_daily" in claims:
        conflicts=_instant_overlap(tree,read)
        if conflicts:
            return dict(check="once_daily",multiple_instant_groups=conflicts)
    if "entity_day" in claims:
        repeated=_calendar_conflict(tree,read)
        if repeated:
            return dict(check="entity_day",repeated_date_groups=repeated)


def _descriptive_pair(workspace,tables,name,request,named,applied):
    """Only a sole fully covered descriptive dimension on a scoped identifier.

    A planner shortlist is not a user directive to use an unrelated
    attribute. Do not remove any SQL, change grants or substitute field
    meanings. Keep a source mandatory if an explicit role could need it.
    """
    from .path_evidence import _contained
    src=workspace.sources[name]
    table=tables[name]
    protected=re.compile(r"access|secur|permission|entitlement|consent|auth|eligib|allow|den(y|ied)|"
                         r"准入|授权|权限|资格|许可|白名单|黑名单|可见|收费|费率|条款|审核|涉及隐私|"
                         r"(?:^|_)(?:acl|polic(?:y|ie)|role|grant|rule|rate|tariff|price|scope|mask|valid)s?(?:$|_)",re.I)
    if (applied or len(src.primary)!=2 or len(table.fields)!=3
            or sum(len(t.records)*len(t.fields) for t in tables.values())>300000
            or any(named(s) or protected.search(s) for s in
                   [name,src.label or "",*table.fields,*src.labels.values()])
            or any(f.namespace or f.type!="text" for f in table.fields.values())
            or not re.search(r"只输出|只返回|仅输出|仅返回|\breturn only\b",request,re.I)):
        return
    options=[]
    output=re.split(r"只输出|只返回|仅输出|仅返回|\breturn only\b",request,flags=re.I)[-1]
    def identity(s):
        return re.sub(r"_(?:id|no|code|key)$","",s,flags=re.I).casefold()
    for owner,other in tables.items():
        pk=workspace.sources[owner].primary
        if (name==owner or len(pk)!=2 or len(other.records)<=len(table.records)
                or len(other.fields)<4):
            continue
        probe=_contained(other,table,src.primary)
        if not probe or probe["covered_keys"]!=probe["reference_keys"]:
            continue
        # Require the owner scope AND a corroborated identifier column.
        attrs=[(c,k) for c,k in probe["fields"] if c not in pk]
        if len(attrs)!=1 or identity(attrs[0][0])!=identity(attrs[0][1]):
            continue
        shared=next(c for c,k in probe["fields"] if c in pk)
        if not re.search(r"(?<![a-z0-9_])"+re.escape(shared)+r"(?![a-z0-9_])",output,re.I):
            continue
        if named(attrs[0][0]) or named(workspace.sources[owner].labels.get(attrs[0][0])):
            continue
        options.append(dict(parent=owner,fields=probe["fields"],reference_keys=probe["reference_keys"],
                            evidence="full_scoped_dictionary",meaning_certified=False))
    if len(options)==1:
        return options[0]


def _all_members(workspace,tables,task,request,applied,named):
    """Discharge an irrelevant lookup for an explicitly all-category event total.

    SQL starting from the events must retain every source in the shortlist
    other than this dictionary. Membership and declared roles must be exact
    for *every* event. Dictionary entries with no events remain relevant to
    any population count, including zero-activity rows; do not infer that task.
    """
    if (applied or task.action!="investigate" or len(tables)!=3 or
            sum(len(t.records)*len(t.fields) for t in tables.values())>300000 or
            not re.search(r"只列出?|仅列出?|只输出|只返回|仅输出|仅返回",request) or
            not re.search(r"每(?:条|笔)(?:记录)?(?:各|都)?(?:计算|计|算)一次|逐(?:笔|条)统计",request) or
            re.search(r"包括没有|无记录|零次|无活动|不活跃|缺失的|未登记|以外|排除|例外|"
                      r"不含|只看|限制|按类型|按类别|分类|仅限|白名单|黑名单|筛选|包含|以.{0,14}为准|除了|每个.{1,8}等权|每座|每家|每人|去重|没有.{0,10}也",request)):
        return {}
    protected=re.compile(r"授权|资格|有效|审批|组织权限|准入|白名单|黑名单|权限|审核|排除|豁免|"
                         r"费率|条款|敏感|特权|许可|可见|政策|规则|安全|"
                         r"access|auth|approve|permission|entitlement|consent|eligib|allow|deny|"
                         r"scope|policy|restrict|secur|private|(?:^|_)(?:acl|grant|role|rule|rate|mask)",re.I)
    result={}
    for name,table in tables.items():
        cfg=workspace.sources[name]
        if (len(cfg.primary)!=2 or len(table.fields)!=3 or len(table.records)<2
                or named(name) or named(cfg.label) or not cfg.label
                or any(protected.search(s) for s in [name,cfg.label,*table.fields,*cfg.labels.values()])
                or any(f.type!="text" for f in table.fields.values())):
            continue
        key=cfg.primary
        attr,=(c for c in table.fields if c not in key)
        role=re.fullmatch(r"([\u3400-\u9fff]{2,8})(?:类型|类别|分类|种类)",cfg.labels.get(attr,""))
        if (not role or table.fields[attr].namespace or named(attr) or named(cfg.labels[attr])
                or not re.fullmatch(re.escape(role[1])+r"(?:登记|名录|目录|清单|字典|信息)",cfg.label)):
            continue
        values={r["data"][attr] for r in table.records}
        if (not 2<=len(values)<=64 or
                any(not isinstance(v,str) or not v.strip() or v.strip() in request for v in values)):
            continue
        namespaces=[table.fields[k].namespace for k in key]
        if not all(namespaces) or len(set(namespaces))!=2:
            continue
        known={tuple(r["data"][k] for k in key) for r in table.records}
        if len(known)!=len(table.records) or any(not all(pair) for pair in known):
            continue
        for other,events in tables.items():
            title=workspace.sources[other].label or ""
            if (name==other or not title or not re.search(r"(?:流水|明细|记录)$",title)
                    or not re.search(r"(?:只|仅)统计(?:所有|全部)"+re.escape(role[1])+
                                     r"的"+re.escape(title)+r"(?=，|,|。|；|$)",request)):
                continue
            matches=[[c for c,f in events.fields.items() if f.namespace==ns] for ns in namespaces]
            if any(len(cols)!=1 for cols in matches):
                continue
            fields=[(cols[0],k) for cols,k in zip(matches,key)]
            if any(not cfg.labels.get(k) or cfg.labels[k]!=workspace.sources[other].labels.get(c)
                   for c,k in fields):
                continue
            used={tuple(r["data"][c] for c,_ in fields) for r in events.records}
            if len(used)>=2 and used<=known:
                result[name]=dict(parent=other,fields=fields,evidence="all_categories_on_covered_events",
                                  observed_keys=len(used),reference_keys=len(known),meaning_certified=False)
    return result if len(result)==1 else {}


def supporting_lookups(workspace,tables,task,request,applied):
    """Find structurally redundant shortlist entries. Keep permissions and explicit sources fixed.

    Only a verified single-attribute descriptive dimension may be optional
    in a larger calculation with explicit requested output fields. Never
    reinterpret a fact, rate, authorization table or a reviewed projection.
    """
    if (len(tables)<3 or task.action not in {"investigate","build"}
            or re.search(r"(?:所有|每张|各张|全部|上述|指定的)\s*(?:[一二三四五六七八\d]+[个张份]?)?\s*"
                         r"(?:库|表|数据源|来源)|(?:权限|授权|准入|黑名单|白名单|限制名单|访问控制)|"
                         r"(?:必须|需要|明确)(?:使用|关联|连接)|\b(?:every|all)\s+(?:the\s+)?"
                         r"(?:(?:[2-8]|two|three|four|five|six|seven|eight)\s+)?(?:tables?|sources?)\b|"
                         r"\b(?:allowlist|denylist|whitelist|blacklist|permission|authorization|acl)\b",
                         request,re.I|re.ASCII)):
        return {}
    output=re.search(r"(?:输出|只给|保留|列出|返回|\b(?:return|select|output)\b)(.*)$",request,re.I|re.S)
    def named(value):
        return value and re.search(r"(?<![\w])"+re.escape(value)+r"(?![\w])",request,re.I|re.ASCII)
    if not output or len(set(re.findall(r"[a-zA-Z][a-zA-Z0-9_]{1,63}",output[1])))<2:
        return _all_members(workspace,tables,task,request,applied,named)
    optional={}
    for name,table in tables.items():
        src=workspace.sources[name]
        if len(src.primary)==2:
            possibility=_descriptive_pair(workspace,tables,name,request,named,applied)
            if possibility:
                optional[name]=possibility
            continue
        if (len(src.primary)!=1 or len(table.fields)!=2 or named(name) or named(getattr(src,"label",None))
                or re.search(r"access|permission|allowed|denied|(?:^|_)(?:acl|policy|role|grant|security|rule)s?(?:$|_)",
                             name,re.I)
                or any(named(c) or named(src.labels.get(c)) or f.namespace or f.type!="text"
                       for c,f in table.fields.items())
                or any(a["source"]==name for a in applied)):
            continue
        key,=src.primary
        vals={r["data"][key] for r in table.records}
        if len(vals)!=len(table.records) or len(vals)<2 or None in vals or "" in vals:
            continue
        root=re.sub(r"_(?:id|code|key|no)$","",key,flags=re.I).casefold()
        for parent,other in tables.items():
            if name==parent or len(other.records)<=len(vals) or len(other.fields)<=2:
                continue
            for field,meta in other.fields.items():
                if (meta.type!="text" or meta.namespace or
                        re.sub(r"_(?:id|code|key|no)$","",field,flags=re.I).casefold()!=root):
                    continue
                keys={r["data"][field] for r in other.records}
                if keys==vals:
                    optional[name]=dict(reference_key=key,parent=parent,field=field,
                                        evidence="same_key_set_single_attribute")
    return optional if len(tables)-len(optional)>=2 else {}
