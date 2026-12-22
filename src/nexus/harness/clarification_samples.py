"""Optional, least-column source evidence for a pending workspace decision.

These are projected values from the same snapshot. No file paths, physical
row IDs, unapproved adjacent cells, raw examples in model input or audit.
"""
from .output_scope import _summary_only
from .category_roles import _families
from ..store import digest


def _dates(data,question,limit):
    start,end=question["window"]
    columns=question["options"]
    if len(columns)!=2:
        return
    options=[]
    for index,record in enumerate(data.records):
        pair=[record["data"].get(field) for field in columns]
        if not all(pair) or pair[0]==pair[1]:
            continue
        if len({start<=value<end for value in pair})==1:
            continue
        if any(row==pair for _,row in options):
            continue
        options.append((index,pair))
        if len(options)==limit:
            break
    return options


def _collision(data,columns,scopes):
    """A real pair with equal code and different label, or vice versa."""
    code,display=columns
    first={}
    for index,record in enumerate(data.records):
        item=record["data"]
        pair=[item.get(code),item.get(display)]
        scope=tuple(item.get(x) for x in scopes)
        if any(x is None or not str(x).strip() or len(str(x))>80 for x in pair+list(scope)):
            continue
        for i,entry in enumerate(pair):
            key=(scope,i,str(entry))
            previous=first.setdefault(key,(index,pair))
            if previous[1]!=pair and str(previous[1][1-i])!=str(pair[1-i]):
                return [previous,(index,pair)]


def examples(mounted,result,tables,request):
    allowed=mounted.spec.clarification_fields
    limit=min(3,mounted.spec.preview_rows)
    if not allowed or not limit or _summary_only(request) or result.status!="review":
        return
    plan=result.planning
    pending=plan.get("clarification",{})
    source=pending.get("source")
    if source not in allowed or source not in plan.get("snapshots",{}) or source not in tables:
        return
    if any(x["source"]==source for x in plan.get("rules",[])):
        return
    info=mounted.workspace.sources[source]
    data=tables[source]
    if result.reason=="calendar_definition_needed":
        fields=pending["options"]
        if not set(fields)<=set(allowed[source]):
            return
        matches=_dates(data,pending,limit)
    elif result.reason=="category_definition_needed" and limit>=2:
        families=[pair for pair in _families(info,data) if pair[0]==pending["role"]]
        if len(families)!=1:
            return
        _,code,display,scopes=families[0]
        fields=[code,display]
        if not set(fields)<=set(allowed[source]):
            return
        matches=_collision(data,fields,scopes)
    else:
        return
    if not matches:
        return
    snapshot=plan["snapshots"][source]
    if digest(data.model_dump(mode="json"))!=snapshot:
        return
    return dict(source=info.label or source,columns=[info.labels.get(f) or f for f in fields],
                rows=[[str(x) for x in pair] for _,pair in matches],snapshot=snapshot,
                kind="authorized_snapshot",scope="before_request_filters")
