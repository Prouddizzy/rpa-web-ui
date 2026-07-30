from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

import uvicorn

from .browser.probe import probe_page_nodes
from .browser.selectors import SelectorRegistry
from .browser.session import EdgeSession
from .config import get_settings
from .db import init_db, session_scope
from .logging_config import configure_logging
from .models import Run
from .services.excel_import import import_legacy_excel
from .services.tasks import ensure_default_task
from .workflow import WorkflowEngine


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kydw", description="科易多闻自动化工作流")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="初始化数据库和默认筛选任务")
    import_cmd = commands.add_parser("import-excel", help="导入旧联系人 Excel")
    import_cmd.add_argument("path", nargs="?", help="Excel 文件路径；默认读取 .env")
    commands.add_parser("login", help="打开 Edge 并完成人工登录")
    commands.add_parser("probe", help="登录后探测工程信息页节点")
    run_cmd = commands.add_parser("run", help="创建并运行一次主采集任务")
    run_cmd.add_argument("--task-id", type=int)
    retry_cmd = commands.add_parser("retry", help="按人工选择的项目 ID 顺序重试")
    retry_cmd.add_argument("project_ids", nargs="+", type=int)
    serve_cmd = commands.add_parser("serve", help="启动 Web 管理界面")
    serve_cmd.add_argument("--host")
    serve_cmd.add_argument("--port", type=int)
    return parser


def main() -> None:
    configure_logging()
    settings = get_settings()
    args = build_parser().parse_args()
    if args.command == "init-db":
        init_db()
        with session_scope() as session:
            task = ensure_default_task(session)
            print(json.dumps({"database": settings.database_url, "task_id": task.id, "task": task.name}, ensure_ascii=False))
        return
    init_db()
    if args.command == "import-excel":
        path = Path(args.path) if args.path else settings.legacy_xlsx
        if path is None:
            raise SystemExit("请提供 Excel 路径或设置 KYDW_LEGACY_XLSX")
        with session_scope() as session:
            report = import_legacy_excel(session, path)
            print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
        return
    if args.command == "login":
        registry = SelectorRegistry()
        with EdgeSession(settings, registry) as edge:
            edge.ensure_login(interactive=True)
            print("登录状态已保存。")
        return
    if args.command == "probe":
        registry = SelectorRegistry()
        with EdgeSession(settings, registry) as edge:
            page = edge.ensure_login(interactive=True)
            with session_scope() as session:
                results = probe_page_nodes(session, page, registry, "engineering")
                print(json.dumps(results, ensure_ascii=False, indent=2))
        return
    if args.command in {"run", "retry"}:
        with session_scope() as session:
            task = ensure_default_task(session)
            task_id = args.task_id if args.command == "run" and args.task_id else task.id
            run = Run(task_id=task_id, status="pending", message="人工选择失败项目重试" if args.command == "retry" else None)
            session.add(run)
            session.flush()
            run_id = run.id
        retry_ids = args.project_ids if args.command == "retry" else None
        WorkflowEngine(settings).execute(run_id, retry_project_ids=retry_ids)
        print(f"运行记录: {run_id}")
        return
    if args.command == "serve":
        uvicorn.run(
            "kydw.api:app",
            host=args.host or settings.web_host,
            port=args.port or settings.web_port,
            reload=False,
        )


if __name__ == "__main__":
    main()

