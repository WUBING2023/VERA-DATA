"""Verify whether a local identifier loses its scope after a correct join.

This check is deliberately narrow: an explicit local-numbering statement,
a request counting a named document, or event counts with a labelled owner, a
declared two-column parent key, repeated numbers, then an actual SELECT,
GROUP BY, DISTINCT count or window containing the number without the scope.
No automatic join or key rewriting.
"""
import re

from sqlglot import exp,parse_one
from sqlglot.optimizer.scope import traverse_scope

from ..algorithms.relation_proof import _before


def _document_number(cfg,request):
    """Require agreement between a business object, its serial, its owner and the requested count.

    The user need not name every owner when asking for a total at a higher
    level. No inference from a generic column called ID or a single duplicate.
    """
    title=(getattr(cfg,"label",None) or "").strip()
    labels=getattr(cfg,"labels",{}) or {}
    if (not re.fullmatch(r"[\u3400-\u9fff]{1,17}单|[\u3400-\u9fff]{0,16}(?:票据|合同|发票|凭证|单据)|"
                         r"(?:invoice|receipt|order|ticket|voucher|contract|work order)",title,re.I)
            or re.search(r"按号|忽略|只按|仅按|不同.{0,10}(?:单号|编号)|单号数|编号数|跨.{0,6}合并|"
                         r"合为一|不区分|不分|编码数|不看|全局唯一|同号|重号|去重.{0,5}(?:号|代码)|"
                         r"\b(?:ignore|distinct (?:codes|numbers)|global|irrespective|without regard)\b",request,re.I)):
        return
    stem=re.escape(title)
    if not re.search(rf"{stem}(?:的)?(?:总数|数目|数量|数|笔数|张数)|"
                     rf"(?:多少|几)(?:张|个|份|笔)?{stem}|"
                     rf"\b(?:count|number|total|how many)(?: of)? (?:the )?{stem}s?\b",request,re.I):
        return
    serials=[k for k in cfg.primary if re.fullmatch(
            rf"{stem}(?:号|编号|号码|序号|代码| (?:number|no|id))",labels.get(k,"").strip(),re.I)]
    if len(serials)!=1:
        return
    serial,=serials
    owner,=(k for k in cfg.primary if k!=serial)
    if re.fullmatch(r"(?:城市|地区|区域|场站|门店|车间|营业部|支行|院区|中心|网点|分公司|站点|机构|工厂|仓库|分校|园区)"
                    r"(?:代码|编码|名称|编号|标识|号)?|(?:site|city|branch|office|store|factory|warehouse|facility)"
                    r"(?: code| id| name)?",labels.get(owner,"").strip(),re.I):
        return serial


def _labelled_local_serial(cfg, request):
    """A qualified local serial and owner may identify the requested event.

    Require an event name in the title, serial and count. In particular a
    customer number in a transaction table is not a transaction identifier.
    """
    title=(getattr(cfg, "label", None) or "").strip()
    labels=getattr(cfg, "labels", {}) or {}
    if not title or re.search(
            r"号码|编号|重号|同号|全局|按号|忽略|不分|不区分|不考虑|跨.{0,6}合并|标识数|代码数|"
            r"\b(?:ignore|irrespective|numbers|identifiers|codes|across all|distinct ids)\b", request, re.I):
        return
    candidates=[]
    for serial in cfg.primary:
        owner,=(k for k in cfg.primary if k!=serial)
        name=labels.get(serial,"").strip()
        where=labels.get(owner,"").strip()
        local=re.fullmatch(r"([\u3400-\u9fff]{1,6})内([\u3400-\u9fff]{2,14}?)(?:编号|序号|号码|号)",name)
        if local:
            site,event=map(re.escape,local.groups())
            if (re.fullmatch(site+r"[\u3400-\u9fff]{0,2}?(?:代码|编码|名称|编号|标识|号)",where)
                    and re.fullmatch(r"[\u3400-\u9fff]{0,6}"+event+r"(?:登记|流水|记录|明细|台账)?",title)
                    and re.search(rf"(?:多少|几)(?:笔|张|件|次|份){event}|"
                                  rf"{event}(?:的|登记|记录)?(?:笔数|次数|件数|数量|有多少笔)",request)):
                candidates.append(serial)
            continue
        label=re.fullmatch(r"(?:site|branch|office|store|facility|department|local)[- ]"
                           r"(?:local )?([a-z]+(?: [a-z]+)?) (?:id|no|number)",name,re.I)
        if label:
            event=re.escape(label[1])
            site=where.split(" ")[0] if where else ""
            if (re.fullmatch(r"(?:site|branch|office|store|facility|department) (?:id|code|number)",where,re.I)
                    and (name.lower().startswith("local ") or name.lower().startswith(site.lower()))
                    and re.fullmatch(event+r"(?:s| log| register| records?)?",title,re.I)
                    and re.search(rf"\b(?:count|number|how many|total)(?: of)? (?:distinct )?{event}s?\b",
                                  request,re.I)):
                candidates.append(serial)
    return candidates[0] if len(candidates)==1 else None


def projected_numbers(workspace, tables, aliases, identities):
    """Follow an already proven local serial into a declared, contained reference.

    This only adds negative evidence for lossy aggregations. It cannot select
    an extra table, allow a join, or change any assigned namespace.
    """
    if (len(identities)!=1 or not 2<=len(tables)<=8 or
            sum(len(t.records)*len(t.fields) for t in tables.values())>300000):
        return []
    root,=identities
    parent=next((name for name in tables if aliases.get(name)==root["table"]),None)
    if parent is None:
        return []
    def role(table, column):
        return tables[table].fields[column].namespace, workspace.sources[table].labels.get(column,"").strip()
    fields=(root["scope"],root["number"])
    keys=[role(parent,k) for k in fields]
    if not all(ns and label for ns,label in keys) or keys[0][0]==keys[1][0]:
        return []
    known={tuple(row["data"][c] for c in fields) for row in tables[parent].records}
    carries=[]
    for name,table in tables.items():
        if name==parent:
            continue
        matches=[[c for c in table.fields if role(name,c)[0]==ns] for ns,_ in keys]
        if any(len(options)!=1 for options in matches):
            continue
        cols=[options[0] for options in matches]
        if [role(name,c) for c in cols]!=keys:
            continue
        observed={tuple(row["data"][c] for c in cols) for row in table.records}
        if observed<=known and len({k[1] for k in observed})<len(observed):
            carries.append(dict(table=aliases[name],scope=cols[0],number=cols[1]))
    return carries


def local_numbers(workspace,tables,aliases,request):
    # Cross-site reuse of the *number itself* can be the requested measure.
    # Do not reinterpret a deliberate collision audit as entity counting.
    if re.search(r"(?:检查|排查|统计|找出|列出|查看).{0,22}(?:重号|重复编号|共用的?编号|重复使用的?号码)"
                 r"|\b(?:find|list|count|audit)\b.{0,30}\b(?:shared|reused|duplicate) (?:numbers|codes)\b",
                 request,re.I):
        return []
    explicit=re.search(r"(?:号|编号|编码|代码|ID).{0,10}(?:仅|只|限于).{0,16}(?:内|范围|本地|唯一|有效)"
                     r"|(?:单号|编号|编码|号码)在.{1,10}内(?:有效|唯一)"
                     r"|(?:编号|单号|号码).{0,8}(?:会重复|可能重复|重复使用)"
                     r"|\b(?:number|id|code)s?\b.{0,28}\b(?:unique (?:only )?(?:per|within)|local to|reused)\b",
                     request,re.I)
    occurrences=re.search(r"(?:服务|操作|使用|访问|到访|检查|受理|诊疗|交易|办件|维护|登记)(?:的)?(?:次数|笔数|件数|总数)"
                          r"|\b(?:number of|total|count)\s+(?:service )?(?:visits|transactions|events|registrations)\b",
                          request,re.I)
    if not explicit and re.search(
            r"不同(?:的)?(?:原始)?(?:登记|受理|流水|服务|交易)?(?:号|编号)|忽略|不分|全局唯一|只按|仅按|"
            r"\b(?:disregard|regardless of|distinct numbers|unique codes)\b",request,re.I):
        return []
    result=[]
    for table,data in tables.items():
        cfg=workspace.sources[table]
        if len(cfg.primary)!=2:
            continue
        document=(_document_number(cfg,request) or _labelled_local_serial(cfg,request)) if not explicit else None
        if document:
            numbered=[document]
        elif explicit:
            numbered=[c for c in cfg.primary if
                      re.search(r"(?:^|_)(?:no|num|number|serial|ref|id|code)$",c,re.I)
                      or re.search(r"单号|编号|序号|号码|流水号|登记号|受理号",cfg.labels.get(c,""))]
        else:
            if not occurrences:
                continue
            # A transaction count and a person count have different grains.
            # Do not infer this role from a generic *_id or repeated values.
            numbered=[c for c in cfg.primary if re.search(
                r"(?:登记|受理|票据|工单|服务|交易|访问|业务|流水|记录|操作)(?:编号|号|序号)$"
                r"|\b(?:event|visit|service|registration|transaction|receipt) (?:id|number|no)$",
                cfg.labels.get(c,"").strip(),re.I)]
        if len(numbered)>1:
            # 'department_id' and 'invoice_no': a suffix indicating an actual
            # sequence number is stronger than the generic suffix 'id'.
            numbered=[c for c in numbered if re.search(r"(?:^|_)(?:no|num|number|serial)$",c,re.I)
                      or re.search(r"单号|序号|流水号",cfg.labels.get(c,""))]
        if len(numbered)!=1:
            continue
        number,=numbered
        scope,=(k for k in cfg.primary if k!=number)
        if not explicit and not document:
            name=cfg.labels.get(scope,"").strip()
            if (not re.search(r"(?:中心|门店|网点|车间|部门|分部|站点|院区|校区|科室|支行|柜台|场所|"
                              r"\b(?:site|centre|center|branch|office|facility|shop|station|department))"
                              r"(?:代码|编码|名称|编号| code| id)?$",name,re.I)
                    or name.casefold() not in request.casefold()):
                continue
        keys={(rec["data"][scope],rec["data"][number]) for rec in data.records}
        if (len(keys)!=len(data.records) or any(None in k or "" in k for k in keys)
                or len({k[1] for k in keys})==len(keys)):
            continue
        result.append(dict(table=aliases[table],scope=scope,number=number))
    return result


def detail_paths(workspace,tables,aliases,identities,scoped):
    """Additional vetoes for a document with multiple detail ledgers.

    Only a unique, lossless composite projection onto the registered parent
    and a shared business serial qualify. A department/site label can add a
    qualifier like 'issuing', never replace a different owner. The measured
    paths are checked separately; never infer child-to-child equivalence.
    """
    from .path_evidence import _contained
    if (len(identities)!=1 or not 2<=len(tables)<=8
            or sum(len(t.records)*len(t.fields) for t in tables.values())>300000):
        return []
    identity,=identities
    root=next((k for k,v in aliases.items() if v==identity["table"]),None)
    if root not in tables:return []
    parent=workspace.sources[root]
    title=(getattr(parent,"label",None) or "").strip()
    serial,owner=identity["number"],identity["scope"]
    if not title or not re.fullmatch(re.escape(title)+r"(?:号|编号|号码|序号|代码)",
                                     parent.labels.get(serial,"").strip()):return []
    fields=parent.labels
    site=re.sub(r"(?:代码|编码|编号|标识|名称|号)$","",fields[owner].strip())
    if len(site)<2 or any(tables[root].fields[k].namespace for k in parent.primary):return []
    candidates=[]
    for name,rows in tables.items():
        child=workspace.sources[name]
        if (name==root or len(child.primary)<3 or any(
                p["detail"]==aliases[name] or p["parent"]==aliases[name] for p in scoped)):
            continue
        hit=_contained(rows,tables[root],parent.primary)
        if not hit or hit["records"]<=hit["covered_keys"]:continue
        fk={k:c for c,k in hit["fields"]}
        if not set(fk.values())<=set(child.primary):continue
        labels=getattr(child,"labels",{}) or {}
        if (labels.get(fk[serial],"").strip()!=fields[serial].strip() or
                not re.fullmatch(r"(?:受理|开单|签发|出单|登记|办理|所属)?"+re.escape(site)+
                    r"(?:代码|编码|名称|编号|标识|号)?",labels.get(fk[owner],"").strip())):
            continue
        candidates.append(dict(parent=aliases[root],detail=aliases[name],
                               keys=[[k,fk[k]] for k in parent.primary],
                               covered_keys=hit["covered_keys"],meaning_certified=False))
    return candidates


def _partitions(node):
    """Yield direct grouping, distinct and partition keys, including ordinal projections."""
    group=node.args.get("group")
    expressions=[v.unalias() for v in node.selects]
    aliases={item.alias.casefold():item.unalias() for item in node.selects if item.alias}
    keys=[]
    if group:
        for key in group.expressions:
            if isinstance(key,exp.Literal) and key.is_int and 1<=int(key.this)<=len(expressions):
                key=expressions[int(key.this)-1]
            elif isinstance(key,exp.Column) and not key.table:
                key=aliases.get(key.name.casefold(),key)
            keys.append(key)
        yield "group",keys
    if node.args.get("distinct"):
        yield "distinct",expressions
    for count in node.find_all(exp.Count):
        if count.find_ancestor(exp.Select) is node and isinstance(count.this,exp.Distinct):
            yield "count_distinct",keys+list(count.this.expressions)
    for window in node.find_all(exp.Window):
        if window.find_ancestor(exp.Select) is node:
            yield "partition",window.args.get("partition_by") or []


def _probeable(key):
    # The same deterministic period/label expression may be used for a
    # group and its witness. Never transplant a window, subquery or aggregate.
    return isinstance(key,exp.Column) or (
        isinstance(key,(exp.TimeToStr,exp.DateTrunc,exp.TimestampTrunc,exp.Month,exp.Year,exp.Quarter))
        and key.find(exp.Column) is not None
        and not key.find(exp.AggFunc,exp.Window,exp.Query,exp.Anonymous))


def _measured_partitions(node):
    """A conditional distinct count sees only the contributing rows."""
    group=[]
    for op,keys in _partitions(node):
        if op=="group":
            group=keys
        if op!="count_distinct":
            yield op,keys,()
    for count in node.find_all(exp.Count):
        if count.find_ancestor(exp.Select) is not node or not isinstance(count.this,exp.Distinct):
            continue
        keys=list(count.this.expressions)
        where=[]
        if isinstance(count.parent,exp.Filter) and isinstance(count.parent.expression,exp.Where):
            where.append(count.parent.expression.this)
        if len(keys)==1 and isinstance(keys[0],exp.Case):
            case=keys[0]
            arms=case.args.get("ifs",[])
            if (not case.this and len(arms)==1 and isinstance(arms[0].args.get("true"),exp.Column)
                    and isinstance(case.args.get("default"),(exp.Null,type(None)))):
                where.append(arms[0].this)
                keys=[arms[0].args["true"]]
        yield "count_distinct",group+keys,where


def _counterexample(node,keys,owner,where=()):
    """Count collision groups on the actual, filtered input. No cell values are exported."""
    probe=node.copy()
    for arg in ("having","qualify","order","distinct","limit","offset","windows"):
        probe.set(arg,None)
    probe.set("with_",_before(node))
    for term in where:
        probe=probe.where(term.copy(),copy=False)
    probe.set("expressions",[exp.alias_(exp.Literal.number(1),"sample",quoted=True)])
    probe.set("group",exp.Group(expressions=[v.copy() for v in keys]))
    distinct=exp.Count(this=exp.Distinct(expressions=[owner]))
    probe.set("having",exp.Having(this=exp.GT(this=distinct,expression=exp.Literal.number(1))))
    return exp.select("COUNT(*) AS conflicts").from_(probe.subquery(alias="check_groups")).sql(
        dialect="duckdb",comments=False)


def _parent_count(request):
    """Only use a joined-row counterexample for an explicit count of parent documents."""
    if not re.search(r"单据?(?:的)?(?:数量|总数|数目|量|数)|(?:多少|几张|几份).{0,8}单"
                     r"|\b(?:number of|how many|count)\s+(?:distinct\s+)?(?:orders|tickets|invoices|jobs)\b",
                     request,re.I):
        return False
    return not re.search(r"行数|笔数|记录数|人次|单次|条数|明细数|按笔|逐笔计数|统计流水|按明细"
                         r"|\b(?:rows|occurrences|line item counts?|count payments|records)\b",request,re.I)


def _outside_count(node,condition,request,read):
    """Counterexample for a jointly requested quantity + amount, not independent metrics."""
    if not re.search(r"(?:数量|单据?数|单量|总数|数目)(?:和|、|与|及|以及)(?:对应|这些单据的)?"
                     r"(?:净|实|应|总|合计|收|金|费|款|税|价|支)"
                     r"|\b(?:number|count) of (?:orders|tickets|invoices|jobs) and (?:their )?"
                     r"(?:net|total|sum|amount)\b",request,re.I):
        return
    if re.search(r"不论|无论|不限制|不限状态|所有状态|独立统计|分别按|其他状态|不区分|全状态"
                 r"|irrespective|regardless|independent|all statuses",request,re.I):
        return
    if not isinstance(condition,exp.EQ):
        return
    tests=[v.this for v in condition.find_all(exp.Literal) if v.is_string]
    if len(tests)!=1 or not tests[0] or tests[0].casefold() not in request.casefold():
        return
    sums=[s for item in node.selects for s in item.find_all(exp.Sum)
          if s.find_ancestor(exp.Select) is node and not s.find_ancestor(exp.Window)]
    if len(sums)!=1 or isinstance(sums[0].this,exp.Distinct):
        return
    fn,=sums
    added=fn.this
    if not added.find(exp.Column):
        return
    probe=node.copy()
    for k in ("group","order","limit","offset"):
        probe.set(k,None)
    probe.set("with_",_before(node))
    probe.set("expressions",[exp.Count(this=exp.Star()).as_("counted")])
    # A null condition is excluded by FILTER as well.
    probe=probe.where(exp.not_(exp.Paren(this=exp.Is(this=condition.copy(),expression=exp.true()))),copy=False)
    if isinstance(fn.parent,exp.Filter):
        probe=probe.where(fn.parent.expression.this.copy(),copy=False)
    probe=probe.where(exp.NEQ(this=exp.Paren(this=added.copy()),expression=exp.Literal.number(0)),copy=False)
    return read(probe.sql(dialect="duckdb",comments=False))


def _fanout(node,inputs,identity,read,request):
    """Count duplicated full parent keys per group, with the actual JOIN/WHERE and count filter.

    A COUNT FILTER is *not* a global WHERE for adjacent aggregates. Carry that
    distinction into the repair feedback without assigning a business meaning.
    """
    if (not node.args.get("joins") or not node.args.get("from_") or
            any(node.args.get(k) for k in ("having","qualify","distinct","windows"))):
        return
    alias=node.args["from_"].this.alias_or_name.casefold()
    fields=inputs.get(alias,{})
    names=[]
    for role in ("scope","number"):
        found=[k for k,v in fields.items() if v==(identity,role)]
        if len(found)!=1:
            return
        names.append(exp.column(found[0],table=alias,quoted=True))
    keys=next((keys for op,keys in _partitions(node) if op=="group"),[])
    if not all(_probeable(k) for k in keys):
        return
    counters=[f for item in node.selects for f in item.find_all(exp.Count)
              if f.find_ancestor(exp.Select) is node and not f.find_ancestor(exp.Window)]
    if len(counters)!=1:
        return
    count,=counters
    arg=count.this
    if not (isinstance(arg,(exp.Star,exp.Distinct)) or isinstance(arg,exp.Literal) and arg.is_int or
            isinstance(arg,exp.Column) and arg.table.casefold()==alias and arg.name.casefold() in fields):
        return
    term=count.parent
    guarded=isinstance(term,exp.Filter)
    if guarded:
        if not isinstance(term.expression,exp.Where):
            return
        condition=term.expression.this
        if any(c.table.casefold()!=alias for c in condition.find_all(exp.Column)):
            return
    # Skip arithmetic on counts, which can implement its own correction.
    parent=(term if guarded else count).parent
    if parent is not node and not isinstance(parent,exp.Alias):
        return
    outside=_outside_count(node,condition,request,read) if guarded else None
    if isinstance(arg,exp.Distinct):
        if outside:
            return dict(operation="outside_count",conflicts=outside,amount_rows_outside_count=outside)
        return
    probe=node.copy()
    for k in ("order","limit","offset"):
        probe.set(k,None)
    probe.set("with_",_before(node))
    if guarded:
        probe=probe.where(condition.copy(),copy=False)
    probe.set("expressions",[exp.alias_(exp.Literal.number(1),"used",quoted=True)])
    probe.set("group",exp.Group(expressions=[k.copy() for k in keys]+names))
    probe.set("having",exp.Having(this=exp.GT(this=exp.Count(this=exp.Star()),expression=exp.Literal.number(1))))
    sql=exp.select("COUNT(*) AS conflicts").from_(probe.subquery(alias="check_entities")).sql(
        dialect="duckdb",comments=False)
    duplicates=read(sql)
    return dict(operation="parent_count" if duplicates or not outside else "outside_count",
                conflicts=duplicates or outside or 0,duplicate_keys=duplicates,
                count_filter_only=guarded,amount_rows_outside_count=outside)


def inspect_groups(sql,identities,read,*,request="",references=()):
    """Keep projection provenance through renamed columns. Never accept an inaccessible key as proof."""
    if not identities:
        return []
    bindings=[*identities,*references]
    base={s["table"].casefold():{s[c].casefold():(i,c) for c in ("scope","number")}
          for i,s in enumerate(bindings)}
    exported={}
    checks=[]
    count_parents=len(identities)==1 and _parent_count(request)
    for level in traverse_scope(parse_one(sql,read="duckdb")):
        node=level.expression
        if not isinstance(node,exp.Select):
            continue
        inputs={name.casefold():(base.get(src.name.casefold(),{}) if isinstance(src,exp.Table)
                                 else exported.get(id(src),{}))
                for name,(_,src) in level.selected_sources.items()}
        if count_parents and len(checks)<12:
            count=_fanout(node,inputs,0,read,request)
            if count is not None:
                checks.append(dict(identities[0],**count))
                if count["conflicts"]:
                    return checks
        def resolve(term):
            if not isinstance(term,exp.Column):
                return None
            field=term.name.casefold()
            found=[(name,*cols[field]) for name,cols in inputs.items()
                   if field in cols and (not term.table or term.table.casefold()==name)]
            return found[0] if len(found)==1 else None
        for operation,keys,where in _measured_partitions(node):
            origins={resolve(expr) for expr in keys}
            for entry in sorted(x for x in origins if x and x[2]=="number"):
                ref,i,_=entry
                if (ref,i,"scope") in origins:
                    continue
                owners=[col for col,bind in inputs[ref].items() if bind==(i,"scope")]
                check=dict(bindings[i],operation=operation,conflicts=None)
                if owners and all(_probeable(k) for k in keys) and len(checks)<12:
                    owner=exp.column(owners[0],table=ref,quoted=True)
                    check["conflicts"]=read(_counterexample(node,keys,owner,where))
                checks.append(check)
                if check["conflicts"]!=0:
                    return checks
        projected={}
        for i,term in enumerate(node.selects):
            identity=resolve(term.unalias())
            if identity:
                field=level.outer_columns[i] if i<len(level.outer_columns) else term.alias_or_name
                projected[field.casefold()]=identity[1:]
        exported[id(level)]=projected
    return checks
