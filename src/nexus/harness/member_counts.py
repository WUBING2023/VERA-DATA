"""Independent checks for an explicitly named, registered global subject count.

The model may select events and compute eligibility, but it cannot use a row
count or a visit ID as a substitute for a person. All checks stay local.
"""
from collections import Counter, defaultdict
import re

from sqlglot import exp,parse_one
from sqlglot.optimizer.scope import traverse_scope

from ..store import digest
from .distinct_rollups import _origin
from .nested_counts import global_id


ADVICE = (
    "Use the registered global subject ID, not the number of records or of transactions. "
    "Carry that ID through the eligibility calculation and count distinct subjects at the "
    "requested final grain. Keep other measures and all cohort filters. Never deduplicate "
    "local IDs across scopes."
)
SITES = (
    "The result disagrees with an independent count of memberships at the requested threshold. "
    "For each global subject, first count distinct sites, not records. Apply exactly the requested "
    "threshold to those counts before computing totals. If applicable use nx_membership_counts."
)

_PERSON=re.compile(r"患者|病人|就诊人|受检者|参与者|受试者|会员|访客|用户|顾客|客户|读者|借阅人|员工|学员|学生|旅客|人员|个人|人")
_NUMBERS={name:n for n,name in enumerate("零一二三四五六七八九十")}
_NUMBERS["两"]=2


def claim(request,workspace,tables):
    """Require one registered namespace and an unambiguous user-supplied column name."""
    if not re.search("去重|独立|不重复|唯一",request):
        return
    members=[(t,k,label) for t,data in tables.items() for k,label in getattr(workspace.sources[t],"labels",{}).items()
             if global_id(label) and k in data.fields and data.fields[k].namespace
             and data.fields[k].type in ("integer","text")]
    if len(members)!=1:
        return
    table,member,label=members[0]
    term=label.split("全局",1)[0]
    if not term or not re.fullmatch(r"[\u3400-\u9fff]{1,16}",term):
        return
    nouns=[re.escape(term)+r"(?:人数|数量|总数|数)"]
    if _PERSON.fullmatch(term):
        nouns.append("人数")
    noun="(?:"+"|".join(nouns)+")"
    action=r"(?:去重|不重复|独立|唯一)(?:的)?"
    if not re.search(action+noun,request) or re.search(
            r"(?:不用|无需|不要|禁止|不)(?:跨.{1,10})?去重|分别去重.{0,12}之和\s*[，。]?\s*$",request):
        return
    # A user may list aliases separately from the definition. Never infer
    # the intended measure from an alias chosen by the agent.
    aliases=set(re.findall(r"(?:"+action+r"|(?:^|[、，,；。\s]))"+noun+
                           r"\s+([A-Za-z][A-Za-z0-9_]{0,63})(?!\w)",request))
    if len(aliases)!=1:
        return
    return table,member,next(iter(aliases))


def _level(text,axis):
    if not axis or re.search("至多|不超过|不多于|最多|小于|少于|排除|仅有|不足|之外|恰好|且|但是|"
                             "仅统计|仅考虑|仅计算|仅包括|仅计入|已完成|停用|有效的|未完成|订单状态",text):
        return
    n=r"([1-9][0-9]{0,3}|[一二两三四五六七八九十])"
    unit=r"\s*(?:家|个|处|所|座|间)?"
    target=r"(?:不同(?:的)?)?"+re.escape(axis)
    levels=[]
    for pattern in (r"至少(?:出现在|来自|覆盖|跨越)?\s*"+n+unit+target,
                    n+unit+r"(?:或更多|及以上|或以上)"+target):
        for m in re.finditer(pattern,text):
            value=m[1]
            levels.append(int(value) if value.isdigit() else _NUMBERS[value])
    if len(levels)==1:
        return levels[0]


def cross_site(request,claim,membership,workspace,tables,names,rows,sql):
    """Compute incidence independently of the generated SQL or its chosen projection."""
    if not membership or not claim or len(rows)!=1:
        return
    source,member,name=claim
    if (membership["table"],membership["group_by"])!=(source,member) or name not in names:
        return
    axis=membership["distinct"]
    label=workspace.sources[source].labels[axis]
    stem=re.sub(r"(?:编号|代码|编码|标识|号码)$","",label)
    level=_level(request,stem)
    if not level:
        return
    # A question with additional eligibility filters requires an equivalent
    # cohort-specific reference, never an unfiltered full-source number.
    tree=parse_one(sql,read="duckdb")
    if tree.find(exp.Join,exp.SetOperation,exp.Window,exp.Qualify,exp.Limit,exp.Offset):
        return
    filters=list(tree.find_all(exp.Where,exp.Having))
    if len(filters)>1:
        return
    if filters:
        test=filters[0].this
        if not isinstance(test,(exp.GTE,exp.GT,exp.LT,exp.LTE)) or not (
                isinstance(test.expression,exp.Literal) or isinstance(test.this,exp.Literal)):
            return
        columns={c.name.casefold() for c in test.find_all(exp.Column)}
        if isinstance(filters[0],exp.Where) and columns.intersection(c.casefold() for c in tables[source].fields):
            return
    groups=defaultdict(set)
    for row in tables[source].records:
        record=row["data"]
        groups[record[member]].add(record[axis])
    counts=[len(s) for s in groups.values() if len(s)>=level]
    expected={name:len(counts)}
    extras=re.findall(r"分别去重(?:后的|后|的)?(?:人数|数量|总数)(?:之和|合计)\s+([A-Za-z][A-Za-z0-9_]{0,63})(?!\w)",request)
    if len(extras)==1 and extras[0]!=name and extras[0] in names:
        expected[extras[0]]=sum(counts)
    verified=all(rows[0][names.index(k)]==val for k,val in expected.items())
    return dict(verified=verified,threshold=level,fields=list(expected),axis=axis,source=source,identity=member)


def _field(scope,origin):
    """Only follow direct column references, including renames and key-preserving groups."""
    matches=[]
    for alias,(_,source) in scope.selected_sources.items():
        if isinstance(source,exp.Table):
            if source.name.casefold()==origin[0]:
                matches.append(exp.column(origin[1],table=alias,quoted=True))
        elif not source.outer_columns and isinstance(source.expression,exp.Select):
            for term in source.expression.selects:
                col=term.unalias()
                if isinstance(col,exp.Column) and _origin(source,col)==origin:
                    matches.append(exp.column(term.alias_or_name,table=alias,quoted=True))
    if len(matches)==1:
        return matches[0]


def verify(claim,sql,names,rows,aliases,read):
    """Paired execution on the same final population. Do not expose any raw identifiers."""
    if not claim or not rows:
        return
    table,member,name=claim
    if name not in names:
        return
    if table not in aliases:
        return
    origin=aliases[table].casefold(),member.casefold()
    tree=parse_one(sql,read="duckdb")
    if (not isinstance(tree,exp.Select) or tree.find(exp.Window,exp.SetOperation)
            or any(tree.args.get(k) for k in ("limit","offset","qualify","having","distinct"))
            or len(tree.selects)!=len(names)):
        return
    idx=names.index(name)
    measure=tree.selects[idx].unalias()
    if not isinstance(measure,exp.Count):
        return
    operand=measure.this
    if isinstance(operand,exp.Distinct) and len(operand.expressions)==1:
        operand=operand.expressions[0]
    if not isinstance(operand,(exp.Star,exp.Column)):
        return
    proof={"source":table,"identity":member,"field":name,"before":digest(sql)}
    def stop(problem):
        return None,{**proof,"problem":problem}
    outer=list(traverse_scope(tree))[-1]
    field=_field(outer,origin)
    if field is None or any(k in sql.casefold() for k in ("__nx_subjects","__nx_invalid")):
        return stop("unproven_subject_provenance")
    distinct=exp.Count(this=exp.Distinct(expressions=[field.copy()]))
    text=exp.cast(field.copy(),"VARCHAR")
    usable=exp.and_(exp.NEQ(this=text.copy(),expression=exp.Literal.string("")),
                    exp.EQ(this=text.copy(),expression=exp.Trim(this=text)))
    invalid=exp.Case().when(usable,exp.Literal.number(0)).else_(exp.Literal.number(1))
    probe=tree.copy()
    probe.append("expressions",distinct.copy().as_("__nx_subjects"))
    probe.append("expressions",exp.Sum(this=invalid).as_("__nx_invalid"))
    cols,observed=read(probe.sql(dialect="duckdb"))
    if list(cols[:-2])!=list(names) or Counter(r[:-2] for r in observed)!=Counter(rows):
        return stop("subject_probe_changed_result")
    if any(r[-1] not in (0,None) for r in observed):
        return stop("incomplete_subject_identifiers")
    changed=sum(r[-2]!=r[idx] for r in observed)
    proof.update(checked_groups=len(rows),different_groups=changed)
    if not changed:
        return (sql,names,rows),proof
    measure.replace(distinct)
    better=tree.sql(dialect="duckdb")
    updated,revised=read(better)
    expected=Counter(r[:idx]+(r[-2],)+r[idx+1:-2] for r in observed)
    if list(updated)!=list(names) or Counter(revised)!=expected:
        return stop("changed_other_measures")
    return (better,updated,revised),{**proof,"after":digest(better)}
