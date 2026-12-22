"""Authorized local evidence for catalogue bindings. Never change proposed IDs without review."""
from itertools import permutations,product

from .investigation import _labels, present


def order_by_availability(result,request):
    """Honor explicit usability ranking with full counts after approximate retrieval.

    For one fixed probe column, strictly more covered keys at no higher
    collision count dominates. Keep the learned ordering for trade-offs.
    All candidates are still proposals, never a merge decision.
    """
    import re
    if not re.search(r"(?:按|依据|优先|根据).{0,8}(?:可用性|可用程度|可用率|可关联性)"
                     r"|\b(?:rank|order|sort)\b.{0,30}\b(?:usability|availability|joinability)\b",request,re.I):
        return
    candidates=result["candidates"]
    if len(candidates)<2 or len({c["keys"] for c in candidates})!=1:
        return
    def dominates(a,b):
        return (a["common"]>=b["common"] and a["multiple"]<=b["multiple"] and
                (a["common"]>b["common"] or a["multiple"]<b["multiple"]))
    pending=list(candidates)
    ranked=[]
    while pending:
        top=next(c for c in pending if not any(dominates(a,c) for a in pending))
        ranked.append(top)
        pending.remove(top)
    result["availability_order"]=dict(initial=[[r["source"],r["column"]] for r in candidates],
              reordered=candidates!=ranked,criterion="more_covered_keys_fewer_ambiguous_keys")
    result["candidates"]=ranked


def catalogue_hypothesis(tables,bindings,sources,policy):
    """Test all orderings of two already permitted triplets. Never choose by max overlap.

    Look for complete local identifiers, discriminative labels, repeated
    categories and typed matches in at least two groups. If multiple role
    assignments survive, no suggestion wins. No row, name or code is emitted.
    """
    if not policy.allow_row_tables or len(sources)!=2 or len(set(sources))!=2:
        return
    choices=[]
    for name in sources:
        columns=tuple(bindings.get(name,()))
        if len(columns)!=3 or len(set(columns))!=3:
            return
        data=tables[name]
        pk=tuple(policy.sources[name].primary)
        if len(pk)>1 or not data.records or any(data.fields[c].type!="text" for c in columns):
            return
        rows=[record["data"] for record in data.records]
        counts={key:len({row[key] for row in rows if present(row[key])}) for key in columns}
        options=[]
        for key,label,kind in permutations(columns):
            if ((pk and pk!=(key,)) or counts[key]!=len(rows)
                    or data.fields[label].namespace or data.fields[kind].namespace
                    or not 1<counts[kind]<counts[label]):
                continue
            params=dict(id=key,label=label,type=kind)
            identities=_labels(dict(tables=[dict(records=data.records)],params=params),0,"")
            named={pair for labels in identities.values() for pair in labels}
            if len({v for v,_ in named})>counts[kind]:
                options.append(((key,label,kind),named))
        if not options:
            return
        choices.append(options)
    found=[]
    for (a,left),(b,right) in product(*choices):
        shared=left & right
        groups=len({t for _,t in shared})
        if groups>=2 and len({v for v,_ in shared})>=2:
            found.append(dict(bindings=dict(zip(sources,(a,b),strict=True)),
                              shared_typed_names=len(shared),shared_categories=groups,
                              basis="complete_ids_and_typed_overlap"))
    return found[0] if len(found)==1 else None


def challenge_empty(tables, bindings, sources, policy):
    """Check only the bound, already authorized fields in the same direction.

    Require two independent contradictions: the name looks like an identifier
    while the identifier repeats, and typed name agreement was lost. A second
    decision is still needed. A true disjoint catalogue may validly be empty.
    """
    options = []
    for table in sources:
        key, label, kind = bindings[table]
        data = tables[table]
        rows = [r["data"] for r in data.records]
        if not rows:
            return None
        def typed(a, b):
            t = {"tables": [{"records": data.records}], "params": {"id":a,"label":b,"type":kind}}
            identities = _labels(t, 0, "")
            return set().union(*identities.values()) if identities else set()
        original = typed(key, label)
        primary = tuple(policy.sources[table].primary)
        opts = [((key, label, kind), original)]
        if (data.fields[key].type == "text" and not data.fields[key].namespace
                and (not primary or primary == (label,))
                and all(present(r[label]) and present(r[key]) for r in rows)
                and len({r[key] for r in rows}) < len(rows) == len({r[label] for r in rows})):
            opts.append(((label, key, kind), typed(label, key)))
        options.append(opts)
    if options[0][0][1] & options[1][0][1]:
        # Ambiguous names excluded by the matching policy are NOT an error.
        return None
    choices = []
    for (a, x), (b, y) in product(*options):
        overlap = len(x & y)
        if overlap >= 2:
            choices.append({"bindings":dict(zip(sources, (a,b), strict=True)), "shared_typed_names":overlap})
    if not choices:
        return catalogue_hypothesis(tables,bindings,sources,policy)
    if len(choices)!=1:
        return None
    return choices[0]



def code_locations(request,tables,workspace,aliases,observed):
    """Locate unquoted category codes the user actually supplied, including ambiguous matches.

    Read only selected and authorized projections. Do not emit other labels, row
    counts, examples or values from the data. A match is not a semantic decision.
    """
    import re
    terms={}
    for term in re.finditer(r"(?<![A-Za-z0-9_@.'’\"“])[A-Za-z][A-Za-z0-9_-]{1,31}(?![A-Za-z0-9_@'’\"”])",request):
        terms.setdefault(term.group().casefold(),list(term.span()))
        if len(terms)>=24:
            break
    if not terms:
        return []
    evidence=[]
    for source,table in tables.items():
        alias=aliases[source]
        cfg=workspace.sources[source]
        for key,field in table.fields.items():
            if field.namespace or key in cfg.primary or key not in observed[alias]["columns"] or field.type!="text":
                continue
            if not (re.search(r"(?:^|_)(?:type|category|status|stage|state|kind|flow|direction|action|mode|class)"
                              r"(?:_?(?:code|name|id))?$",key,re.I)
                    or re.search(r"(?:状态|方向|类型|类别|分类|阶段)(?:编码|代码|码)?$",cfg.labels.get(key,"").strip())):
                continue
            known=set()
            for record in table.records:
                value=record["data"].get(key)
                if isinstance(value,str) and 0<len(value)<=64:
                    known.add(value.strip().casefold())
                if len(known)>128:
                    break
            if len(known)>128:
                continue
            for word,span in terms.items():
                if word in known:
                    evidence.append(dict(source=alias,field=key,request_range=span))
            # An incomplete list must not give the appearance of a unique match.
            if len(evidence)>40:
                return []
    return evidence
