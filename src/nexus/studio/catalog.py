"""Describe projected snapshots. No filesystem paths, secrets or row values in a map."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ..algorithms.sql_checks import require
from ..harness.databases import load_tables
from ..harness.local import LocalWorkspace
from ..harness.workspace_web import Mounted, Registration, _revision
from ..store import digest

def open_local(config: Path, preview=0, title="本地数据"):
    """Explicit launch-time grant for a single system user; never accepts paths from a client."""
    config=Path(config).resolve(strict=True)
    require(config.is_file() and config.suffix.lower()==".json" and config.stat().st_size<=262144,
            "invalid_workspace")
    raw=config.read_text("utf-8-sig")
    workspace=LocalWorkspace.model_validate_json(raw)
    require(not preview or workspace.allow_row_tables,"row_table_denied")
    reg=Registration(id="local",config=config.name,title=title,owner="local",
                     purpose=workspace.purpose or "planning",organization=workspace.organization or "local",
                     preview_rows=preview)
    rev=_revision(reg,config)
    require(raw==config.read_text("utf-8-sig") and rev==digest([reg.model_dump(mode="json",exclude={"clarification_fields"}),raw]),
            "registration_changed")
    return Mounted(reg,config,workspace,rev)


def policy_key(slot):
    """Ignore audit writes and pending proposals. A changed approval invalidates a plan."""
    if not slot.workspace.rulebook:
        return None
    from ..harness.rulebook import _db
    with _db(slot.workspace,slot.file.parent) as db:
        return digest([] if db is None else db.execute(
            "SELECT id,scope,policy,source,field,snapshot,kind,reviewer FROM decisions "
            "WHERE reviewer IS NOT NULL ORDER BY id").fetchall())


def fingerprint(slot,hashes):
    require(slot.revision==_revision(slot.spec,slot.file),"registration_changed")
    return digest([slot.revision,hashes,policy_key(slot)])


def read_snapshot(slot):
    require(slot.revision==_revision(slot.spec,slot.file),"registration_changed")
    tables=load_tables(slot.workspace,slot.file.parent)
    hashes={k:digest(v.model_dump(mode="json")) for k,v in tables.items()}
    return tables,hashes,fingerprint(slot,hashes)


def _index(table, keys):
    # No conversion of "007" to 7 or whitespace folding. Incomplete compound
    # identifiers can never be a witness for a complete many-to-one edge.
    return [tuple(row["data"][c] for c in keys) for row in table.records]


@dataclass(frozen=True)
class Link:
    child: str
    parent: str
    left: tuple
    right: tuple
    matched: int
    total: int
    unique: bool
    compatible: bool
    many: bool=False

    @property
    def usable(self):
        return self.unique and self.compatible and self.matched==self.total>0

    def public(self, disclose=True):
        info=dict(child=self.child,parent=self.parent,left=list(self.left),right=list(self.right),
                  state="verified" if self.usable else "incomplete" if self.compatible else "type_conflict")
        if disclose:
            info.update(matched=self.matched,total=self.total,unique=self.unique)
            if self.usable:
                info["cardinality"]="1:N" if self.many else "1:1"
        else:
            info["state"]="declared"
        return info


def links(workspace,tables):
    """Connect matching declared namespaces to an entire, unique parent key."""
    found=[]
    for parent,spec in workspace.sources.items():
        if not spec.primary or parent not in tables:
            continue
        names=[spec.columns[field] for field in spec.primary]
        if not all(names) or len(set(names))!=len(names):
            continue
        refs=set(_index(tables[parent],spec.primary))
        unique=len(refs)==len(tables[parent].records) and all(
            all(value is not None and str(value).strip() for value in row) for row in refs)
        for child,detail in workspace.sources.items():
            if child==parent or child not in tables:
                continue
            counts=Counter(detail.columns.values())
            if any(counts[name]!=1 for name in names):
                continue
            by_scope={scope:alias for alias,scope in detail.columns.items() if scope}
            fields=tuple(by_scope[name] for name in names)
            # A lookup whose inverse is equally well declared is not evidence
            # for a hierarchy. The two directions are allowed independently.
            compatible=all(tables[parent].fields[r].type==tables[child].fields[l].type
                           for l,r in zip(fields,spec.primary,strict=True))
            candidate=_index(tables[child],fields) if compatible else []
            matches=sum(k in refs for k in candidate)
            found.append(Link(child,parent,fields,spec.primary,matches,len(tables[child].records),unique,compatible,
                              len(set(candidate))<len(candidate)))
    return found


def _identity(base,path):
    """Symbolic, not sampled, identity of each primary-key component.

    Walking to a parent and then reusing one of its key columns preserves
    the original value. A *non-key* attribute is instead a lookup tied to
    the table, the whole input tuple and that attribute. Two routes that
    only happen to agree in today's rows must stay distinct.
    """
    origin=base
    key=None
    carried={}
    for link in path:
        if not link.usable or link.child!=origin:
            raise ValueError("relationship_incomplete")
        terms=tuple(carried.get(k,("field",origin,k) if key is None else
                                ("lookup",origin,key,k)) for k in link.left)
        carried=dict(zip(link.right,terms,strict=True))
        origin=link.parent
        key=tuple(sorted(carried.items()))
    return origin,key


def route(edges, base, targets, *, evidence=None):
    """Allow alternative paths only if every usable one proves the same key."""
    result=[]
    for target in dict.fromkeys(targets):
        if target==base:
            continue
        paths=[]
        def walk(node,visited,path):
            require(len(paths)<256,"ambiguous_path")
            if node==target:
                paths.append(path)
                return
            for edge in edges:
                if edge.child==node and edge.parent not in visited:
                    walk(edge.parent,visited|{edge.parent},path+[edge])
        walk(base,{base},[])
        require(paths,"missing_path")
        identities={_identity(base,p) for p in paths}
        require(len(identities)==1,"ambiguous_path")
        chosen=min(paths,key=lambda p:(len(p),tuple(e.parent for e in p)))
        if evidence is not None and len(paths)>1:
            evidence.append(dict(base=base,target=target,alternatives=len(paths),
                                 path=[base]+[e.parent for e in chosen],
                                 basis="identical_complete_key_lineage"))
        for link in chosen:
            if link not in result:
                result.append(link)
    return result


def _kind(spec):
    if spec.service:
        return "PostgreSQL"
    if spec.table:
        return "SQLite"
    ext=(spec.file or "").lower().removesuffix(".gz").split(".")[-1]
    return {"parquet":"Parquet","ndjson":"NDJSON"}.get(ext,ext.upper())


def describe(slot, *, show_stats=True):
    from .metrics import suggestions
    tables,hashes,rev=read_snapshot(slot)
    edges=links(slot.workspace,tables)
    meta=[]
    expose=bool(show_stats and slot.spec.preview_rows)
    for name,src in slot.workspace.sources.items():
        view=tables[name]
        fields=[dict(name=col,title=src.labels.get(col,col),kind=v.type,scope=v.namespace,
                     primary=col in src.primary,composite=col in src.primary and len(src.primary)>1)
                for col,v in view.fields.items()]
        item=dict(name=name,title=src.label or name,kind=_kind(src),fields=fields)
        if expose:
            item.update(rows=len(view.records),version=hashes[name][:12])
        if src.event_count:
            clock=src.event_count.clock
            item["projection"]=dict(count=src.event_count.output,grouped_by=list(src.primary),
                                    anchor=clock.anchor if clock else None,
                                    minutes=list(clock.allowed_minutes) if clock else [])
        meta.append(item)
    return dict(**slot.info(),snapshot=rev,organization=slot.spec.organization,
                tables=meta,relations=[e.public(expose) for e in edges],
                questions=suggestions(slot.workspace,tables,edges) if expose else [],
                example=slot.spec.organization=="example" and slot.spec.purpose=="training",
                source_writes=0,published=False)
