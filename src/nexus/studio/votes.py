"""Independently check exact votes and retain only authorized preview lineage."""
from __future__ import annotations

from collections import Counter,defaultdict

from ..algorithms.sql_checks import require
from ..harness.workspace_web import _cell
from ..store import canonical


def evidence(tables,plan,value,limit):
    """Rebuild declared groups without using the solver's partition or row order.

    The preview carries the complete registered identifier for each displayed
    result plus supporting aliases, never the other fields of a source row.
    """
    keys=plan["vote_identity"]
    measures={out:dict(pair) for out,pair in plan["vote_measures"].items()}
    require(0<=limit<=20 and keys and measures,"missing_vote")
    index=defaultdict(list)
    data={}
    keyed={}
    layouts=set()
    for table,fields in keys.items():
        view=tables[table]
        by_role={view.fields[c].namespace:c for c in fields}
        require(None not in by_role and len(by_role)==len(fields),"invalid_scope")
        layouts.add(tuple(sorted((name,view.fields[col].type) for name,col in by_role.items())))
        for pos,entry in enumerate(view.records,1):
            ref=table,pos
            row=data[ref]=entry["data"]
            if all(row[k] is not None and str(row[k]).strip() for k in fields):
                key=tuple(sorted((space,str(row[col])) for space,col in by_role.items()))
                keyed[ref]=key
                index[key].append(ref)
    require(len(layouts)==1,"inconsistent_vote_keys")

    duplicate={key for key,refs in index.items() if len({t for t,_ in refs})<len(refs)}
    require(len(duplicate)==len(value["collisions"]),"mismatched_collisions")
    require({frozenset(index[key]) for key in duplicate}==
            {frozenset(map(tuple,refs)) for refs in value["collisions"]},"mismatched_collisions")

    preview=[]
    seen=set()
    conflicts=undecided=combined=0
    for i,group in enumerate(value["entities"]):
        members=[tuple(ref) for ref in group["members"]]
        require(members and len(set(members))==len(members) and not seen.intersection(members),"repeated_vote")
        seen.update(members)
        key=keyed.get(members[0])
        separate=key is None or key in duplicate
        require(len(members)==1 if separate else set(index[key])==set(members),"mismatched_group")
        combined+=int(len(members)>1)
        require(set(group["fields"])==set(measures),"missing_vote")
        trace={}
        for title,columns in measures.items():
            claim=group["fields"][title]
            ballots={}
            for ref in members:
                field=columns[ref[0]]
                raw=data[ref][field]
                if raw is not None and str(raw).strip():
                    ballots[ref]=canonical(raw)
            present=Counter(ballots.values())
            winner=next((v for v,n in present.items() if n*2>len(ballots)),None)
            if winner is None:
                require(claim["value"] is None,"false_consensus")
                undecided+=1
            else:
                require(winner==canonical(claim["value"]),"wrong_winner")
            refs=Counter((canonical(c["value"]),t,n,column)
                         for c in claim["evidence"] for t,n,column in c["sources"])
            require(refs==Counter((val,t,n,columns[t]) for (t,n),val in ballots.items()),"wrong_evidence")
            require(claim["conflict"]==(len(present)>1),"wrong_conflict")
            conflicts+=int(len(present)>1)
            if i<limit:
                trace[title]=dict(support=sorted(t for (t,_),val in ballots.items() if val==winner),
                                  dissent=sorted(t for (t,_),val in ballots.items() if val!=winner and winner is not None),
                                  participating=sorted(t for t,_ in ballots),
                                  decided=winner is not None)
        if i<limit:
            state=("incomplete" if not key else "collision" if key in duplicate else
                   "single_source" if len(members)==1 else "combined")
            preview.append(dict(state=state,key={k:_cell(v) for k,v in key or ()},
                                sources=sorted(t for t,_ in members),measures=trace))
    require(seen==set(data) and conflicts==value["conflicts"] and combined==value["merged"],"uncovered_rows")
    return dict(source_rows=len(data),entities=len(value["entities"]),conflicts=conflicts,unresolved=undecided,
                collision_groups=len(duplicate),fields=measures,method="strict_majority_of_present_values"),preview
