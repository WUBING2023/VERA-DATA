"""Reopen a previously registered workspace using a host-picked local file."""
from dataclasses import dataclass
from pathlib import Path
import secrets
from typing import Literal

from pydantic import Field

from ..algorithms.sql_checks import require
from ..contracts import Contract,Digest
from .catalog import _kind, open_local


class Select(Contract):
    source: Literal["picker","desktop"]


class Resume(Contract):
    ticket: Digest
    preview: int=Field(strict=True,ge=0,le=20)
    source_preview: int=Field(strict=True,ge=0,le=5)
    confirm: Literal["reopen_checked_registration"]


@dataclass(frozen=True)
class Connection:
    file: Path
    version: str
    ticket: str

    @classmethod
    def select(cls,path):
        require(path.is_absolute() and not str(path).startswith(("//","\\\\")) and
                not path.is_symlink(),"invalid_workspace")
        file=path.resolve(strict=True)
        require(not str(file).startswith(("//","\\\\")),"invalid_workspace")
        initial=open_local(file)
        return cls(file,initial.revision,secrets.token_hex(32))

    def current(self):
        cfg=open_local(self.file)
        require(cfg.revision==self.version,"registration_changed")
        return cfg.workspace

    def describe(self):
        # Read only the registration, never its data sources, before consent.
        cfg=self.current()
        tables=[dict(title=src.label or name,kind=_kind(src),
                     physical=src.table or src.file,source=src.service or src.file,
                     fields=[src.headers.get(c,c) for c in src.columns])
                for name,src in cfg.sources.items()]
        return dict(ticket=self.ticket,name=self.file.name,tables=tables,allow_preview=cfg.allow_row_tables,
                    organization=cfg.organization,purpose=cfg.purpose,references=bool(cfg.rulebook))

    def accept(self,request):
        require(request.ticket==self.ticket and (not request.source_preview or request.preview),
                "row_table_denied")
        cfg=self.current()
        require(not request.preview or cfg.allow_row_tables,"row_table_denied")
        title=self.file.stem.removesuffix(".nexus")[:68].strip() or "本地数据"
        if title.casefold()=="workspace":
            title="本地数据"
        result=open_local(self.file,preview=request.preview,title=title)
        require(result.workspace==cfg and self.current()==cfg,"registration_changed")
        return result
