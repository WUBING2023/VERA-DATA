"""Preserve the identities of codes from multiple dictionaries or versions.

A registered label may cover the code and display while the source also
supplies sibling system/version columns. A bare symbol cannot silently
erase those dimensions. This is a flat-column check, not terminology lookup.
"""
import re
from collections import Counter

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from ..algorithms.coded_categories import _qualified
from .distinct_rollups import _origin


def components(config,data,code,display):
    """Read only granted aliases/headers. Require the code AND display to have the same stem."""
    fields=set(data.fields)
    headers=getattr(config,"headers",{})
    result=set()
    for physical in (False,True):
        def name(field):
            value=headers.get(field,field) if physical else field
            return re.sub(r"[ ._\-]+","_",value.strip()).casefold()
        match=re.fullmatch(r"(.+?)_(?:(?:registry|coding)_)?code",name(code))
        if not match:
            continue
        prefix=match[1]
        if not re.fullmatch(re.escape(prefix)+r"_(?:coding_)?(?:name|label|display|display_name)",name(display)):
            continue
        for field in fields-{code,display}:
            if re.fullmatch(re.escape(prefix)+r"_(?:(?:coding|code)_)?(?:system|version)",name(field)):
                result.add(field)
    return result


def explicit(request,role,scope):
    if not scope or re.search(r"忽略|不按|不要|不区分|合并所有|无论|跨版本合并|\b(?:ignore|without)\b",request,re.I):
        return False
    stem=re.escape(role).replace("_","[ _]")
    lists=re.findall(r"(?:按|以|根据)\s*"+stem+r"([^。；\n]{1,44}?)(?:统计|汇总|分组)",request)
    for part in lists:
        pieces=re.split(r"[、，,和及与+]",part)
        if (2<=len(pieces)<=4 and
                any(re.search(r"编码体系|编码系统|代码体系|代码系统|字典|版本|版次",p) for p in pieces)
                and any(re.fullmatch(r"\s*(?:登记|注册|标准)?(?:编码|代码)(?:分别|共同|联合|组合|一起)?\s*",p)
                        for p in pieces)):
            return True
    return bool(re.search(r"\b(?:group by|grouped by|by)\s+(?:the\s+)?"+stem+
                           r"[ _](?:coding[ _]|code[ _])?(?:system|version)[ ,]+"
                           r"(?:(?:version|system)[, ]+)?(?:and\s+)?code\b",request,re.I))


def silently_restricted(request,sql,catalog,item):
    """An agent cannot remove a dictionary or missing version to make a key look valid."""
    if not item.scope:
        return False
    tree=_qualified(sql,catalog)
    origins={(item.table.casefold(),name.casefold()) for name in item.scope}
    for scope in traverse_scope(tree):
        query=scope.expression
        for clause in ("where","having","qualify"):
            condition=query.args.get(clause)
            if not condition:
                continue
            for col in condition.find_all(exp.Column):
                if col.find_ancestor(exp.Select) is not query or _origin(scope,col) not in origins:
                    continue
                op=col.parent
                if isinstance(op,exp.EQ) and not op.find_ancestor(exp.Not):
                    literal=op.expression if op.this is col else op.this
                    if isinstance(literal,exp.Literal):
                        name=re.escape(col.name)
                        value=re.escape(str(literal.this))
                        key=rf"(?:编码体系|编码系统|代码体系|代码系统|字典|版本|版次|\b(?:system|version)|\b{name})"
                        if re.search(key+rf"""\s*(?:为|是|=|is)?\s*['"“”]?\s*{value}(?![a-zA-Z0-9_.-])""",
                                     request,re.I):
                            continue
                return True
    return False


def validate(sql,catalog,item,check,returned):
    """Prove the returned scopes and code are exactly the grouped source columns.

    Deliberately limited to a single grouped result with no ranked slice,
    post-aggregate filter or arbitrary identifier projection.
    """
    if check["missing_codes"]:
        return "category_code_incomplete"
    if check["grouped"]!=["code"] or check["branches"]!=1:
        return "category_unverified"
    tree=_qualified(sql,catalog)
    group=tree.args.get("group")
    if (not group or tree.find(exp.Window,exp.SetOperation,exp.Limit,exp.Offset,exp.Having,exp.Qualify)
            or tree.args.get("distinct") or any(k!="expressions" and v for k,v in group.args.items())):
        return "category_unverified"
    scopes=list(traverse_scope(tree))
    origin=item.table.casefold()
    keys={(origin,name.casefold()) for name in (*item.scope,item.code)}
    scoped=keys-{(origin,item.code.casefold())}
    outer=scopes[-1]
    by=[_origin(outer,t) for t in group.expressions]
    if Counter(by)!=Counter(keys):
        return "category_unverified"
    selected={}
    for i,column in enumerate(tree.selects):
        expr=column.unalias()
        key=_origin(outer,expr)
        if key in keys:
            if key in selected:
                return "category_unverified"
            selected[key]=i
        elif not expr.find(exp.AggFunc) and not isinstance(expr,exp.AggFunc):
            return "category_unverified"
    if set(selected)!=keys:
        return "category_unverified"
    if any(any(row[selected[key]] is None or str(row[selected[key]]).strip().lower() in {
                "", "unknown","n/a","na","null","not reported","not applicable","not available",
                "[unknown]","[not reported]","[not applicable]","[not available]"} for key in scoped)
           for row in returned):
        return "category_code_incomplete"
    check["grouped_with_scope"]=list(item.scope)
    return None
