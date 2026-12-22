"""Falsify an empty inner join hidden by a later aggregation.

Only inspect data in the current authorized workspace. A contained composite
key is a possible route through a third table, never semantic certification.
No samples or key values leave this check. No generated SQL is executed here.
"""
from itertools import permutations
import re

from sqlglot import exp,parse_one
from sqlglot.optimizer.scope import traverse_scope


def _contained(child,parent,pk):
    """Return one unambiguous lossless reference, or none. Keep padded strings intact."""
    if len(pk)!=2 or max(len(child.fields),len(parent.fields))>20:
        return
    def keys(rows,cols):
        return {tuple(r["data"].get(c) for c in cols) for r in rows}
    valid=keys(parent.records,pk)
    if (len(valid)<4 or len(valid)!=len(parent.records)
            or any(any(x is None or x=="" for x in v) for v in valid)):
        return
    parts=[{v[i] for v in valid} for i in range(2)]
    if any(len(part)<2 or len(part)==len(valid) for part in parts):
        return
    choices=[]
    for k,part in zip(pk,parts):
        dst=parent.fields[k]
        possible=[]
        for c,meta in child.fields.items():
            if meta.type!=dst.type or meta.namespace!=dst.namespace:
                continue
            values={r["data"].get(c) for r in child.records}
            if len(values)>1 and values<=part:
                possible.append(c)
        choices.append(possible)
    if not all(choices) or len(choices[0])*len(choices[1])>16:
        return
    answer=None
    for a in choices[0]:
        for b in choices[1]:
            if a==b:continue
            group=keys(child.records,(a,b))
            if len(group)>=4 and group<=valid:
                if answer is not None:return
                answer=dict(fields=[[a,pk[0]],[b,pk[1]]],covered_keys=len(group),
                            reference_keys=len(valid),records=len(child.records))
    return answer


def retained_chain(workspace,tables,aliases,request):
    """Look for a unique detail -> document -> directory path before planning.

    Emit only column names and cardinalities. Dependent detail rows must
    actually repeat and the directory key must be different from the
    document identity. An absence of evidence is never permission to join.
    """
    if (len(tables)!=3 or set(aliases)!=set(tables) or len(set(aliases.values()))!=3
            or sum(len(t.records)*len(t.fields) for t in tables.values())>300000
            or not re.search(r"汇总|核算|合计|总额|净收|实收|合算|\b(?:sum|total|totals|aggregate)\b",request,re.I)
            or re.search(r"直连|直接匹配|仅用|只用|孤立|无关联记录|不应匹配|不得关联|禁止关联|"
                         r"\b(?:unmatched only|orphan|anti[- ]join|disjoint|direct join|never join)\b",request,re.I)):
        return
    # Reject non-unique *graphs*, not just ambiguous pairs in a graph.
    edges={}
    for a,b in permutations(tables,2):
        probe=_contained(tables[a],tables[b],workspace.sources[b].primary)
        if probe:
            edges[a,b]=dict(probe,source=aliases[a],target=aliases[b])
    if len(edges)!=2:
        return
    for detail,master,directory in permutations(tables):
        first=edges.get((detail,master))
        second=edges.get((master,directory))
        if not first or not second:
            continue
        if first["records"]<=first["covered_keys"] or second["records"]<=second["covered_keys"]:
            return
        key={pair[1] for pair in first["fields"]}
        lookup={pair[0] for pair in second["fields"]}
        if len(key & lookup)!=1:
            return
        return {"possibility":[first,second],"meaning_certified":False,
                "without_raw_details":first["reference_keys"]-first["covered_keys"]}


def _direct_equalities(stmt,aliases):
    tree=parse_one(stmt,read="duckdb")
    for scope in traverse_scope(tree):
        if not isinstance(scope.expression,exp.Select):
            continue
        tables={a.casefold():aliases[ref.name.casefold()] for a,(_,ref) in scope.selected_sources.items()
                if isinstance(ref,exp.Table) and ref.name.casefold() in aliases}
        for edge in scope.expression.args.get("joins",[]):
            right=edge.this.alias_or_name.casefold()
            if right not in tables or edge.side or edge.kind not in {"","INNER"}:
                continue
            on=edge.args.get("on")
            if on is None:continue
            for item in on.flatten() if isinstance(on,exp.And) else [on]:
                term=item.unnest()
                if not isinstance(term,exp.EQ):continue
                a,b=term.this,term.expression
                if not isinstance(a,exp.Column) or not isinstance(b,exp.Column):continue
                left,other=a.table.casefold(),b.table.casefold()
                if (left not in tables or other not in tables or right not in (left,other)
                        or tables[left]==tables[other]):continue
                yield tables[left],a.name.casefold(),tables[other],b.name.casefold()


def disconnected(stmt,workspace,tables,aliases,request):
    """Do not equate an empty result with an error.

    Require disjoint *unfiltered source keys*, a complete two-hop alternative
    on both sides, and a rollup. Ignore optional, anti and unmatched queries.
    """
    if (not 3<=len(tables)<=6 or sum(len(t.records)*len(t.fields) for t in tables.values())>300000
            or not re.search(r"\bsum\s*\(",stmt,re.I)
            or re.search(r"查重|对照差异|核查差异|哪些.{0,8}未匹配|查找孤立|无关联记录|不应匹配|"
                         r"\b(?:anti[- ]join|unmatched|orphan|disjoint|direct join)\b",request,re.I)):
        return
    physical={alias.casefold():t for t,alias in aliases.items()}
    if len(physical)!=len(tables):return
    candidates={}
    def contained(a,b):
        if (a,b) not in candidates:
            edge=_contained(tables[a],tables[b],workspace.sources[b].primary)
            if edge:edge.update(source=aliases[a],target=aliases[b])
            candidates[a,b]=edge
        return candidates[a,b]
    def normalized(t,c):
        found=[f for f in tables[t].fields if f.casefold()==c]
        return found[0] if len(found)==1 else None
    for src,raw,dst,other in _direct_equalities(stmt,physical):
        a,b=normalized(src,raw),normalized(dst,other)
        if not a or not b:continue
        fa,fb=tables[src].fields[a],tables[dst].fields[b]
        # DuckDB can coerce different types. Do not infer disjointness then.
        if fa.type!=fb.type or fa.type not in {"integer","text"}:continue
        if fa.namespace or fb.namespace:continue
        def values(t,c):
            return {v for r in tables[t].records if (v:=r["data"].get(c)) is not None}
        left,right=values(src,a),values(dst,b)
        if "" in left or "" in right or min(len(left),len(right))<2 or not left.isdisjoint(right):continue
        paths=[]
        for lo,hi in permutations((src,dst)):
            for mid in sorted(set(tables)-{lo,hi}):
                if contained(lo,mid) and contained(mid,hi):
                    paths.append([contained(lo,mid),contained(mid,hi)])
        if len(paths)!=1:continue
        return dict(check="disconnected_measure",rejected_equality=[[aliases[src],a],[aliases[dst],b]],
                    distinct_counts=[len(left),len(right)],raw_common_values=0,
                    technical_possibility=paths[0],meaning_certified=False)


def interval_leak(stmt,tables,aliases,request,read):
    """Count assignments to another partition before an outer anti-filter.

    Limited to a single direct interval join, local numbering explicitly
    mentioned by the user, and one unambiguous shared domain. This is a
    challenge, never authority to add a join or make a business decision.
    """
    if (not re.search(r"跨[^。；，\s]{1,12}(?:重号|重复使用|重复编号)|(?:编号|单号|号码).{0,10}只在.{0,10}内"
                      r"|\b(?:codes?|ids?|numbers?)\b.{0,25}\b(?:reused|unique only within|local to)\b",
                      request,re.I)
            or re.search(r"不区分|无论哪个|跨区通用|忽略.{0,8}(?:分区|范围|位置)|\bregardless of\b",request,re.I)
            or not re.search(r"[<>]",stmt)):
        return
    physical={v.casefold():t for t,v in aliases.items()}
    if len(physical)!=len(tables):return
    for scope in traverse_scope(parse_one(stmt,read="duckdb")):
        q=scope.expression
        if not isinstance(q,exp.Select) or len(q.args.get("joins",[]))!=1:
            continue
        edge=q.args["joins"][0]
        on=edge.args.get("on")
        if not isinstance(on,exp.And) or not q.args.get("from_"):continue
        lr=[q.args["from_"].this,edge.this]
        raw={a.casefold():physical[ref.name.casefold()] for a,(_,ref) in scope.selected_sources.items()
             if isinstance(ref,exp.Table) and ref.name.casefold() in physical}
        if len(raw)!=2 or len(set(raw.values()))!=2:continue
        x,y=(t.alias_or_name.casefold() for t in lr)
        if x not in raw or y not in raw:continue
        eq=[]
        bounds=[]
        blocked=False
        for expr in on.flatten():
            term=expr.unnest()
            if (not isinstance(term,(exp.EQ,exp.LT,exp.GT,exp.GTE,exp.LTE)) or
                    not all(isinstance(c,exp.Column) for c in (term.this,term.expression)) or
                    {term.this.table.casefold(),term.expression.table.casefold()}!={x,y}):
                blocked=True
                break
            lhs,rhs=term.this,term.expression
            if lhs.table.casefold()!=x:lhs,rhs=rhs,lhs
            (eq if isinstance(term,exp.EQ) else bounds).append((lhs.name.casefold(),rhs.name.casefold()))
        if blocked or len(eq)!=1 or len(bounds)!=2:continue
        if not any(bounds[0][i]==bounds[1][i] for i in [0,1]):continue
        def candidates(source,pos):
            t=tables[raw[source]]
            if len(t.fields)>20:return {}
            by_id={c.casefold():c for c in t.fields}
            identifier=by_id.get(eq[0][pos])
            if not identifier:return {}
            skip={k[pos] for k in eq+bounds}
            options={}
            for c,field in t.fields.items():
                if c.casefold() in skip or field.namespace or field.type not in ("text","integer"):continue
                domain={r["data"][c] for r in t.records}
                if (None in domain or "" in domain or not 2<=len(domain)<=128
                        or len(domain)==len(t.records)):continue
                # The identifier actually repeats under different owners.
                pairs={(r["data"][c],r["data"][identifier]) for r in t.records
                       if r["data"][identifier] not in (None,"")}
                if len(pairs)>len({k for _,k in pairs}):
                    options[c]=(field.type,domain)
            return options
        left,right=candidates(x,0),candidates(y,1)
        matches=[(a,b) for a in left for b in right if left[a]==right[b]]
        if len(matches)!=1:continue
        a,b=matches[0]
        if q.args.get("where") and any(col.name.casefold() in {a.casefold(),b.casefold()}
                                      for col in q.args["where"].find_all(exp.Column)):
            continue
        probe=exp.select("COUNT(*) AS crossed").from_(lr[0].copy()).join(lr[1].copy(),on=on.copy())
        probe=probe.where(exp.NEQ(this=exp.column(a,table=x,quoted=True),
                                  expression=exp.column(b,table=y,quoted=True)))
        count=read(probe.sql(dialect="duckdb",comments=False))
        if count:
            return dict(check="cross_partition_interval",cross_scope_pairs=count,
                        possible_scope=[[aliases[raw[x]],a],[aliases[raw[y]],b]],
                        different_scopes=len(left[a][1]),meaning_certified=False)
