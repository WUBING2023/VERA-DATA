"""A local-first entry point. API credentials are never command-line options."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .catalog import open_local
from .session import SAFE_ERRORS, Session, failed

SKILL=Path(__file__).resolve().parent/"skills"/"nexus-data"


def _print(data,*,error=False):
    print(json.dumps(data,ensure_ascii=False,indent=2),file=sys.stderr if error else sys.stdout,flush=True)


def _parse(argv):
    parser=argparse.ArgumentParser(prog="nexus-local",description="Nexus · 在本机查看数据、核对关联和计算结果。")
    sub=parser.add_subparsers(dest="cmd",required=True)
    sub.add_parser("init",help="在新目录中生成可重复使用的合成门诊示例").add_argument("folder",type=Path)
    sub.add_parser("setup",help="选择 SQLite 或 PostgreSQL 的授权表和列").add_argument("config",type=Path)
    sub.add_parser("skill",help="在指定 Skills 目录添加 nexus-data，不修改 Agent 配置").add_argument(
        "--out",type=Path,required=True)
    for cmd,help_text in (
        ("open","打开本地工作区。不指定配置时使用合成示例，可导入 CSV、TSV"),
        ("catalog","列出工作区和已授权的字段"),
        ("ask","在终端运行问题，返回 JSON 及来源指纹"),
        ("mcp","向本地 Agent 提供标准输入输出工具"),
        ("mcp-config","输出 MCP 配置示例，不修改任何客户端"),
    ):
        agent=cmd in {"mcp","mcp-config"}
        q=sub.add_parser(cmd,help=help_text)
        where=q.add_mutually_exclusive_group(required=agent)
        where.add_argument("--config",type=Path,help="已登记的 workspace.json。请勿在配置中保存密钥。")
        if agent:
            where.add_argument("--synthetic",action="store_true",help="每次启动都重新创建合成示例")
        if cmd=="mcp":
            q.add_argument("--grant",help="由连接向导生成的登记指纹")
        if cmd=="mcp-config":
            q.add_argument("--format",choices=("json","codex","powershell"),default="json",
                           help="通用 JSON、Codex 配置片段或注册命令。仅展示，不修改客户端")
        q.add_argument("--preview",type=int,choices=range(21),metavar="0..20",help="最多返回几行结果。自有数据默认 0")
        q.add_argument("--title",default="本地数据",help="工作区名称")
        if cmd in {"open","ask"}:
            q.add_argument("--local-model",action="store_true",help="通过本机回环地址接入模型。请先核实代理是否会转发问题和目录。")
            q.add_argument("--audit",type=Path,help="新建 JSONL 指纹日志。不会写出问题原文和单元格值")
        if agent:
            q.add_argument("--share-schema",required=True,action="store_true",
                           help="明确允许宿主 Agent 接收字段、别名、类型和关系；预览另设")
        if cmd=="open":
            intake=q.add_mutually_exclusive_group()
            intake.add_argument("--database",type=Path,help="在浏览器勾选 SQLite 数据库中的表和列。")
            intake.add_argument("--review",type=Path,help="在浏览器核对已有连接，重新选择本次的预览范围。")
            q.add_argument("--no-open",action="store_true",help="只打印本机链接")
            q.add_argument("--port",type=int,default=0,help="使用指定端口，默认自动选取")
            q.add_argument("--source-preview",type=int,choices=range(6),metavar="0..5",
                           help="另行允许查看已选原始列的前若干行。自有数据默认 0")
        if cmd=="ask":
            q.add_argument("question")
            q.add_argument("--measure",help="可选，明确指定结构化统计定义，JSON 格式")
            q.add_argument("--snapshot",help="若数据版本与此指纹不符，拒绝执行")
    return parser.parse_args(argv or ["open"])


def _execute(args,stack):
    from .example import create
    if args.cmd=="init":
        _print({"config":str(create(args.folder).resolve()),"synthetic":True})
        return 0
    if args.cmd=="setup":
        from ..harness.workspace_cli import setup
        _print(setup(args.config))
        return 0
    if args.cmd=="skill":
        base=args.out/"nexus-data"
        base.mkdir(parents=True,exist_ok=False)
        (base/"agents").mkdir()
        for filename in ("SKILL.md","agents/openai.yaml"):
            with (base/filename).open("xb") as out:
                out.write((SKILL/filename).read_bytes())
        _print({"skill":str(base.resolve()),"installed_mcp":False})
        return 0
    example=args.config is None
    if example:
        folder=Path(stack.enter_context(TemporaryDirectory(prefix="nx-start-")))
        args.config=create(folder/"example")
    preview=args.preview if args.preview is not None else (10 if example and args.cmd in ("open","ask","catalog") else 0)
    title="门诊运营" if example else args.title
    slot=open_local(args.config,preview=preview,title=title)
    if args.cmd=="mcp-config":
        from .connection import descriptor, settings
        print(settings(descriptor(slot,preview=preview,synthetic=example),args.format),flush=True)
        return 0
    if args.cmd=="mcp" and args.grant is not None and (example or args.grant!=slot.revision):
        raise ValueError("registration_changed")
    samples=getattr(args,"source_preview",0)
    if samples is None:
        samples=5 if example and preview else 0
    planner=None
    if getattr(args,"local_model",False):
        from ..model import ChatModel
        from ..harness.agent import LocalPlanner
        if getattr(args,"measure",None):
            raise ValueError("unsupported_operation")
        try:
            planner=LocalPlanner(ChatModel.from_env())
        except ValueError:
            raise ValueError("model_unavailable") from None
    log=None
    if getattr(args,"audit",None):
        def private_file(name,flags):
            return os.open(name,flags,0o600)
        stream=stack.enter_context(open(args.audit,"x",encoding="utf8",opener=private_file))
        def log(record):
            stream.write(json.dumps(record,ensure_ascii=False)+"\n")
            stream.flush()
    instance=Session(slot,planner=planner,sample_rows=samples,agent=args.cmd=="mcp",log=log)
    if args.cmd=="catalog":
        _print(instance.info())
    elif args.cmd=="ask":
        from .metrics import Measure
        from .cohorts import Cohort
        from .balance import Balance
        from .coverage import Coverage
        from .requirements import Checklist
        from .inspections import Inspection
        from pydantic import TypeAdapter
        m=TypeAdapter(Measure|Cohort|Checklist|Balance|Coverage|Inspection).validate_json(args.measure) if args.measure else None
        reply=instance.ask(args.question,args.snapshot or instance.info()["snapshot"],measurement=m)
        _print(reply)
        return 0 if reply["status"]=="candidate" else 2
    elif args.cmd=="mcp":
        from .mcp import create_server
        create_server(instance).run(transport="stdio")
    elif args.cmd=="open":
        from .server import serve
        can_import=example and planner is None and args.preview is None and args.source_preview is None
        if (args.database or args.review) and not can_import:
            raise ValueError("invalid_workspace")
        if not 0<=args.port<=65535:
            raise ValueError("invalid_port")
        serve(instance,launch=not args.no_open,port=args.port,synthetic=example,
              can_import=can_import,database=args.database,reopen=args.review.absolute() if args.review else None)
    return 0


def main(argv=None):
    args=sys.argv[1:] if argv is None else argv
    if len(args)==1 and args[0].lower().endswith((".db",".sqlite",".sqlite3")):
        args=["open","--database",args[0]]
    # Windows Explorer passes a dropped project as a single, quoted argument.
    # Hold the read until the desktop operator confirms they trust this file.
    if len(args)==1 and args[0].lower().endswith(".json"):
        print("Nexus  ·  打开连接配置\n",Path(args[0]).name,flush=True)
        print("请仅打开自己保存或经过核对的配置。配置可能指定本机数据库或已登记的数据库服务。")
        print("1  仅查看目录\n2  允许每次预览 10 行结果\n3  允许 10 行结果和 3 行来源记录")
        try:
            choice=input("选择 1、2 或 3，直接回车取消  ").strip()
        except (EOFError,KeyboardInterrupt):
            return 0
        if choice not in ("1","2","3"):
            return 0
        args=["open","--config",args[0],"--preview","0" if choice=="1" else "10",
              "--source-preview","3" if choice=="3" else "0"]
    args=_parse(args)
    with ExitStack() as stack:
        try:
            return _execute(args,stack)
        except KeyboardInterrupt:
            return 0
        except FileExistsError:
            _print({"status":"blocked","message":"目标已存在，原文件保持不变。请更换输出位置。"},error=True)
        except ImportError as exc:
            message=("请安装当前版本的 [agent] 扩展，或使用完整便携包。" if exc.name=="mcp"
                     else "运行组件不完整，请使用完整便携包或重新安装。")
            _print({"status":"blocked","message":message},error=True)
        except SAFE_ERRORS as exc:
            _print(failed(exc),error=args.cmd!="ask")
    return 2
