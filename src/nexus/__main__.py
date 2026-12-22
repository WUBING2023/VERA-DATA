"""One user entry. The benchmark runner is isolated in python -m nexus.bench."""
import argparse
import json
from pathlib import Path
import sys
import sqlite3

from .algorithms import ALGORITHMS, classify


def main(argv=None):
    parser = argparse.ArgumentParser(description="Nexus · 说出目标，按需调用已授权的算法。")
    parser.add_argument("question", nargs="?", help="不填则从标准输入读取")
    parser.add_argument("--catalog", action="store_true", help="查看八项能力")
    parser.add_argument("--config", type=Path, help="已授权的本地工作区配置。未指定时只识别任务")
    parser.add_argument("--output", type=Path, help="将候选结果写入新文件")
    parser.add_argument("--grouping",choices=("code","display"),help="仅本次按登记编码或显示名称分组")
    parser.add_argument("--grouping-revision",help="待确认分组问题中的 revision")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--operator", action="store_true", help="显示本机登录身份")
    actions.add_argument("--setup", type=Path, metavar="WORKSPACE.json", help="选择 SQLite 或 PostgreSQL 表、可清洗列及标准库")
    actions.add_argument("--rules", action="store_true", help="检查规则当前是否有效，不调用 AI")
    actions.add_argument("--review-rules", action="store_true", help="查看清理前后的变化，按序号逐条决定")
    actions.add_argument("--clean-copy", metavar="TABLE", help="仅用有效的已批准规则生成独立 JSON 副本")
    actions.add_argument("--approve-rules", nargs="+", metavar="ID", help="逐项批准已预览的清理规则")
    actions.add_argument("--revoke-rules", nargs="+", metavar="ID", help="停止使用指定规则")
    args = parser.parse_args(argv)
    if args.grouping is not None or args.grouping_revision is not None:
        if (not args.grouping or not args.grouping_revision or not args.config or args.catalog
                or any((args.operator,args.setup,args.rules,args.review_rules,args.clean_copy,args.approve_rules,
                        args.revoke_rules))):
            parser.error("请同时提供工作区、原需求、--grouping 和 --grouping-revision。")
    if args.operator:
        if args.catalog or args.config or args.output or args.question:
            parser.error("--operator requires no other arguments.")
        from .harness.databases import principal
        print(principal())
        return 0
    if args.setup:
        if args.config or args.question or args.catalog or args.output:
            parser.error("--setup 只接受新配置文件路径。")
        from .harness.workspace_cli import setup
        from .sources import SourceError
        try:
            response = setup(args.setup)
        except (ValueError,OSError,SourceError,sqlite3.Error,EOFError):
            parser.error("未能登记。请检查选项、目录、唯一标识和本机授权，已有文件不会被覆盖。")
        print(json.dumps(response,ensure_ascii=False))
        return 0
    if args.rules or args.review_rules or args.clean_copy is not None:
        if not args.config or args.catalog or args.question or bool(args.output)!=(args.clean_copy is not None):
            parser.error("请提供 --config。生成清洗副本时还需要 --output 新文件.json。")
        from .harness.workspace_cli import rule_status, interactive_review, cleaned_copy
        from .harness.local import LocalWorkspace, _private_file
        from .sources import SourceError
        try:
            cfg=args.config.resolve(strict=True)
            workspace=LocalWorkspace.model_validate_json(cfg.read_bytes())
            if args.clean_copy is not None:
                if (args.output.exists() or args.output.is_symlink() or args.output.suffix.lower()!=".json"
                        or not args.output.parent.is_dir()):
                    raise ValueError("Invalid output.")
                response=cleaned_copy(workspace,cfg.parent,args.clean_copy)
                if response["status"]=="candidate":
                    with open(args.output,"x",encoding="utf8",opener=_private_file) as stream:
                        json.dump(response,stream,ensure_ascii=False,allow_nan=False)
                    response["row_count"]=len(response.pop("rows"))
            elif args.rules:
                response={"rules":rule_status(workspace,cfg.parent)}
            else:
                response=interactive_review(workspace,cfg.parent)
        except (OSError,ValueError,sqlite3.Error,SourceError,EOFError):
            parser.error("请核对工作区、列权限、当前账户及规则版本。副本必须写入未占用的 JSON 文件。")
        print(json.dumps(response,ensure_ascii=False,allow_nan=False))
        return 3 if response.get("status")=="review" else 0
    if args.approve_rules or args.revoke_rules:
        if not args.config or args.catalog or args.output or args.question:
            parser.error("Rule review requires only --config and explicit rule IDs.")
        from .harness.local import LocalWorkspace
        from .harness.rulebook import review
        from .sources import SourceError
        try:
            cfg = args.config.resolve(strict=True)
            workspace = LocalWorkspace.model_validate_json(cfg.read_bytes())
            result = review(workspace, cfg.parent, args.approve_rules or args.revoke_rules,
                            revoke=bool(args.revoke_rules))
        except (ValueError, OSError, sqlite3.Error, SourceError):
            parser.error("规则审批失败，请核对本机身份、组织用途、规则编号及最新来源版本。")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.catalog:
        if args.config or args.output or args.question:
            parser.error("--catalog does not take a question, data or output.")
        print(json.dumps([item.public() for item in ALGORITHMS], ensure_ascii=False, indent=2))
        return 0
    question = args.question if args.question is not None else sys.stdin.read(4001)
    from .sources import SourceError
    try:
        route = classify(question)
        if args.config is None:
            if args.output:
                parser.error("--output requires --config.")
            print(json.dumps({"status": "suggestion", **route}, ensure_ascii=False))
            return 0
        if args.output and (args.output.exists() or args.output.is_symlink() or not args.output.parent.is_dir()):
            parser.error("--output must be a new file in an existing directory.")
        from .harness.agent import LocalPlanner
        from .harness.local import LocalWorkspace, _private_file, plan_files
        from .model import ChatModel
        cfg = args.config.resolve(strict=True)
        workspace = LocalWorkspace.model_validate_json(cfg.read_bytes())
        from .harness.category_roles import GroupingAnswer
        answer=GroupingAnswer(representation=args.grouping,revision=args.grouping_revision) if args.grouping else None
        result = plan_files(workspace, cfg.parent, question, LocalPlanner(ChatModel.from_env()),grouping_answer=answer)
        if args.output and result.status == "candidate":
            with open(args.output, "x", encoding="utf-8", opener=_private_file) as f:
                json.dump(result.value, f, ensure_ascii=False, indent=2, allow_nan=False)
        print(json.dumps(dict(status=result.status, reason=result.reason, planning=result.planning,
                              steps=[{k: step[k] for k in ("method", "origin", "handles", "counts", "usable",
                                                          "result_handle", "deliverable")
                                      if k in step} for step in result.trace]), ensure_ascii=False))
        return {"candidate": 0, "review": 3, "blocked": 4}[result.status]
    except (ValueError, OSError, SourceError, sqlite3.Error) as error:
        parser.error(f"{type(error).__name__}: check the question, local model, workspace and output path.")


if __name__ == "__main__":
    sys.exit(main())
