"""No model, no judge, no new answers. Verify selected actions against sealed answers.

An evidence trace can end with an audit of a previous action. It cannot
be certified by looking for a successful SQL action only on the last turn.
The original reader retained query and shape but not a result hash. For
that format, reconstruct its in-memory views and execute the selected
statement on the authorized, pinned snapshot before building a review pack.
"""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from . import Job, require


def selection(trace):
    prep=trace.get("source_preparation")
    fields={"library","views","edges","exclusions","observed_catalog","engine"}
    require(isinstance(prep,dict) and fields<=prep.keys()<=fields|{"alias_evidence"}
            and prep["engine"]=="analyst.plan_and_read" and prep["observed_catalog"],
            "Missing evidence catalogue")
    steps=trace["steps"]
    selected=[i for i,step in enumerate(steps) if step.get("selected")]
    require(len(selected)==int(bool(trace["answer"])),"Inconsistent selection count")
    if not selected:
        return None
    i,=selected
    step=steps[i]
    require(set(step["action"])=={"sql"} and isinstance(step["action"]["sql"],str)
            and step["finish"]=="stop" and step["shape"].get("status")=="ok"
            and step["proof"].get("sql") and step["proof"].get("rows",0)>0
            and not any(s["shape"].get("status") in ("ok","abstained") for s in steps[i+1:]),
            "Selection must be the last accepted execution, never an abandoned answer")
    return i


def _project(job,db,domain,hints):
    from .investigate import evidence_catalog
    _,meta=evidence_catalog(db,hints)
    return json.loads(json.dumps(meta,allow_nan=False))


def check_selected(reader,step,answer):
    rendered,proof=reader.select(step["action"]["sql"])
    require(rendered==answer and proof["shape"]["status"]=="ok"
            and proof["sql"]==step["proof"]["sql"]
            and proof.get("category_check")==step["proof"].get("category_check")
            and proof["rows"]==step["proof"]["rows"]
            and proof["columns"]==step["proof"]["columns"],"Selected SQL did not reproduce its sealed result")
    return sha256(rendered.encode()).hexdigest()


def confirm(traces,assets,scratch):
    from .dab_native import supplies,source,Read
    from .investigate import inputs
    from ..algorithms import lookup
    require(assets is not None,"Use --assets to re-execute the evidence selections")
    for mod in ("numexpr","bottleneck"):
        sys.modules.setdefault(mod,None)
    spec=lookup("investigate")
    job=Job(spec,(Path(assets)/spec.project).resolve(strict=True),Path(scratch),None,"evidence",False,0)
    by_domain=defaultdict(list)
    for t in traces:
        by_domain[t["dataset"]].append(t)
    stores=supplies(job,by_domain)
    counts={}
    for name,items in by_domain.items():
        require(all(x["source_digests"]==stores[name]["snapshot"] for x in items),"Changed input stores")
        chosen=[x for x in items if x["answer"]]
        counts[name]=len(chosen)
        if not chosen:
            continue
        # No state is used for planning or selection. This verification phase
        # reuses a read-only database per domain; each SQL is executed anew.
        _,hints=inputs(job,name,int(chosen[0]["query"]))
        with source(job,stores[name]) as db:
            evidence=_project(job,db,name,hints)
            for t in chosen:
                question,_=inputs(job,name,int(t["query"]))
                reader=Read(db,question=question)
                require(t["preparation"]==evidence,"Source observations differ for "+name)
                selected=t["steps"][t["selected_index"]]
                try:
                    t["verified_answer_sha256"]=check_selected(reader,selected,t["answer"])
                except Exception as error:
                    raise ValueError(f"Could not verify {name}/{t['query']} run {t['run']}: {type(error).__name__}") from None
    return counts
