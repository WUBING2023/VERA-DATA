"""Choice of grouping for one approved category. No global dictionary writes."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import Field

from ..algorithms.coded_categories import Category
from ..contracts import Contract
from ..store import digest


class GroupingAnswer(Contract):
    representation: Literal["code","display"]
    revision: str = Field(pattern="^[0-9a-f]{64}$")


# Pair fields only when their common category is explicitly named by the request.
# A single 'code', an ICD site and a morphology label cannot form a pair.
_SUFFIX = (
    ("scope",r"编码(?:体系|版本|系统)|代码(?:体系|版本|系统)|code[ _](?:system|version)|coding[ _](?:system|version)"),
    ("code",r"(?:登记|注册|标准)?(?:编码|代码)|(?:registry[ _])?code"),
    ("display",r"(?:显示|展示|登记|标准)?(?:名称|名)|(?:display[ _])?(?:name|label)|display"),
)


def _families(cfg, table):
    from .scoped_codes import components
    pairs = {}
    for field in table.fields:
        label = ((getattr(cfg,"labels",None) or {}).get(field) or field).strip()
        for role, suffix in _SUFFIX:
            matched=re.fullmatch(r"(.{2,36}?)[ _]?(?:"+suffix+r")", label, re.I)
            if matched:
                stem=matched.group(1).strip(" _")
                pairs.setdefault(stem,{}).setdefault(role,[]).append(field)
                break
    for stem, fields in pairs.items():
        if stem and len(fields.get("code",[]))==len(fields.get("display",[]))==1:
            code,display=fields["code"][0],fields["display"][0]
            scopes=set(fields.get("scope",[]))|components(cfg,table,code,display)
            yield stem,code,display,sorted(scopes)


def _request(stem, request):
    word=re.escape(stem).replace("_","[ _]")
    start=r"(?:(?:按(?:照)?|以|依照|根据|每种|各个?)\s*|\b(?:by|per|across)\s+(?:the\s+)?)"
    q=rf"{start}{word}"
    if not re.search(q,request,re.I):
        return False,None
    if re.search(r"(?:不要|别|不再|不应|不|禁止)\s*"+q,request,re.I):
        raise ValueError("category_choice_conflict")
    specified={role for role,ending in _SUFFIX[1:]
               if re.search(q+r"[ _]?(?:"+ending+r")",request,re.I)}
    if len(specified)>1:
        raise ValueError("category_choice_conflict")
    return True,next(iter(specified),None)


def binding(workspace,tables,request,scope,answer=None):
    matches=[]
    for table,data in tables.items():
        for stem,code,display,namespace in _families(workspace.sources[table],data):
            relevant,role=_request(stem,request)
            if relevant:
                matches.append((table,stem,code,display,namespace,role))
    if not matches:
        if answer:
            raise ValueError("category_context_changed")
        return
    if len(matches)!=1:
        raise ValueError("category_choice_conflict")
    table,stem,code,display,namespace,role=matches[0]
    from .scoped_codes import explicit
    segmented=explicit(request,stem,namespace)
    if segmented:
        if role=="display" or answer:
            raise ValueError("category_choice_conflict")
        role="code"
    token=digest(["category-v1",scope,request,matches,
                  {t:getattr(workspace.sources[t],"labels",{}) for t in tables}])
    if answer and (answer.revision!=token or role):
        raise ValueError("category_context_changed")
    return dict(source=table,role=stem,code=code,display=display,scope=namespace,
                **({"by_scope":True} if segmented else {}),
                row_key=list(getattr(workspace.sources[table],"primary",())),
                requested=answer.representation if answer else role,revision=token,
                basis="answer" if answer else "request" if role else "measured")


def pair(choice,aliases):
    return Category(aliases[choice["source"]],choice["code"],choice["display"],tuple(choice["scope"]),
                    tuple(choice["row_key"]))


def requested_headings(choice,request):
    """A literal, ordered pair of a category and a count, in the user's wording."""
    if not choice:
        return
    matches=re.findall(r"(?:只|仅)(?:输出|给出|列出|返回)\s*([\u3400-\u9fff]{2,24})\s*、\s*"
                       r"([\u3400-\u9fff]{1,23}数)\s*(?=[，。；]|$)",request)
    if len(matches)!=1:
        return
    key,count=matches[0]
    if choice["role"].endswith(key) and count!=key:
        return [key,count]


def align_headings(statement,choice,measurement,target):
    """Rename a directly grouped column and a count. Caller must compare every output value."""
    from sqlglot import exp,parse_one
    tree=parse_one(statement,read="duckdb")
    if not isinstance(tree,exp.Select) or len(tree.selects)!=2 or len(measurement["grouped"])!=1:
        return
    key,num=tree.selects
    field=key.unalias()
    if (not isinstance(field,exp.Column) or not isinstance(num.unalias(),exp.Count)
            or field.name.casefold()!=choice[measurement["grouped"][0]].casefold()
            or not tree.args.get("group") or len(tree.args["group"].expressions)!=1):
        return
    for term,name in zip((key,num),target,strict=True):
        if term.alias_or_name==name:
            continue
        if term.alias and any(ref.name.casefold()==term.alias.casefold() and not ref.table
                              for part in ("group","order","having","qualify")
                              if tree.args.get(part) for ref in tree.args[part].find_all(exp.Column)):
            return
    tree.set("expressions",[term.unalias().copy().as_(name,quoted=True)
                             for term,name in zip((key,num),target,strict=True)])
    return tree.sql(dialect="duckdb",comments=False)


def instructions(choice,aliases):
    item=pair(choice,aliases)
    selected=choice["requested"]
    text=(f" Requested grouping dimension in {item.table}: {item.code} is the registry code, "
          f"{item.display} the display name. Use a direct GROUP BY column, no conversions. "
          "Keep the full row key in any intermediate deduplication. Avoid redundant DISTINCT on unique rows. ")
    if choice.get("by_scope"):
        return (text+"For this dimension, project and GROUP BY all these separate columns: "+
                ", ".join((*item.scope,item.code))+". Do not concatenate or coalesce keys, drop unknowns, "
                "or restrict the code dictionary. Apply the user's eligibility filters. Keep the requested "
                "output aliases and order. Do not include the display name.")
    if selected:
        return (text+"This request groups by "+getattr(item,selected)+" only for this dimension. "
                "Do not add the other representation to SELECT or GROUP BY.")
    return text+"Start with the display name. The local verifier checks for different groupings."


def question(choice,check,workspace):
    title=getattr(workspace.sources[choice["source"]],"label",None) or choice["source"]
    stem=choice["role"]
    consequence={
        "code_refines_display":"有些名称对应多个编码。按编码会分开统计，按名称会合并同名记录。",
        "display_refines_code":"有些编码对应多个名称。按编码会合并这些名称，按名称会分开统计。",
        "overlap":"同名记录可能对应不同编码，同一编码也可能有多个名称。两种分法包含的记录不同。",
    }.get(check["relation"],"两种分法会改变记录归属。")
    return dict(source=choice["source"],role=stem,revision=choice["revision"],
        question=f"这次统计的“{stem}”怎么分组？",context=f"数据来自{title}。{consequence}",
        options=["code","display"],
        impact=f"按登记编码分成 {check['codes']} 组，按显示名称分成 {check['displays']} 组。",
        guidance="只用于本次计算。不会修改原始记录、机构标准或数据权限。")
