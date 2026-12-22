"""Local browser shell. One bearer capability, one user, no network listener beyond loopback."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
from typing import Literal
import secrets
import socket
from tempfile import TemporaryDirectory
from threading import Lock
import webbrowser

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from pydantic import Field
from ..contracts import Contract, Digest, Name
from ..harness.workspace_web import Question
from .files import FILE_ERRORS, MAX_BYTES, Upload, project, suggest
from .metrics import Measure
from .cohorts import Cohort
from .balance import Balance
from .coverage import Coverage
from .requirements import Checklist
from .inspections import Inspection
from .saved import Resume, Select, Connection
from . import database as databases
from .session import SAFE_ERRORS, Session, failed

WEB=Path(__file__).resolve().parents[1]/"web"
HEADERS={
    "Cache-Control":"no-store",
    "Referrer-Policy":"no-referrer",
    "X-Content-Type-Options":"nosniff",
    "X-Frame-Options":"DENY",
    "Content-Security-Policy":(
        "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "connect-src 'self'; script-src 'self'; font-src 'self'; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"),
}


class RequestPlan(Question):
    snapshot: Digest
    measurement: Measure | Cohort | Checklist | Balance | Coverage | Inspection | None = None


class Sample(Contract):
    table: Name
    snapshot: Digest


class AgentConnection(Contract):
    revision: Digest
    kind: Literal["json","codex","powershell"]
    preview: int = Field(ge=0,le=20,strict=True)
    share_schema: Literal[True]


class Exit(Contract):
    confirm: Literal["end_local_session"]


class Local:
    def __init__(self,session,*,can_import=False,synthetic=False,database=None,reopen=None):
        if session.agent or can_import and (session.planner or session.slot.spec.organization!="example"):
            raise ValueError("invalid_workspace")
        self.base=session
        self.active=session
        self.can_import=can_import
        self.synthetic=synthetic
        self.temp=None
        self.registration=None
        self.database=database
        self.saved=reopen
        self.offer=None
        self.reopening=None
        self.picker=can_import and databases.can_pick()
        self.lock=Lock()

    @contextmanager
    def access(self):
        if not self.lock.acquire(blocking=False):
            raise HTTPException(409,"上一项请求仍在处理。")
        try:
            yield self.active
        finally:
            self.lock.release()

    def reset(self):
        self.active=self.base
        self.registration=None
        self.offer=None
        self.reopening=None
        self.database=None
        self.saved=None
        if self.temp is not None:
            temp,self.temp=self.temp,None
            temp.cleanup()

    def import_files(self,body):
        with self.access():
            temp=TemporaryDirectory(prefix="nx-files-")
            try:
                slot,config=project(body,Path(temp.name))
                candidate=Session(slot,sample_rows=5,log=self.base.log)
                info=candidate.info()
                self.reset()
                self.temp=temp
                self.registration=config
                self.active=candidate
                return dict(info=info,registration=config)
            except BaseException:
                temp.cleanup()
                raise


def app_for(local:Local, token:str, port:int):
    if len(token)<32:
        raise ValueError("token")
    host=f"127.0.0.1:{port}"
    assets={"studio.css","studio.js","studio-core.js","studio-graph.js","studio-actions.js","nexus.svg"}
    static={"/","/workspace"}|{"/workspace/assets/"+name for name in assets}
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None,redirect_slashes=False)

    @app.middleware("http")
    async def boundary(request:Request,call_next):
        h=request.headers
        if h.get("host")!=host or h.get("origin") not in (None,"http://"+host):
            return JSONResponse({"detail":"仅限本机窗口。"},status_code=403,headers=HEADERS)
        if request.method!="GET" or request.url.path not in static:
            if not secrets.compare_digest(h.get("authorization","").encode(),("Bearer "+token).encode()):
                return JSONResponse({"detail":"此窗口未授权，请使用启动时的地址。"},401,headers=HEADERS)
        if request.method=="POST":
            limit=MAX_BYTES*2+262144 if request.url.path.startswith("/v1/files/") else 48*1024
            length=h.get("content-length","")
            if (not length.isascii() or not length.isdecimal() or len(length)>9 or int(length)>limit
                    or h.get("transfer-encoding") or h.get("content-type","").split(";")[0]!="application/json"):
                return JSONResponse({"detail":"请使用支持的请求格式和大小。"},413,headers=HEADERS)
        response=await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request,exc):
        return JSONResponse({"detail":"请核对输入、列名和本次数据版本。"},422,headers=HEADERS)

    @app.get("/")
    def home():
        return RedirectResponse("/workspace")

    @app.get("/workspace")
    def workspace():
        return FileResponse(WEB/"studio.html")

    @app.get("/workspace/assets/{name}")
    def asset(name:str):
        if name not in assets:
            raise HTTPException(404)
        return FileResponse(WEB/name)

    @app.get("/v1/session")
    def session():
        with local.access() as s:
            return dict(name="本机用户",role="requester",local_workspaces=[s.slot.info()],
                        standalone=True,synthetic=local.synthetic and s is local.base,
                        can_import=local.can_import,imported=local.temp is not None,registration=local.registration,
                        separate=s is not local.base,picker=local.picker,
                        database=local.can_import and local.database is not None,
                        reopen=local.can_import and local.saved is not None)

    @app.post("/v1/agent-config")
    def agent_config(body:AgentConnection):
        from .connection import descriptor, settings
        with local.access() as s:
            if local.temp is not None:
                raise HTTPException(409,"请先保存连接配置，再通过配置文件重新打开。")
            if body.revision!=s.slot.revision or body.preview>s.slot.spec.preview_rows:
                raise HTTPException(403,"授权范围有变化，请重新打开后再核对。")
            try:
                text=settings(descriptor(s.slot,preview=body.preview,synthetic=local.synthetic and s is local.base),body.kind)
                return {"text":text}
            except SAFE_ERRORS:
                raise HTTPException(409,"登记信息有变化。请重新打开工作区后再生成。") from None

    @app.post("/v1/end")
    def end(body:Exit):
        with local.access():
            if not getattr(app.state,"end",None):
                raise HTTPException(409,"请在启动窗口结束本机服务。")
            app.state.end()
            return {"ending":True}

    @app.get("/v1/local-workspaces/local/map")
    def catalogue():
        with local.access() as s:
            try:
                return s.info()
            except SAFE_ERRORS as exc:
                raise HTTPException(409,failed(exc)["message"]) from None

    @app.post("/v1/local-workspaces/local/question")
    def question(body:RequestPlan):
        with local.access() as s:
            try:
                if body.revision!=s.slot.revision:
                    raise ValueError("registration_changed")
                if body.measurement and (body.calendar or body.grouping):
                    raise ValueError("unsupported_operation")
                return s.ask(body.requirement,body.snapshot,measurement=body.measurement,
                             calendar=body.calendar,grouping=body.grouping)
            except SAFE_ERRORS as exc:
                return failed(exc)

    @app.post("/v1/local-workspaces/local/sample")
    def sample(body:Sample):
        with local.access() as s:
            try:
                return s.sample(body.table,body.snapshot)
            except SAFE_ERRORS as exc:
                raise HTTPException(409,failed(exc)["message"]) from None

    if local.can_import:
        @app.post("/v1/saved/select")
        def select_saved(body:Select):
            with local.access():
                local.offer=local.reopening=None
                try:
                    path=local.saved if body.source=="desktop" else databases.pick(connection=True)
                    if not path:
                        return {"cancelled":True}
                    local.reopening=Connection.select(path)
                    return local.reopening.describe()
                except SAFE_ERRORS:
                    raise HTTPException(422,"请选择自己保存的本机 Nexus 连接配置。") from None

        # No filesystem path is accepted from the browser.
        @app.post("/v1/saved/open")
        def open_saved(body:Resume):
            with local.access():
                saved=local.reopening
                if not saved or not secrets.compare_digest(body.ticket,saved.ticket):
                    raise HTTPException(409,"选择已失效，请重新打开连接配置。")
                try:
                    slot=saved.accept(body)
                    candidate=Session(slot,sample_rows=body.source_preview,log=local.base.log)
                    info=candidate.info()
                    local.reset()
                    local.active=candidate
                    return dict(info=info)
                except SAFE_ERRORS:
                    raise HTTPException(409,"没有切换数据。请核对原文件位置、配置版本和连接权限，再重新选择配置。") from None

        @app.post("/v1/database/inspect")
        def inspect_database(body:databases.Pick):
            with local.access():
                local.offer=local.reopening=None
                try:
                    if body.source=="picker":
                        file=databases.pick()
                        if file is None:
                            return {"cancelled":True}
                    else:
                        file=local.database
                        if not file:
                            raise ValueError("no_file")
                    local.offer=databases.Offer.prepare(file)
                    return local.offer.public()
                except SAFE_ERRORS:
                    raise HTTPException(422,"请用已授权的本机 SQLite 文件。可将文件直接拖到 Nexus.cmd 上。") from None

        @app.post("/v1/database/open")
        def register_database(body:databases.Register):
            with local.access():
                if not local.offer or body.ticket!=local.offer.ticket:
                    raise HTTPException(409,"选择已失效，请重新选择数据库。")
                try:
                    slot=local.offer.register(body)
                    candidate=Session(slot,sample_rows=body.source_preview,log=local.base.log)
                    info=candidate.info()
                    local.reset()
                    local.active=candidate
                    return dict(info=info,saved=slot.file.name)
                except FileExistsError:
                    raise HTTPException(409,"同名配置已经存在。请重新选择数据库以生成新文件名。") from None
                except PermissionError:
                    raise HTTPException(409,"不能在此目录新建连接配置。请在有写入权限的目录登记。") from None
                except SAFE_ERRORS:
                    raise HTTPException(422,"没有打开数据。请核对表结构、编号范围和列类型。单表最多一万行，暂不支持二进制列。") from None

        @app.post("/v1/files/inspect")
        def inspect_files(body:Upload):
            try:
                return project(body)
            except FILE_ERRORS:
                raise HTTPException(422,"请检查 UTF-8 编码、重复表头、每行列数和文件大小。") from None

        @app.post("/v1/files/suggest")
        def suggestions(body:Upload):
            with local.access():
                try:
                    return suggest(body)
                except FILE_ERRORS+SAFE_ERRORS:
                    raise HTTPException(422,"请检查允许使用的列和标为唯一的编号，或手动说明编号含义。") from None

        @app.post("/v1/files/open")
        def open_files(body:Upload):
            try:
                return local.import_files(body)
            except FILE_ERRORS+SAFE_ERRORS:
                raise HTTPException(422,"文件未打开。每张表至少选一列，作为唯一编号的列必须非空且不重复。") from None

        @app.post("/v1/files/close")
        def close_files():
            with local.access():
                local.reset()
            return {"closed":True}

    return app


def serve(session,*,launch=True,port=0,can_import=False,synthetic=False,database=None,reopen=None):
    import uvicorn
    token=secrets.token_urlsafe(36)
    local=Local(session,can_import=can_import,synthetic=synthetic,database=database,reopen=reopen)
    with socket.socket() as sock:
        if os.name=="nt":
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        sock.bind(("127.0.0.1",port))
        port=sock.getsockname()[1]
        url=f"http://127.0.0.1:{port}/workspace#local={token}"
        app=app_for(local,token,port)
        config=uvicorn.Config(app,host="127.0.0.1",port=port,
                              access_log=False,log_level="critical",proxy_headers=False,ws="none",
                              lifespan="off",server_header=False,limit_concurrency=24,timeout_keep_alive=5)

        class Server(uvicorn.Server):
            async def startup(self,sockets=None):
                await super().startup(sockets)
                if self.started:
                    print("Nexus 已启动 · 本机专用，请勿转发此链接。按 Ctrl+C 结束。",flush=True)
                    print(url,flush=True)
                    if launch:
                        try:
                            await run_in_threadpool(webbrowser.open,url)
                        except (OSError,webbrowser.Error):
                            print("请复制上面的完整链接到本机浏览器。",flush=True)
        try:
            server=Server(config)
            app.state.end=lambda:setattr(server,"should_exit",True)
            server.run(sockets=[sock])
        finally:
            local.reset()
