"""An optional per-process CSV/TSV projection for the single-user desktop.

No browser-selected path is opened. Only projected columns are persisted in a
private, temporary directory. A separately downloaded registration describes
the original files by basename so it can be reused beside the originals.
"""
from __future__ import annotations

import csv
from io import StringIO
from pathlib import Path
import re

from pydantic import Field

from ..algorithms.sql_checks import require
from ..contracts import Contract
from ..harness.local import LocalWorkspace
from .catalog import open_local

MAX_BYTES=4*1024*1024
MAX_CELLS=240_000


class Grant(Contract):
    index: int = Field(ge=0,lt=96,strict=True)
    role: str = Field(default="",max_length=64)
    unique: bool = Field(default=False,strict=True)


class File(Contract):
    name: str = Field(min_length=5,max_length=140)
    text: str = Field(min_length=1,max_length=MAX_BYTES)
    columns: tuple[Grant,...]=Field(default=(),max_length=96)


class Upload(Contract):
    files: tuple[File,...]=Field(min_length=1,max_length=8)


def _check(ok):
    require(ok,"invalid_source_file")


def _alias(label,fallback,used):
    alias=label if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,62}",label) else fallback
    if alias.casefold() in used:
        alias=fallback
        while alias.casefold() in used:
            alias+="_"
    used.add(alias.casefold())
    return alias


def project(body: Upload, dest: Path | None=None):
    """Inspect headers or create one grant. Never trust the previous inspection."""
    _check(sum(len(f.text.encode("utf-8")) for f in body.files)<=MAX_BYTES)
    _check(len({f.name.casefold() for f in body.files})==len(body.files))
    total=0
    files=[]
    sources={}
    exported={}
    aliases=set()
    scopes={}
    for i,f in enumerate(body.files,1):
        _check(not re.search(r'[\x00-\x1f<>:"/\\|?*]',f.name) and "\x00" not in f.text
               and not f.name.startswith(("."," ")) and not re.match(
                   r"^(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])\.",f.name,re.I))
        ext=f.name[-4:].lower()
        _check(ext in {".csv",".tsv"})
        label=f.name[:-4]
        _check(label.strip() and "\ufffd" not in label)
        separator="," if ext==".csv" else "\t"
        data=csv.reader(StringIO(f.text.removeprefix("\ufeff"),newline=""),delimiter=separator,strict=True)
        header=next(data,[])
        _check(0<len(header)<=96 and len({c.casefold() for c in header})==len(header)
               and all(c.strip()==c and 0<len(c)<=160 and not re.search(r"[\x00-\x1f\ufffd]",c)
                       for c in header))
        selected={g.index:g for g in f.columns}
        _check(len(selected)==len(f.columns) and all(k<len(header) for k in selected))
        if dest is not None:
            _check(selected)
        rows=[]
        count=0
        for row in data:
            count+=1
            total+=len(row)
            _check(len(row)==len(header) and count<=10000 and total<=MAX_CELLS)
            if dest is not None:
                rows.append([row[k] for k in selected])
        _check(count>0)
        files.append({"name":f.name,"columns":header,"rows":count})
        if dest is None:
            continue
        source=_alias(label,f"table{i}",aliases)
        spec=dict(label=label,columns={},primary=[],labels={},headers={})
        fields=set()
        for j,grant in selected.items():
            key=_alias(header[j],f"field{j+1}",fields)
            spec["labels"][key]=header[j]
            if key!=header[j]:
                spec["headers"][key]=header[j]
            namespace=grant.role.strip()
            if namespace:
                _check(not re.search(r"[\x00-\x1f]",namespace))
                namespace=scopes.setdefault(namespace,f"scope{len(scopes)+1}")
            if grant.unique:
                spec["primary"].append(key)
            spec["columns"][key]=namespace or None
        _check(len(spec["primary"])<=10)
        name=f"source-{i}"+ext
        with (dest/name).open("x",encoding="utf-8",newline="") as fp:
            writer=csv.writer(fp,delimiter=separator)
            writer.writerow([header[j] for j in selected])
            writer.writerows(rows)
        sources[source]=dict(**spec,file=name)
        exported[source]=dict(**spec,file=f.name)
    if dest is None:
        return dict(files=files)
    config=LocalWorkspace(organization="personal",purpose="explore",sources=sources)
    path=dest/"workspace.json"
    with path.open("x",encoding="utf8") as fp:
        fp.write(config.model_dump_json(indent=2,exclude_none=True))
    external=LocalWorkspace(organization="personal",purpose="explore",sources=exported)
    return (open_local(path,preview=20,title=files[0]["name"][:-4] if len(files)==1 else "我的文件"),
            external.model_dump(mode="json",exclude_none=True))


def suggest(body: Upload):
    """Rank projected columns, then prove each overlap on every selected row.

    Do not infer a business role, expand a grant or change the open workspace.
    Never complete a partial composite key as if it were a single identifier.
    """
    from tempfile import TemporaryDirectory
    from .catalog import read_snapshot
    from ..algorithms.discovery import discover

    with TemporaryDirectory(prefix="nx-suggest-") as root:
        slot,_=project(body,Path(root))
        tables,_,_=read_snapshot(slot)
    grant={}
    for i,(name,spec) in enumerate(slot.workspace.sources.items()):
        for c,g in zip(spec.columns,body.files[i].columns,strict=True):
            grant[name,c]=(i,g.index)
    anchors=[]
    # Single-column declared identifiers first. Otherwise prefer repeated
    # references to a candidate with an ID-like header. The full proof below
    # only uses typed cells, never these textual hints.
    for name,t in tables.items():
        spec=slot.workspace.sources[name]
        if len(spec.primary)>1:
            continue
        for c in spec.primary or list(t.fields):
            if spec.columns[c] or len(t.records)<2:
                continue
            ids={r["data"][c] for r in t.records}
            if len(ids)!=len(t.records) or not all(x is not None and str(x).strip() for x in ids):
                continue
            hint=bool(re.search(r"编号|代号|编码|代码|号$|码$|(?:id|code|key|ref)$",spec.labels[c],re.I))
            anchors.append((not spec.primary,not hint,name,c,ids))
    found=[]
    for _,_,name,c,values in sorted(anchors,key=lambda e:e[:4])[:8]:
        evidence=discover(tables,name,c)
        for item in evidence["candidates"]+evidence["other_columns"]:
            child,col=item["source"],item["column"]
            other=tables[child]
            if (slot.workspace.sources[child].primary and col in slot.workspace.sources[child].primary
                    or other.fields[col].type!=tables[name].fields[c].type):
                continue
            actual=[r["data"][col] for r in other.records]
            common=set(actual) & values
            if len(common)<2:
                continue
            hits=sum(v in values for v in actual)
            if hits*2<len(actual):
                continue
            found.append(dict(directory=grant[name,c],detail=grant[child,col],total=len(actual),
                              matched=hits,distinct=len(common),directory_rows=len(values),
                              complete=hits==len(actual),repeated=len(set(actual))<len(actual)))
    found.sort(key=lambda x:(not x["complete"],not x["repeated"],-x["distinct"]))
    return dict(checked=min(len(anchors),8),more=len(anchors)>8 or len(found)>12,
                candidates=found[:12],automatic_join=False)


FILE_ERRORS=(csv.Error,OSError,UnicodeError,ValueError,KeyError,TypeError)
