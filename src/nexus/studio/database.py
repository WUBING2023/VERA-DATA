"""Register an operator-picked SQLite file without accepting browser paths or SQL."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
import os
import re
import secrets
import sys
from contextlib import nullcontext

from pydantic import Field
from ..algorithms.sql_checks import require
from ..contracts import Contract, Digest
from ..harness.databases import load_tables, readonly
from ..harness.local import LocalWorkspace, _private_file
from ..harness.workspace_cli import _name
from ..store import digest
from .catalog import open_local


class Pick(Contract):
    source: Literal["desktop","picker"]


class Column(Contract):
    index: int = Field(strict=True,ge=0,lt=512)
    role: str = Field(default="",max_length=64)


class Selection(Contract):
    index: int = Field(strict=True,ge=0,lt=256)
    columns: tuple[Column,...] = Field(min_length=1,max_length=96)


class Register(Contract):
    ticket: Digest
    tables: tuple[Selection,...] = Field(min_length=1,max_length=8)
    preview: int = Field(strict=True,ge=0,le=20)
    source_preview: int = Field(strict=True,ge=0,le=5)
    confirm: Literal["create_local_registration"]


def _win_gui():
    # The embedded interpreter does not execute pywin32.pth.
    dll=Path(sys.executable).parent/"packages"/"pywin32_system32"
    with (os.add_dll_directory(str(dll)) if dll.is_dir() else nullcontext()):
        import win32gui
        import win32con
    return win32gui,win32con


def can_pick():
    if os.name!="nt":
        return False
    try:
        gui,_=_win_gui()
        return hasattr(gui,"GetOpenFileNameW")
    except (ImportError,OSError):
        return False


def pick(*,connection=False):
    require(can_pick(),"unsupported_operation")
    gui,flags=_win_gui()
    try:
        filename,_,_=gui.GetOpenFileNameW(
            Title=("Nexus · 选择自己保存过的连接配置" if connection else "Nexus · 选择你有权读取的 SQLite 数据库"),
            Filter=("Nexus (*.json)\0*.json\0\0" if connection else
                    "SQLite (*.db, *.sqlite, *.sqlite3)\0*.db;*.sqlite;*.sqlite3\0\0"),
            Flags=(flags.OFN_NOCHANGEDIR|flags.OFN_DONTADDTORECENT|flags.OFN_HIDEREADONLY|
                   flags.OFN_PATHMUSTEXIST|flags.OFN_FILEMUSTEXIST))
        return Path(filename) if filename else None
    except gui.error as e:
        # GetOpenFileName reports cancellation with a zero error code.
        if e.args and e.args[0]==0:
            return None
        raise ValueError("picker_unavailable") from None


def _title(value):
    return bool(0<len(value)<=160 and not re.search(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]",value))


def inspect(path):
    require(not str(path).startswith(("//","\\\\")) and path.is_file() and not path.is_symlink()
            and path.suffix.casefold() in (".db",".sqlite",".sqlite3") and _title(path.name),"invalid_workspace")
    with readonly(path) as db:
        names=sorted(r[1] for r in db.execute("PRAGMA main.table_list") if r[0]=="main"
                     and r[2]=="table" and not r[1].casefold().startswith("sqlite_") and _title(r[1]))
        require(0<len(names)<=256,"invalid_workspace")
        entries={}
        for name in names:
            cols=[dict(name=c[1],kind=str(c[2])[:32],pk=c[5],role="") for c in db.execute(
                "SELECT * FROM pragma_table_xinfo(?) ORDER BY cid",(name,)) if not c[6]]
            require(0<len(cols)<=512 and all(_title(c["name"]) for c in cols),"invalid_workspace")
            entries[name]={c["name"]:c for c in cols}
        require(sum(map(len,entries.values()))<=2048,"invalid_workspace")
        # Offer declared, unambiguous foreign keys only. Two roles leading to
        # the same directory must not silently choose a grouping dimension.
        declarations=[]
        for source,cols in entries.items():
            groups=defaultdict(list)
            for fk,_,target,left,right,*_ in db.execute("SELECT * FROM pragma_foreign_key_list(?) ORDER BY id,seq",(source,)):
                if target in entries and target!=source:
                    groups[target,fk].append((left,right))
            for (target,_),pairs in groups.items():
                pk=[c["name"] for c in sorted(entries[target].values(),key=lambda c:c["pk"]) if c["pk"]]
                if not pk or len(pk)!=len(pairs) or sum(t==target for t,_ in groups)!=1:
                    continue
                actual=[(a,b or pk[j]) for j,(a,b) in enumerate(pairs)]
                if set(b for a,b in actual)!=set(pk) or not all(a in cols for a,b in actual):
                    continue
                declarations.append((source,target,actual))
        scopes=defaultdict(set)
        for source,target,pairs in declarations:
            for a,b in pairs:
                label=f"表{names.index(target)+1} 编号{entries[target][b]['pk']}"
                scopes[target,b].add(label)
                scopes[source,a].add(label)
        for (table,col),labels in scopes.items():
            if len(labels)==1:
                entries[table][col]["role"]=next(iter(labels))
    return [dict(name=n,columns=list(fields.values())) for n,fields in entries.items()]


@dataclass
class Offer:
    source: Path
    target: Path
    identity: tuple
    tables: list
    ticket: str

    @classmethod
    def prepare(cls,path):
        require(not str(path).startswith(("//","\\\\")) and not path.is_symlink(),"invalid_workspace")
        file=path.resolve(strict=True)
        st=file.stat()
        rows=inspect(file)
        token=secrets.token_hex(32)
        target=file.with_name(file.stem+".nexus.json")
        if target.exists() or target.is_symlink():
            target=file.with_name(file.stem+"-"+token[:8]+".nexus.json")
        return cls(file,target,(st.st_dev,st.st_ino),rows,token)

    def public(self):
        return dict(database=self.source.name,destination=self.target.name,tables=self.tables,ticket=self.ticket)

    def register(self,request):
        require(secrets.compare_digest(request.ticket,self.ticket),"snapshot_changed")
        require(request.preview>0 or not request.source_preview,"row_table_denied")
        st=self.source.stat()
        require(self.source.resolve(strict=True)==self.source and self.identity==(st.st_dev,st.st_ino)
                and digest(inspect(self.source))==digest(self.tables),"snapshot_changed")
        sources={}
        seen=set()
        scopes={}
        for chosen in request.tables:
            require(chosen.index<len(self.tables) and chosen.index not in seen,"invalid_binding")
            seen.add(chosen.index)
            spec=self.tables[chosen.index]
            alias=_name(spec["name"],f"table{chosen.index+1}",{a.casefold() for a in sources})
            columns={}
            labels={}
            roles=set()
            order={}
            for g in chosen.columns:
                require(g.index<len(spec["columns"]),"invalid_binding")
                meta=spec["columns"][g.index]
                key=_name(meta["name"],f"field{g.index+1}",{a.casefold() for a in labels})
                require(meta["name"] not in labels.values(),"invalid_binding")
                labels[key]=meta["name"]
                role=g.role.strip()
                if role:
                    require(_title(role) and role not in roles,"invalid_binding")
                    roles.add(role)
                columns[key]=scopes.setdefault(role,f"scope{len(scopes)+1}") if role else None
                if meta["pk"]:
                    order[meta["pk"]]=key
            full=sum(bool(c["pk"]) for c in spec["columns"])
            primary=[order[k] for k in sorted(order)] if len(order)==full else []
            sources[alias]=dict(file=self.source.name,table=spec["name"],primary=primary,
                                columns=columns,headers=labels,label=spec["name"],labels=labels)
        grant=LocalWorkspace(organization="personal",purpose="explore",sources=sources)
        load_tables(grant,self.source.parent)
        require(self.target.parent.resolve(strict=True)==self.source.parent,"invalid_workspace")
        # Explicit operator action. Exclusive creation never replaces a user file.
        with open(self.target,"x",encoding="utf8",opener=_private_file) as fp:
            fp.write(grant.model_dump_json(indent=2,exclude_none=True))
        slot=open_local(self.target,preview=request.preview,title=self.source.stem[:70])
        require(slot.workspace==grant,"registration_changed")
        return slot
