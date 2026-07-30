from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, TypeVar
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .browser.probe import probe_page_nodes
from .browser.selectors import SelectorRegistry
from .browser.session import EdgeSession
from .config import Settings
from .db import session_scope
from .models import Project, Run
from .runtime import event_log, set_runtime
from .services.tasks import ensure_default_task
from .workflow import StopRequested, WorkflowControl, WorkflowEngine


logger = logging.getLogger("kydw.jobs")
T = TypeVar("T")


@dataclass(slots=True)
class JobHandle:
    thread: threading.Thread
    control: WorkflowControl


class JobManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._jobs: dict[int, JobHandle] = {}
        self._lock = threading.Lock()
        self._login_thread: threading.Thread | None = None
        self._probe_thread: threading.Thread | None = None
        self._probe_control: WorkflowControl | None = None
        self.login_status = "idle"
        self.login_message = ""
        self.probe_status = "idle"
        self.probe_message = ""
        self.probe_current_step = ""
        self.probe_current_url = ""
        self.probe_last_error = ""

    def start_main(self, task_id: int | None = None) -> int:
        return self._start_task(task_id, max_projects=None, run_mode="continuous")

    def start_validation_one(self, task_id: int | None = None) -> int:
        """Run one complete project through the production engine, then stop on the list page."""
        return self._start_task(task_id, max_projects=1, run_mode="validation_single")

    def _start_task(self, task_id: int | None, *, max_projects: int | None, run_mode: str) -> int:
        self._assert_idle()
        with session_scope() as session:
            task = ensure_default_task(session)
            selected_task_id = task_id or task.id
            resumable = {
                "pending", "running", "paused", "stopped", "waiting_login", "waiting_human",
                "safe_paused", "quota_paused", "local_quota_paused", "website_quota_paused", "failed", "filter_blocked",
            }
            run = session.scalar(
                select(Run)
                .where(Run.task_id == selected_task_id, Run.status.in_(resumable))
                .order_by(Run.id.desc())
                .limit(1)
            )
            action = "resume" if run else "new"
            if run is None:
                run = Run(
                    task_id=selected_task_id,
                    status="pending",
                    message="新任务：准备识别浏览器现场",
                    reveal_limit=self.settings.reveal_limit_per_run,
                    current_project_reveal_limit=self.settings.reveal_limit_per_run,
                )
                session.add(run)
                session.flush()
            else:
                is_legacy_local = run.status == "quota_paused" and any(token in (run.message or "") for token in ("配置", "configured", "保护线"))
                if run.status == "local_quota_paused" or is_legacy_local:
                    raise ValueError("任务停在本地解锁保护线，请点击“继续本次任务”增加本批额度")
                if run.status in {"website_quota_paused", "quota_paused"} and run.finished_at:
                    shanghai = ZoneInfo("Asia/Shanghai")
                    paused_at = run.finished_at
                    if paused_at.tzinfo is None:
                        paused_at = paused_at.replace(tzinfo=timezone.utc)
                    if paused_at.astimezone(shanghai).date() >= datetime.now(shanghai).date():
                        raise ValueError("联系方式额度任务今天已经暂停；请次日再点击启动任务从断点继续")
                    run.reveal_count = 0
                run.pause_requested = False
                run.stop_requested = False
                run.status = "pending"
                run.message = "智能续跑：正在识别浏览器现场和数据库断点"
                run.finished_at = None
                if not run.reveal_limit:
                    run.reveal_limit = self.settings.reveal_limit_per_run
            run.max_projects = max_projects
            run.run_mode = run_mode
            run_id = run.id
        event_log("信息", "采集", "crawl.start", "智能采集任务已启动", 运行编号=run_id, 任务ID=selected_task_id, 模式=action, 运行方式=run_mode, 项目上限=max_projects or "不限")
        set_runtime(mode="crawl", status="running", current_stage="state.detect", current_step="识别当前现场并选择续跑节点", control_released=False)
        self._start(run_id, None)
        return run_id

    def continue_local_limit(self, run_id: int) -> None:
        self._assert_idle()
        with session_scope() as session:
            run = session.get(Run, run_id)
            if not run:
                raise ValueError("运行记录不存在")
            is_legacy_local = run.status == "quota_paused" and any(token in (run.message or "") for token in ("配置", "configured", "保护线"))
            if run.status != "local_quota_paused" and not is_legacy_local:
                raise ValueError("当前任务不是本地保护暂停，不能使用此按钮")
            old_limit = run.current_project_reveal_limit or self.settings.reveal_limit_per_run
            run.current_project_reveal_limit = max(old_limit, run.current_project_reveal_count) + self.settings.reveal_limit_per_run
            run.status = "pending"
            run.pause_requested = False
            run.stop_requested = False
            run.finished_at = None
            run.message = f"人工继续当前项目：单项目解锁保护线由 {old_limit} 增加到 {run.current_project_reveal_limit}"
            new_limit = run.current_project_reveal_limit
        event_log("信息", "本地保护", "quota.local_continue", "人工确认继续当前项目", 运行编号=run_id, 新上限=new_limit)
        set_runtime(mode="crawl", status="running", current_stage="control.resume", current_step="从当前项目断点继续", reveal_limit=new_limit, control_released=False)
        self._start(run_id, None)

    def continue_website_quota_once(self, run_id: int) -> None:
        """Allow one human-authorized resume to verify whether a website quota prompt was genuine."""
        self._assert_idle()
        with session_scope() as session:
            run = session.get(Run, run_id)
            if not run:
                raise ValueError("运行记录不存在")
            is_legacy_local = run.status == "quota_paused" and any(token in (run.message or "") for token in ("配置", "configured", "保护线"))
            if run.status != "website_quota_paused" and not (run.status == "quota_paused" and not is_legacy_local):
                raise ValueError("当前任务没有停在网站额度提示，不能使用此按钮")
            run.status = "pending"
            run.pause_requested = False
            run.stop_requested = False
            run.finished_at = None
            run.message = "人工授权尝试继续一次，用于确认网站额度提示是否真实"
        event_log("警告", "网站额度", "quota.website_manual_continue", "人工授权在网站额度提示后尝试继续一次", 运行编号=run_id)
        set_runtime(mode="crawl", status="running", current_stage="control.resume", current_step="人工验证网站额度提示", control_released=False)
        self._start(run_id, None)

    def retry_projects(self, project_ids: list[int], task_id: int | None = None) -> int:
        if not project_ids:
            raise ValueError("请选择至少一个失败项目")
        self._assert_idle()
        with session_scope() as session:
            task = ensure_default_task(session)
            run = Run(
                task_id=task_id or task.id,
                status="pending",
                message="人工选择失败项目顺序重试",
                run_mode="retry_batch",
                target_project_ids_json=json.dumps(project_ids),
                reveal_limit=self.settings.reveal_limit_per_run,
                current_project_reveal_limit=self.settings.reveal_limit_per_run,
            )
            session.add(run)
            session.flush()
            run_id = run.id
        event_log("信息", "采集", "crawl.retry", "人工选择失败项目重试", 运行编号=run_id, 项目数=len(project_ids))
        set_runtime(mode="crawl", status="running", current_stage="crawl.retry", current_step="重试失败项目", control_released=False)
        self._start(run_id, project_ids)
        return run_id

    def recover_discovered_projects(self, project_ids: list[int], task_id: int | None = None) -> int:
        """Persist and run a manually selected queue of discovered/incomplete projects."""
        if not project_ids:
            raise ValueError("请至少选择一个待补采项目")
        self._assert_idle()
        with session_scope() as session:
            task = ensure_default_task(session)
            selected_task_id = task_id or task.id
            projects = session.scalars(select(Project).where(Project.id.in_(project_ids))).all()
            by_id = {project.id: project for project in projects}
            eligible: list[int] = []
            missing_url: list[str] = []
            for project_id in project_ids:
                project = by_id.get(project_id)
                if project is None or project.status == "completed":
                    continue
                if project.status not in {"discovered", "detail_read", "partial"}:
                    raise ValueError(f"项目“{project.name}”状态为 {project.status}，请在失败中心处理")
                if not project.url:
                    missing_url.append(project.name)
                    continue
                eligible.append(project_id)
            if missing_url:
                preview = "、".join(missing_url[:3])
                raise ValueError(f"所选项目缺少详情URL，无法直接补采：{preview}")
            if not eligible:
                raise ValueError("所选项目均已完成或不符合补采条件")
            run = Run(
                task_id=selected_task_id,
                status="pending",
                message=f"遗留项目补采队列：共 {len(eligible)} 项",
                run_mode="discovered_recovery",
                target_project_ids_json=json.dumps(eligible),
                reveal_limit=self.settings.reveal_limit_per_run,
                current_project_reveal_limit=self.settings.reveal_limit_per_run,
            )
            session.add(run)
            session.flush()
            run_id = run.id
        event_log("信息", "遗留补采", "recovery.queue", "人工选择遗留项目补采队列已保存", 运行编号=run_id, 项目数=len(eligible), 项目编号=eligible)
        set_runtime(mode="crawl", status="running", current_stage="recovery.start", current_step="启动遗留项目补采队列", control_released=False)
        self._start(run_id, eligible)
        return run_id

    def resume(self, run_id: int) -> None:
        self._assert_idle()
        with session_scope() as session:
            run = session.get(Run, run_id)
            if not run:
                raise ValueError("运行记录不存在")
            previous_status = run.status
            previous_finished_at = run.finished_at
            is_legacy_local = previous_status == "quota_paused" and any(token in (run.message or "") for token in ("配置", "configured", "保护线"))
            if previous_status == "local_quota_paused" or is_legacy_local:
                raise ValueError("本地保护暂停请使用“继续本次任务”按钮")
            if previous_status in {"website_quota_paused", "quota_paused"} and previous_finished_at:
                shanghai = ZoneInfo("Asia/Shanghai")
                if previous_finished_at.tzinfo is None:
                    previous_finished_at = previous_finished_at.replace(tzinfo=timezone.utc)
                paused_date = previous_finished_at.astimezone(shanghai).date()
                today = datetime.now(shanghai).date()
                if paused_date >= today:
                    raise ValueError("联系方式额度任务今天已经暂停；请次日再从断点继续，避免绕过当日额度保护")
                run.reveal_count = 0
                event_log("信息", "额度", "quota.reset", "检测到已跨自然日，已重置本次续跑的解锁计数", 运行编号=run_id, 上次暂停日期=paused_date, 当前日期=today)
            run.pause_requested = False
            run.stop_requested = False
            run.status = "pending"
            run.message = "正在重新接管浏览器并检测现场"
            run.finished_at = None
        event_log("信息", "控制", "control.resume", "从断点继续任务", 运行编号=run_id)
        set_runtime(mode="crawl", status="running", current_stage="control.resume", current_step="重新接管浏览器", control_released=False)
        self._start(run_id, None)

    def pause(self, run_id: int) -> None:
        with session_scope() as session:
            run = session.get(Run, run_id)
            if run:
                run.pause_requested = True
                run.status = "paused"
                run.message = "已请求暂停；自动化会在当前步骤结束后释放浏览器控制权"
        handle = self._jobs.get(run_id)
        if handle:
            handle.control.pause.set()
        event_log("警告", "控制", "control.pause", "已请求暂停并释放控制", 运行编号=run_id)
        set_runtime(status="paused", current_stage="control.pause", current_step="等待当前步骤结束后暂停")

    def stop(self, run_id: int) -> None:
        with session_scope() as session:
            run = session.get(Run, run_id)
            if run:
                run.stop_requested = True
                run.status = "stopped"
                run.message = "已请求停止；自动化会释放浏览器控制权"
        handle = self._jobs.get(run_id)
        if handle:
            handle.control.stop.set()
        event_log("警告", "控制", "control.stop", "已请求停止任务", 运行编号=run_id)
        set_runtime(status="stopped", current_stage="control.stop", current_step="等待当前步骤结束后停止")

    def terminate_automation(self) -> None:
        for handle in list(self._jobs.values()):
            handle.control.stop.set()
        if self._probe_control:
            self._probe_control.stop.set()
        with session_scope() as session:
            running = session.scalars(select(Run).where(Run.status.in_(["pending", "running", "paused"]))).all()
            for run in running:
                run.stop_requested = True
                run.status = "stopped"
                run.message = "已终结自动化；浏览器控制权已释放或即将释放"
        if self.probe_status == "running":
            self.probe_status = "stopped"
            self.probe_message = "已终结探测；自动化控制权已释放或即将释放"
        event_log("警告", "控制", "control.terminate", "已终结当前自动化控制")
        set_runtime(status="stopped", current_stage="control.terminate", current_step="终结自动化", control_released=True)

    def start_login(self) -> None:
        self._assert_idle()
        if self.login_status == "waiting":
            return
        thread = threading.Thread(target=self._manual_login_worker, name="kydw-login", daemon=True)
        self._login_thread = thread
        self.login_status = "starting"
        event_log("信息", "登录", "login.start", "人工登录流程已启动")
        set_runtime(mode="login", status="running", current_stage="login.open", current_step="等待人工登录", control_released=False)
        thread.start()

    def start_probe(self) -> None:
        self._assert_idle()
        if self.probe_status == "running":
            return
        self._probe_control = WorkflowControl.create()
        self.probe_status = "running"
        self.probe_message = "正在探测页面节点"
        self.probe_current_step = "starting"
        self.probe_current_url = ""
        self.probe_last_error = ""
        event_log("信息", "探测", "probe.start", "页面节点探测已启动")
        set_runtime(mode="probe", status="running", current_stage="probe.start", current_step="启动节点探测", control_released=False)
        thread = threading.Thread(target=self._probe_worker, args=(self._probe_control,), name="kydw-probe", daemon=True)
        self._probe_thread = thread
        thread.start()

    def pause_probe(self) -> None:
        if self._probe_control:
            self._probe_control.pause.set()
        if self.probe_status == "running":
            self.probe_status = "paused"
            self.probe_message = "已请求暂停探测；当前步骤结束后释放浏览器控制权"
        event_log("警告", "探测", "probe.pause", "已请求暂停探测")
        set_runtime(status="paused", current_stage="probe.pause", current_step="等待探测暂停")

    def stop_probe(self) -> None:
        if self._probe_control:
            self._probe_control.stop.set()
        if self.probe_status == "running":
            self.probe_status = "stopped"
            self.probe_message = "已请求停止探测；当前步骤结束后释放浏览器控制权"
        event_log("警告", "探测", "probe.stop", "已请求停止探测")
        set_runtime(status="stopped", current_stage="probe.stop", current_step="等待探测停止")

    def _start(self, run_id: int, project_ids: list[int] | None) -> None:
        with self._lock:
            control = WorkflowControl.create()
            engine = WorkflowEngine(self.settings, control)
            thread = threading.Thread(
                target=engine.execute,
                args=(run_id, project_ids),
                name=f"kydw-run-{run_id}",
                daemon=True,
            )
            self._jobs[run_id] = JobHandle(thread, control)
            thread.start()

    def _assert_idle(self) -> None:
        with self._lock:
            self._jobs = {run_id: handle for run_id, handle in self._jobs.items() if handle.thread.is_alive()}
            if self._jobs:
                raise RuntimeError("当前已有浏览器任务运行，请先暂停或停止")
            if self._login_thread and self._login_thread.is_alive():
                raise RuntimeError("当前正在进行人工登录，请先完成或等待超时")
            if self._probe_thread and self._probe_thread.is_alive():
                raise RuntimeError("当前正在探测节点，请等待探测结束或先停止探测")

    def active_run_ids(self) -> list[int]:
        """Return actual live worker ids instead of inferring activity from run numbering."""
        with self._lock:
            self._jobs = {run_id: handle for run_id, handle in self._jobs.items() if handle.thread.is_alive()}
            return list(self._jobs)

    def _manual_login_worker(self) -> None:
        self.login_status = "waiting"
        self.login_message = "请在弹出的 Edge 中输入验证码/手机号验证并登录"
        try:
            registry = SelectorRegistry()
            with EdgeSession(self.settings, registry) as edge:
                assert edge.page is not None
                page = edge.page
                if self._verify_site_login(page, registry):
                    self.login_status = "ready"
                    self.login_message = "登录状态仍然有效，会话已保存；自动化控制已释放"
                    set_runtime(status="ready", current_stage="control.release", current_step="登录有效，控制已释放", control_released=True)
                    event_log("信息", "登录", "login.ready", "登录状态仍然有效，会话已保存")
                    return
                try:
                    current_host = urlparse(page.url).hostname
                except ValueError:
                    current_host = None
                if current_host not in {"keyscoops.com", "www.keyscoops.com"}:
                    event_log("信息", "登录保护", "login.navigation.once", "人工登录入口仅打开一次网站首页", 原URL=page.url)
                    page.goto(registry.site["home_url"], wait_until="domcontentloaded")
                    page.wait_for_timeout(1500)
                else:
                    event_log("信息", "登录保护", "login.navigation.skip", "浏览器已在网站内，保留当前登录/验证现场，不刷新页面", URL=page.url)
                set_runtime(current_stage="login.open", current_step="等待人工完成验证码/手机号验证", current_url=page.url)
                event_log("警告", "登录", "login.open", "等待人工完成验证码/手机号验证", URL=page.url)
                username = page.get_by_placeholder("请输入用户名", exact=True)
                password = page.get_by_placeholder("请输入密码", exact=True)
                if username.count() == 1 and self.settings.keyscoops_username:
                    username.fill(self.settings.keyscoops_username)
                if password.count() == 1 and self.settings.keyscoops_password:
                    password.fill(self.settings.keyscoops_password)
                deadline = time.time() + 600
                last_poll_log = 0.0
                while time.time() < deadline:
                    if page.get_by_placeholder("请输入用户名", exact=True).count() == 0:
                        if self._verify_site_login(page, registry):
                            self.login_status = "ready"
                            self.login_message = "登录成功，会话已保存；自动化控制已释放"
                            set_runtime(status="ready", current_stage="control.release", current_step="登录成功，控制已释放", current_url=page.url, control_released=True)
                            event_log("信息", "登录", "login.ready", "登录成功，会话已保存", URL=page.url)
                            return
                        if time.time() - last_poll_log >= 15:
                            event_log("信息", "登录保护", "login.poll", "原地等待人工完成登录/手机号验证，不导航、不刷新、不提交", URL=page.url)
                            last_poll_log = time.time()
                    page.wait_for_timeout(1000)
                self.login_status = "timeout"
                self.login_message = "等待人工登录超时，请重新发起"
                set_runtime(status="waiting_human", current_stage="login.timeout", current_step="人工登录超时", control_released=True)
                event_log("警告", "登录", "login.timeout", "等待人工登录超时")
        except Exception as exc:
            self.login_status = "failed"
            self.login_message = str(exc)
            set_runtime(status="failed", current_stage="login.failed", current_step="人工登录失败", message=str(exc), control_released=True)
            event_log("错误", "登录", "login.failed", "人工登录流程失败", 原因=str(exc))
            logger.exception("人工登录流程失败")

    @staticmethod
    def _verify_site_login(page, registry: SelectorRegistry) -> bool:
        return EdgeSession.verify_login(page, registry, navigate_home=False)

    def _probe_worker(self, control: WorkflowControl) -> None:
        try:
            registry = SelectorRegistry()
            with EdgeSession(self.settings, registry) as edge:
                page = self._probe_step(control, "login.verify", "验证登录状态", lambda: edge.ensure_login(interactive=False))
                self.probe_current_url = page.url
                with session_scope() as session:
                    results = self._probe_step(
                        control,
                        "probe.engineering",
                        "探测工程信息页节点",
                        lambda: probe_page_nodes(session, page, registry, "engineering"),
                    )
                    advanced = self._probe_step(
                        control,
                        "probe.filter.open",
                        "打开高级筛选",
                        lambda: registry.resolve(page, "engineering", "advanced_filter").locator,
                    )
                    advanced.click()
                    page.wait_for_timeout(500)
                    self._probe_checkpoint(control)
                    self.probe_current_url = page.url
                    dialog = self._probe_step(
                        control,
                        "probe.filter.dialog",
                        "定位高级筛选弹窗",
                        lambda: registry.resolve(page, "advanced_filter", "dialog").locator,
                    )
                    results.extend(probe_page_nodes(session, page, registry, "advanced_filter", only={"dialog"}))
                    self._probe_checkpoint(control)
                    set_runtime(current_stage="probe.filter", current_step="探测高级筛选条件节点", current_url=page.url)
                    event_log("信息", "探测", "probe.filter", "正在探测高级筛选条件节点", URL=page.url)
                    results.extend(probe_page_nodes(session, page, registry, "advanced_filter", scope=dialog, exclude={"dialog"}))
                    self._probe_checkpoint(control)
                    close = dialog.locator("a.ivu-modal-close, button.el-dialog__headerbtn")
                    if close.count() == 1:
                        close.click()
                    project = session.scalar(select(Project).where(Project.url.is_not(None)).order_by(Project.id))
                    if project and project.url and edge.context:
                        detail = edge.context.new_page()
                        keep_open = False
                        try:
                            self.probe_current_step = "detail_page"
                            set_runtime(current_stage="probe.detail", current_step="打开样例详情页", current_project=project.name, current_project_url=project.url)
                            event_log("信息", "探测", "probe.detail", "正在打开样例详情页", 项目=project.name, URL=project.url)
                            detail.goto(project.url, wait_until="domcontentloaded")
                            self.probe_current_url = detail.url
                            set_runtime(current_url=detail.url)
                            self._probe_checkpoint(control)
                            results.extend(probe_page_nodes(session, detail, registry, "detail"))
                        except StopRequested:
                            keep_open = True
                            raise
                        finally:
                            if not keep_open:
                                detail.close()
                failed = [row for row in results if row["status"] in {"failed", "missing"}]
                self.probe_status = "ready" if not failed else "warning"
                self.probe_message = f"已检查 {len(results)} 个节点，异常 {len(failed)} 个；自动化控制已释放"
                self.probe_current_step = "finished"
                set_runtime(status=self.probe_status, current_stage="control.release", current_step="探测完成，控制已释放", control_released=True)
                event_log("信息", "探测", "probe.finish", "节点探测完成", 节点数=len(results), 异常数=len(failed))
        except StopRequested:
            self.probe_status = "stopped" if control.stop.is_set() else "paused"
            self.probe_message = "探测已按人工指令停止；自动化控制已释放"
            set_runtime(status=self.probe_status, current_stage="control.release", current_step="探测已停止，控制已释放", control_released=True)
            event_log("警告", "探测", "probe.stop", "探测已按人工指令停止")
        except Exception as exc:
            self.probe_status = "failed"
            self.probe_message = f"{exc}; automation control released"
            self.probe_last_error = str(exc)
            set_runtime(status="failed", current_stage="probe.failed", current_step="探测失败", message=str(exc), control_released=True)
            event_log("错误", "探测", "probe.failed", "页面节点探测失败", 原因=str(exc))
            logger.exception("页面节点探测失败")

    def _probe_step(self, control: WorkflowControl, stage: str, step: str, fn: Callable[[], T]) -> T:
        self._probe_checkpoint(control)
        self.probe_current_step = stage
        set_runtime(mode="probe", status="running", current_stage=stage, current_step=step)
        event_log("信息", "探测", stage, step)
        result = fn()
        self._probe_checkpoint(control)
        return result

    def _probe_checkpoint(self, control: WorkflowControl) -> None:
        if control.stop.is_set() or control.pause.is_set():
            raise StopRequested()
