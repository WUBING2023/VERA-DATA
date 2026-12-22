"""Corroborate a category already in a request, using approved compact enums.

A match is a necessary condition, not a license to disclose any cell. Only
an exact substring in the user's text can leave the local check. Catalog
metadata cannot request a file, a join, an added column or a new purpose.
"""
from dataclasses import dataclass
import json
import re

from sqlglot import exp, parse_one

from .sql_checks import quote


GUIDE = ("These are necessary category restrictions, found verbatim in the request and in "
         "the named authorized field. Use the observed value alone, without the noun, verb "
         "aspect or field label. Require equality in the SELECT that reads that table. "
         "Where presence or absence is requested, filter the events before testing the "
         "complete parent key. For absence, exclude matching keys, not all keys with events. "
         "Count only qualifying occurrences toward a minimum.")
ADVICE = ("Missing a necessary category restriction on a named source. Use the exact "
          "observed literal and corresponding field before grouping, ranking or testing "
          "whether the event occurred. Preserve every other condition.")
_EXCLUDE = re.compile(
    r"字面|原样|精确匹配|原始值|编码值|核对编码|取值范围|是否存在|原码|举例|未包含|"
    r"分别统计|对比|比较|占比|比例|分母|排除|以外|除外|不含|不用|不使用|不用看|"
    r"全量|份额|或|二选一|只使用|不要关联|无需关联|只用|仅使用|仅用|[=“”‘’「」'\x60\"]")
_EVENT = re.compile(r"(?:[\u3400-\u9fff]{1,8})?(?:操作|动作|事件|记录|处理|审核|检验|处置)(?:结果|类别|种类|类型|名称)?$")
_LABEL = re.compile(r"([\u3400-\u9fff]{2,9}?)(状态|类型|类别|种类|等级|方式|品类|结果)$")
_WORD = re.compile(r"[\u3400-\u9fff]{2,10}$")
_MIN = r"(?:至少|不少于|达到|超过|多于)(?:发生|有|出现|达到|为)?(?:[1-9]\d?|[一二三四五六七八九十两])次"
_NEG = re.compile(r"(?:从未|从来没(?:有)?|从没(?:有)?|未曾|不曾)$")


@dataclass(frozen=True)
class Constraint:
    source: str
    field: str
    value: str
    phrase: str
    role: str

    def facts(self):
        return dict(source=self.source,field=self.field,value=self.value,phrase=self.phrase)


# A boundary exclusion is about elapsed time. A category exclusion, on the
# other hand, invalidates an affirmative membership test. Keep them separate.
_DURATION = r"[1-9]\d{0,3}\s*(?:分钟|小时|天|日|秒)"
_OMIT_END = re.compile(r"不含(?:满|整)?\s*" + _DURATION + r"(?:时刻|整)?(?=[，。；、,;?!？！\s]|$)")


def timed_count(request):
    return (len(request)<=4000 and re.search(_DURATION+r"(?:之)?内",request)
            and re.search(r"多少|几笔|几次|几条|次数|条数|数量|笔数|单数|单量|几张",request)
            and not re.search(r"没有|未曾|从未|从没|不曾|不存在|不计|并非|排除|无论|不分|不限|不论|"
                              r"按状态|所有状态|分别统计|占比|比较|对比|以上|以下|以外|不包含|或者",request))


def eligible(request):
    context = _OMIT_END.sub("",request) if timed_count(request) else request
    return (len(request)<=4000 and not _EXCLUDE.search(context)
            and bool(re.search("统计|合计|汇总|总额|累计|多少|几人|几笔|人数|笔数|次数|数量|均值|平均|总数|最大|最多",request)))


def labels_supported(label):
    return isinstance(label,str) and (_LABEL.fullmatch(label) or _EVENT.fullmatch(label))


def recognize(request, source, field, label, title, values):
    """Short category + registered noun, explicit status, or quantified event."""
    if not labels_supported(label) or not 2 <= len(values) <= 64 or not eligible(request):
        return
    if any(not isinstance(v,str) or len(v)>48 for v in values):
        return
    candidates=[v for v in values if v and v in request]
    if len(candidates)!=1:
        return
    value,=candidates
    if not _WORD.fullmatch(value) or request.count(value)!=1:
        return
    before,_,after=request.partition(value)
    if (re.match(r"(?:和|与|以及|或者|或|、|才算|的?除外|以外|与否|不计|率)",after)
        or re.search(r"(?:除了|不是|不为|不含|不包括|并非|不只|排除|无论|忽略|仍未|或|和|与|非)$",before)):
        return
    if _EVENT.fullmatch(label):
        if _NEG.search(before) and not re.match("过?的?(?:比例|数量占比)",after):
            return Constraint(source,field,value,value,"absence")
        suffix=re.match(r"操作|动作|事件|记录",after)
        if suffix and (re.search(_MIN+"$",before) or re.match(_MIN,after[suffix.end():])):
            if re.search("未曾|不曾|从未|从没|(?:不是|不满足|低于|没有)(?:至少|不少于)|并非|不包括",request):
                return
            return Constraint(source,field,value,value+suffix[0],"occurrence")
    match=_LABEL.fullmatch(label)
    if not match or re.search(r"(?:不|未|没|无|没有|未曾|并不|从未|不是|不算|不得|不是已|未曾已|未能|不要|并非已)$",before):
        return
    noun,kind=match.groups()
    if timed_count(request) and isinstance(title,str):
        # The registered title can be more specific than a field such as
        # "document status". A different or partial noun is insufficient.
        if (kind=="状态" and _WORD.fullmatch(title) and
                re.match(r"的?"+re.escape(title)+r"(?!状态|以外|除外|不计|和|与|或|、)",after)):
            return Constraint(source,field,value,value+title,"status")
        if (kind in ("结果","类型","类别") and noun in title
                and re.match(re.escape(noun)+r"(?:次数|条数|笔数|数量|记录|的有(?:几|多少)|[，。；、,;?？\s]|$)",after)
                and (re.search(r"出现过|发生过|至少[一1]次|有过",before)
                     or re.match(re.escape(noun)+r"(?:次数|条数|笔数|数量)",after))):
            return Constraint(source,field,value,value+noun,"occurrence")
    if kind=="状态" and isinstance(title,str) and noun in title:
        # A label can name the common head noun ("批次状态") while the
        # request spells out the complete registered title ("配送批次").
        qualified=(title!=noun and _WORD.fullmatch(title)
                   and re.match(r"的?"+re.escape(title)+r"(?=的|共有|一共|合计|总数|[，。；,;？?]|$)",after))
        if (re.search(re.escape(noun)+r"(?:的)?状态(?:为|是)$",before)
            or (qualified or re.match(r"的?"+re.escape(noun)+r"(?!状态)",after))
            and not re.search(r"所有状态|不分状态|不论状态|不限状态|无论状态|状态不限",request)):
            return Constraint(source,field,value,value,"status")
    elif kind in ("类别","类型","种类","品类","等级","方式") and (
            after.startswith(noun) and not re.match(r"(?:或|和|与|不计|以外|除外|类型|类别|不限)",after[len(noun):])):
        return Constraint(source,field,value,value+noun,"category")


def unique(items):
    """Reject duplicate owners or repeated meanings; never resolve a tie by column order."""
    return [v for v in items if v and sum(other.value==v.value for other in items if other)==1]


def category_context(text, labels, primary):
    """Do not treat a key-scope declaration as a state mentioned by the user.

    In a sentence like '单号在院区之间会重复', the substring '在院' can
    also be a valid stored status. Only mask a precise statement about two
    documented parts of the same identifier. Never change the question.
    """
    if not 2 <= len(primary) <= 4 or "在" not in text:
        return text
    names = [labels.get(k) for k in primary]
    if any(not isinstance(v, str) or not re.fullmatch(r"[\u3400-\u9fff]{2,18}",v) for v in names):
        return text
    for label in names:
        owner = re.sub(r"(?:代码|代号|编码|编号)$", "", label)
        if len(owner) < 2 or owner == label:
            continue
        for key in names:
            if label == key:
                continue
            phrase = (re.escape(key) + r"在(?:不同|各)?" + re.escape(owner)
                      + r"(?:之)?间(?:可能|可以|有时|也)?(?:会)?(?:重复|重号|不唯一)(?=[，。；,\s]|$)")
            text = re.sub(phrase, lambda m:" " * len(m.group()), text)
    return text


def registered(db,catalog,request,notice):
    """Read only explicit structured column labels in a trusted, pre-authorized projection."""
    if (not eligible(request) or not isinstance(notice,str) or len(notice)>30000
            or not notice.lstrip().startswith("{")):
        return []
    try:
        meta=json.loads(notice)
    except (ValueError,RecursionError):
        return []
    if not isinstance(meta,dict) or set(meta)!=set(catalog):
        return []
    columns=[]
    for name,doc in meta.items():
        if not isinstance(doc,dict):
            return []
        labels=doc.get("business_labels")
        primary=doc.get("verified_keys")
        keys=doc.get("declared_namespaces")
        if (not isinstance(labels,dict) or not isinstance(primary,list) or not isinstance(keys,dict)
                or not all(isinstance(k,str) for k in primary)):
            return []
        request = category_context(request, labels, primary)
        for col,label in labels.items():
            kind=catalog[name]["columns"].get(col)
            if (col not in primary and col not in keys and kind in ("VARCHAR","TEXT")
                and labels_supported(label)):
                columns.append((name,col,label,doc.get("business_label")))
    if not 1<=len(columns)<=10:
        return []
    found=[]
    for name,col,label,title in columns:
        q=quote(col)
        sql=f"SELECT DISTINCT left({q},49) FROM {quote(name)} WHERE {q} IS NOT NULL LIMIT 65"
        values={v for v, in db.execute(sql).fetchall()}
        found.append(recognize(request,name,col,label,title,values))
    return unique(found)


def _tests(node):
    if node is None:
        return
    node=node.unnest()
    if isinstance(node,exp.And):
        yield from _tests(node.this)
        yield from _tests(node.expression)
    if isinstance(node,exp.EQ):
        yield node.this,node.expression
        yield node.expression,node.this


def required_equalities(sql,conditions):
    """Check each active physical read, never just an occurrence in returned SQL text."""
    if not conditions:
        return True
    from sqlglot.optimizer.scope import build_scope
    root=build_scope(parse_one(sql,read="duckdb"))
    if not root:
        return False
    found=set()
    seen=set()
    pending=[root]
    while pending:
        scope=pending.pop()
        if id(scope) in seen:
            continue
        seen.add(id(scope))
        select=scope.expression
        if not isinstance(select,exp.Select):
            return False
        pending.extend(scope.subquery_scopes)
        restrictions=[]
        if where:=select.args.get("where"):
            restrictions.extend(_tests(where.this))
        joins=select.args.get("joins") or []
        for alias,(_,source) in scope.selected_sources.items():
            if not isinstance(source,exp.Table):
                pending.append(source)
                continue
            active=[c for c in conditions if c.source.casefold()==source.name.casefold()]
            if not active:
                continue
            terms=list(restrictions)
            for join in joins:
                if (not join.side or (join.side=="LEFT" and join.alias_or_name.casefold()==alias.casefold())):
                    terms.extend(_tests(join.args.get("on")))
            for c in active:
                if not any(isinstance(col,exp.Column) and col.name.casefold()==c.field.casefold()
                        and (col.table.casefold()==alias.casefold() if col.table else len(scope.selected_sources)==1)
                        and isinstance(literal,exp.Literal) and literal.is_string and literal.this==c.value
                        for col,literal in terms):
                    return False
                found.add(c)
    return found==set(conditions)
