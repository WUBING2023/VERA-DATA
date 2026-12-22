"""Check the caller's categorical conditions against authorized physical columns.

An outer join can still return every group when a filter wiped out all the
details. Only challenge a *direct equality* when the authorized field's
registered qualifier plus a unique value occurs verbatim in the request,
the whole phrase does not occur in that field, and the user did not ask
for a literal comparison. Never manufacture a mapping or return a sample.
"""
import re

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope


ADVICE = ("An equality filter would remove all rows from a detail source. "
          "The full phrase contains the registered field qualifier. The shorter text "
          "in the request occurs in that field, but is NOT an approved definition. "
          "Recheck the exact field and category. Keep all other filters and the requested "
          "population. If uncertain abstain; do not remove the condition or guess a code.")

SIGN_ADVICE = ("Two signed branches do not use the directions the user explicitly requested. "
               "Both requested terms occur in the same authorized field. Check the positive and "
               "negative branches and use their exact terms. Do not drop the measure, invent "
               "codes, or alter unrelated predicates. Abstain if there is still ambiguity.")

_PAIR = re.compile(
    r"(?:^|[。！？，、,;；：:\n])\s*([\u3400-\u9fffA-Za-z0-9_]{1,16}?)\s*([加减])"
    r"\s*[、，,；;]\s*([\u3400-\u9fffA-Za-z0-9_]{1,16}?)\s*([加减])(?=\s*([。，、,；;！!？?\n]|$))")


def signed_terms(request, tables, workspace, aliases, observed):
    """Bind one explicit 'X加、Y减' clause by exact whole values. Store offsets only."""
    matches=list(_PAIR.finditer(request))
    if len(matches)!=1 or re.search(r"原始值|原值|原样|逐字|字面|假如|例如|取消|不要|除外|而非|并非|不再",request):
        return []
    m=matches[0]
    if m[1]==m[3] or m[2]==m[4]:
        return []
    pos,neg=(1,3) if m[2]=="加" else (3,1)
    hits=[]
    for table,src in tables.items():
        cfg=workspace.sources[table]
        name=aliases[table]
        for col,label in (getattr(cfg,"labels",{}) or {}).items():
            if (not re.search(r"方向|收支|类别|类型|流向|收付|性质",label) or
                    col not in observed[name]["columns"] or col not in src.fields or
                    col in cfg.primary or src.fields[col].namespace or src.fields[col].type!="text"):
                continue
            seen=set()
            for row in src.records:
                value=row["data"].get(col)
                if value is None:
                    continue
                if not isinstance(value,str) or len(value)>48:
                    break
                seen.add(value)
                if len(seen)>64:
                    break
            else:
                if {m[pos],m[neg]}<=seen:
                    hits.append(dict(source=name,field=col,positive=list(m.span(pos)),negative=list(m.span(neg))))
    return hits if len(hits)==1 else []


def sign_evidence(request,pair):
    return dict(source=pair["source"],field=pair["field"],
                positive=request[slice(*pair["positive"])],negative=request[slice(*pair["negative"])])


def _signed_conflict(node,origin,evidence):
    """Only a two-branch signed sum of the same physical amount with direct category tests."""
    field=(evidence["source"].casefold(),evidence["field"].casefold())
    for case in node.find_all(exp.Case):
        if case.find_ancestor(exp.Select) is not node or not isinstance(case.parent,exp.Sum):
            continue
        branches=case.args.get("ifs",[])
        default=case.args.get("default")
        if len(branches)!=2 or (default is not None and not isinstance(default,exp.Null)
                and not (isinstance(default,exp.Literal) and default.is_number and default.this=="0")):
            continue
        roles={}
        measures=set()
        for branch in branches:
            test=branch.this.unnest()
            if case.this is not None:
                col,literal=case.this,test
            elif isinstance(test,exp.EQ):
                col,literal=test.this,test.expression
                if isinstance(col,exp.Literal):
                    col,literal=literal,col
            else:
                break
            if origin(col)!=field or not isinstance(literal,exp.Literal) or not literal.is_string:
                break
            value=branch.args["true"].unnest()
            role="negative" if isinstance(value,exp.Neg) else "positive"
            amount=origin(value.this.unnest() if role=="negative" else value)
            if not amount or amount[0]!=field[0]:
                break
            measures.add(amount)
            roles[role]=literal.this
        if len(roles)==2 and len(measures)==1 and any(v!=evidence[k] for k,v in roles.items()):
            return dict(check="signed_categories",**evidence)


def category_terms(request, tables, workspace, aliases, observed):
    """Offsets only. Reject ambiguous tokens, explicit literals and non-categorical data."""
    if re.search(r"字面|原样|原值|原始值|原文|原码|精确|恰好|完全相同|等于|逐字|实际存|"
                 r"枚举|核对编码|是否存在|有没有|从未出现|(?:raw|literal|exact|verbatim)\b",request,re.I):
        return []
    hints=[]
    for t,src in tables.items():
        cfg=workspace.sources[t]
        alias=aliases[t]
        for c,description in (getattr(cfg,"labels",{}) or {}).items():
            label=re.fullmatch(r"([\u3400-\u9fff]{2,8}?)(?:状态|结果|方向|阶段|类型|类别)(?:编码|代码|码)?",
                               description.strip())
            if (not label or label[1] not in request or c not in observed[alias]["columns"]
                    or c not in src.fields or c in cfg.primary or src.fields[c].namespace
                    or src.fields[c].type!="text"):
                continue
            prefix=label[1]
            pool=set()
            for row in src.records:
                value=row["data"].get(c)
                if value is None:continue
                if not isinstance(value,str) or len(value)>48 or len(pool)>64:
                    pool.clear()
                    break
                pool.add(value)
            if not 2<=len(pool)<=64:
                continue
            for match in re.finditer(re.escape(prefix),request):
                start,pivot=match.span()
                if re.search(r"""['"‘“「『\x60=]|(?:不|未|没|非|别|禁止|排除|剔除|忽略|不是|不含|不算|取消|不要)$""",
                             request[max(0,start-3):start]):
                    continue
                choices=[v for v in pool if re.fullmatch(r"[\u3400-\u9fff]{2,12}",v) and
                         request.startswith(v,pivot)]
                if len(choices)!=1:continue
                stop=pivot+len(choices[0])
                if (any(v.strip() and request.startswith(v.strip(),start) and len(v.strip())>=stop-start
                        for v in pool)
                        or re.match(r"""['"’”」』\x60]|(?:与否|率|码|类|编码|标记|代码|状态值)""",request[stop:])):
                    continue
                hints.append(dict(source=alias,field=c,phrase=[start,stop],term=[pivot,stop]))
                if len(hints)>12:return []
    return hints


def metadata(request,hints):
    # Only re-use text already provided by the caller.
    return [dict(source=h["source"],field=h["field"],phrase=request[slice(*h["phrase"])],
                 observed_part=request[slice(*h["term"])]) for h in hints]


def contradiction(stmt,request,hints,observed,*,signed=(),required=()):
    if not hints and not signed and not required:return
    missing={(r["source"].casefold(),r["field"].casefold(),r["literal"]) for r in required}
    keys={(entry["source"].casefold(),entry["field"].casefold(),request[slice(*entry["phrase"])]):entry
          for entry in hints}
    sources={t.casefold():{c.casefold():(t.casefold(),c.casefold()) for c in meta["columns"]}
             for t,meta in observed.items()}
    projected={}
    for scope in traverse_scope(parse_one(stmt,read="duckdb")):
        node=scope.expression
        if not isinstance(node,exp.Select):continue
        inputs={a.casefold():(sources.get(t.name.casefold(),{}) if isinstance(t,exp.Table)
                              else projected.get(id(t),{})) for a,(_,t) in scope.selected_sources.items()}
        def origin(col):
            if not isinstance(col,exp.Column):return
            k=col.name.casefold()
            found=[cols[k] for a,cols in inputs.items() if k in cols and
                   (not col.table or col.table.casefold()==a)]
            return found[0] if len(found)==1 else None
        if signed:
            problem=_signed_conflict(node,origin,sign_evidence(request,signed[0]))
            if problem:return problem
        for test in node.find_all(exp.EQ):
            if test.find_ancestor(exp.Select) is not node:continue
            parent=test.parent
            while isinstance(parent,(exp.And,exp.Paren)):parent=parent.parent
            if not isinstance(parent,(exp.Join,exp.Where,exp.If)):continue
            for col,literal in ((test.this,test.expression),(test.expression,test.this)):
                identity=origin(col)
                if not identity or not isinstance(literal,exp.Literal) or not literal.is_string:continue
                if missing and isinstance(parent,(exp.Join,exp.Where)):
                    missing.discard((*identity,literal.this))
                hint=keys.get((*identity,literal.this))
                if hint:
                    return dict(check="category_qualifier",**metadata(request,[hint])[0],
                                matched_full_phrase=False,meaning_certified=False)
        exported={}
        for i,term in enumerate(node.selects):
            identity=origin(term.unalias())
            name=scope.outer_columns[i] if i<len(scope.outer_columns) else term.alias_or_name
            if identity and name:exported[name.casefold()]=identity
        projected[id(scope)]=exported
    if missing:
        return dict(check="paired_events",problem="missing_exact_condition",
                    fields=[list(k[:2]) for k in sorted(missing)])
