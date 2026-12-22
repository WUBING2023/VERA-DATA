"""Create a *new* stdio process definition. Never forward the HTTP grant."""
from __future__ import annotations

from json import dumps
from pathlib import Path
import sys

from ..algorithms.sql_checks import require
from .catalog import open_local


def descriptor(slot, *, preview: int, synthetic: bool):
    require(type(preview) is int and 0<=preview<=slot.spec.preview_rows,"row_table_denied")
    scope=["--synthetic"]
    if not synthetic:
        # Pin exactly the configured field set, identity, purpose and limit.
        # The content of those columns can change; tools bind a fresh snapshot.
        fresh=open_local(slot.file,slot.spec.preview_rows,slot.spec.title)
        require(fresh.revision==slot.revision,"registration_changed")
        target=open_local(slot.file,preview,slot.spec.title)
        require(target.workspace==slot.workspace,"registration_changed")
        scope=["--config",str(slot.file),"--grant",target.revision]
    return {"command":str(Path(sys.executable).absolute()),
            "args":["-I","-B","-X","utf8","-m","nexus.studio","mcp",*scope,
                    "--share-schema","--preview",str(preview),"--title",slot.spec.title]}


def settings(command, kind):
    if kind=="json":
        return dumps({"mcpServers":{"nexus":command}},indent=2,ensure_ascii=False)
    if kind=="powershell":
        # This is a display-only command. Do not execute the CLI, write client
        # files, or expose a local bearer credential to the workstation.
        import re
        argv=[command["command"],*command["args"]]
        # Smart quotes are PS quotation delimiters. Exclude controls, layout
        # overrides and typographic delimiters, double any ASCII apostrophe.
        require(not any(re.search(r"[\x00-\x1f\x7f-\x9f\u2018-\u201f\u2028-\u202e\u2066-\u2069]",x)
                        for x in argv),"invalid_workspace")
        return "codex mcp add nexus -- "+" ".join("'"+x.replace("'","''")+"'" for x in argv)
    require(kind=="codex","unsupported_operation")
    # Basic strings and string arrays in TOML have the same quoting rules
    # for these path arguments. Reject controls not expressible as literal text.
    require(all("\x7f" not in a for a in [command["command"],*command["args"]]),"invalid_workspace")
    quote=lambda x:dumps(x,ensure_ascii=False)
    return ("[mcp_servers.nexus]\ncommand = "+quote(command["command"])+"\nargs = "
            +quote(command["args"])+"\nstartup_timeout_sec = 45\ntool_timeout_sec = 120")
