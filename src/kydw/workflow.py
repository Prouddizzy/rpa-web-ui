from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Page
from sqlalchemy import select
from sqlalchemy.orm import Session

from .browser.evidence import save_evidence
from .browser.filter_guard import FilterGuard, FilterMismatchError
from .browser.selectors import SelectorError, SelectorRegistry
from .browser.session import EdgeSession, HumanActionRequired
from .config import Settings, get_settings
from .db import SessionLocal
from .domain import FilterDefinition, is_valid_phone, normalize_phone, normalize_project_name
from .models import Contact, FilterTask, Project, ProjectAttempt, ProjectStatusEvent, RevealAction, Run
from .runtime import event_log, set_runtime


logger = logging.getLogger("kydw.workflow")


class QuotaReached(RuntimeError):
    pass


class LocalRevealLimitReached(QuotaReached):
    pass


class WebsiteQuotaReached(QuotaReached):
    pass


class ValidationCycleComplete(RuntimeError):
    pass


class StopRequested(RuntimeError):
    pass


class RevealDisabled(RuntimeError):
    pass


class ProjectNeedsHuman(RuntimeError):
    """A project page is not safe to close or skip automatically."""

    pass


@dataclass(slots=True)
class WorkflowControl:
    pause: threading.Event
    stop: threading.Event

    @classmethod
    def create(cls) -> "WorkflowControl":
        return cls(threading.Event(), threading.Event())


@dataclass(slots=True)
class PageProjectCandidate:
    project: Project
    link_index: int


class WorkflowEngine:
    def __init__(self, settings: Settings | None = None, control: WorkflowControl | None = None) -> None:
        self.settings = settings or get_settings()
        self.registry = SelectorRegistry()
        self.control = control or WorkflowControl.create()
        self._active_context = None
        self._next_keepalive_at = time.monotonic() + random.randint(300, 600)

    def execute(self, run_id: int, retry_project_ids: list[int] | None = None) -> None:
        with SessionLocal() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise ValueError(f"run not found: {run_id}")
            task = session.get(FilterTask, run.task_id)
            if task is None:
                raise ValueError(f"filter task not found: {run.task_id}")
            definition = FilterDefinition(**json.loads(task.definition_json))
            run.status = "running"
            run.started_at = datetime.now(timezone.utc)
            run.stop_requested = False
            run.pause_requested = False
            if retry_project_ids is None and run.run_mode in {"retry_batch", "discovered_recovery"}:
                try:
                    retry_project_ids = [int(item) for item in json.loads(run.target_project_ids_json or "[]")]
                except (TypeError, ValueError, json.JSONDecodeError):
                    retry_project_ids = []
            session.commit()
            set_runtime(
                mode="crawl",
                status="running",
                current_stage="crawl.start",
                current_step="采集任务启动",
                current_url="",
                current_page=None,
                current_page_item_index=None,
                current_page_item_total=None,
                current_project="",
                current_project_url="",
                current_contact_index=None,
                current_contact_total=None,
                current_contact_name="",
                current_contact_phone="",
                current_company="",
                current_company_count=None,
                page_completed_count=0,
                page_pending_count=0,
                last_result_name="",
                last_result_phone="",
                last_result_status="",
                action_started_at="",
                action_duration_ms=0,
                message="",
                reveal_count=run.current_project_reveal_count,
                reveal_limit=run.current_project_reveal_limit or self.settings.reveal_limit_per_run,
                login_ok=False,
                filter_ok=False,
                control_released=False,
            )
            event_log("信息", "采集", "crawl.start", "采集 Worker 已启动", 运行编号=run_id, 运行方式=run.run_mode, 队列项目数=len(retry_project_ids or []))
            try:
                with EdgeSession(self.settings, self.registry) as edge:
                    self._active_context = edge.context
                    list_page = edge.ensure_login(interactive=False)
                    set_runtime(login_ok=True, current_url=list_page.url)
                    guard = FilterGuard(self.registry, definition)
                    if retry_project_ids:
                        self._execute_retry_batch(session, run, list_page, guard, retry_project_ids)
                    elif run.run_mode in {"retry_batch", "discovered_recovery"}:
                        raise ValueError("补采/重试队列为空")
                    else:
                        self._execute_main(session, run, task, list_page, guard)
                run.status = "completed"
                run.message = "completed; automation control released"
                run.finished_at = datetime.now(timezone.utc)
                set_runtime(status="completed", current_stage="crawl.summary", current_step="采集完成，控制已释放", control_released=True)
                event_log("信息", "采集", "crawl.completed", "采集任务完成", 运行编号=run_id, 成功=run.success_count, 失败=run.failure_count)
            except ProjectNeedsHuman as exc:
                run.status = "waiting_human"
                run.message = f"{exc}; project page retained; automation control released"
                set_runtime(status="waiting_human", current_stage="detail.wait", current_step="项目详情需要人工检查，页面已保留", message=str(exc), control_released=True)
                event_log("错误", "详情", "waiting_human", "项目详情异常，已暂停整个任务并保留页面", 原因=str(exc), 项目=run.current_project, 断点页=run.current_page)
            except HumanActionRequired as exc:
                run.status = "waiting_login"
                run.message = f"{exc}; automation control released"
                set_runtime(status="waiting_login", current_stage="login.verify", current_step="等待人工恢复登录后从断点继续", message=str(exc), control_released=True)
                event_log("警告", "登录", "waiting_login", "登录态需要人工处理，自动化控制已释放", 原因=str(exc), 断点页=run.current_page)
            except LocalRevealLimitReached as exc:
                run.status = "local_quota_paused"
                run.message = f"{exc}; automation control released"
                set_runtime(status="local_quota_paused", current_stage="contact.reveal", current_step="本地保护暂停，可人工继续", message=str(exc), control_released=True)
                event_log(
                    "警告", "本地保护", "quota.local_paused", "达到单项目保护线，等待人工检查后决定是否继续",
                    原因=str(exc), 项目=run.current_project, 当前项目已操作=run.current_project_reveal_count,
                    单项目上限=run.current_project_reveal_limit, 任务累计=run.reveal_count,
                )
            except WebsiteQuotaReached as exc:
                run.status = "website_quota_paused"
                run.message = f"{exc}; automation control released"
                set_runtime(status="website_quota_paused", current_stage="contact.reveal", current_step="网站额度已达上限", message=str(exc), control_released=True)
                event_log("警告", "网站额度", "quota.website_paused", "网站明确提示额度达到限制，已停止当日解锁", 原因=str(exc), 已解锁=run.reveal_count)
            except ValidationCycleComplete as exc:
                run.status = "paused"
                run.message = str(exc)
                set_runtime(status="paused", current_stage="list.discover", current_step="单次顺序执行已完成一个项目", message=str(exc), control_released=True)
                event_log("信息", "流程验证", "validation.completed", "单次顺序执行已完成一个项目闭环并返回列表", 运行编号=run.id, 项目=run.current_project)
            except RevealDisabled as exc:
                run.status = "safe_paused"
                run.message = f"{exc}; automation control released"
                set_runtime(status="safe_paused", current_stage="contact.reveal", current_step="安全暂停，未开启解锁", message=str(exc), control_released=True)
                event_log("警告", "安全暂停", "safe_paused", "未开启付费解锁，未消耗额度", 原因=str(exc))
            except StopRequested:
                run.status = "stopped" if self.control.stop.is_set() else "paused"
                run.message = "manual pause/stop requested; automation control released"
                set_runtime(status=run.status, current_stage="control.release", current_step="人工暂停/停止，控制已释放", control_released=True)
                event_log("警告", "控制", "control.stop", "任务已按人工指令暂停/停止", 状态=run.status)
            except FilterMismatchError as exc:
                run.status = "waiting_human"
                run.message = f"{exc}; filter state needs manual confirmation; automation control released"
                set_runtime(status="waiting_human", current_stage="filter.verify", current_step="筛选状态需要人工确认", message=str(exc), control_released=True)
                event_log("错误", "筛选", "filter.verify", "筛选安全检查失败，等待人工确认", 原因=str(exc))
                logger.exception("filter guard blocked the run")
            except Exception as exc:
                run.status = "failed"
                run.message = str(exc)
                set_runtime(status="failed", current_stage="crawl.failed", current_step="采集失败", message=str(exc), control_released=True)
                event_log("错误", "采集", "crawl.failed", "采集任务失败", 原因=str(exc))
                logger.exception("workflow failed")
            finally:
                self._active_context = None
                if run.status not in {"running", "pending"} and run.finished_at is None:
                    run.finished_at = datetime.now(timezone.utc)
                session.commit()

    def _execute_main(self, session: Session, run: Run, task: FilterTask, list_page: Page, guard: FilterGuard) -> None:
        set_runtime(current_stage="filter.verify", current_step="打开工程信息并检查筛选条件", current_url=list_page.url)
        event_log("信息", "筛选", "filter.verify", "正在检查当前工程信息页筛选条件", URL=list_page.url)
        self._assert_session_active(list_page, "filter.verify")
        verification = guard.inspect_existing(list_page)
        if not verification.ok:
            event_log("警告", "筛选", "filter.apply", "当前筛选不匹配，准备重新应用筛选", 差异=verification.differences)
            set_runtime(current_stage="filter.apply", current_step="重新应用高级筛选", current_url=list_page.url)
            verification = guard.apply_and_verify(list_page)
        task.last_verified_json = verification.as_json()
        session.commit()
        event_log("信息", "筛选", "filter.verify", "筛选条件校验通过", URL=list_page.url)
        set_runtime(login_ok=True, filter_ok=True, current_step="筛选条件正确，准备盘点项目列表")
        saved_page = max(run.current_page or 1, 1)
        visible_page = self._visible_page_number(list_page)
        page_number = visible_page or 1
        event_log("信息", "状态路由", "list.page_detect", "已识别列表当前页和数据库断点", 浏览器页=visible_page or "未知", 数据库断点页=saved_page)
        if saved_page > page_number:
            event_log("信息", "断点", "list.resume", "浏览器页落后于数据库断点，正在恢复", 当前页=page_number, 目标页=saved_page)
            for current in range(page_number, saved_page):
                self._checkpoint(run, session)
                if not self._go_next_page(list_page):
                    raise RuntimeError(f"恢复断点失败：第 {current} 页没有可用下一页按钮")
            page_number = saved_page
        elif visible_page and visible_page > saved_page:
            run.current_page = visible_page
            session.commit()
            event_log("信息", "断点", "list.resume", "浏览器现场比数据库断点更靠后，采用浏览器当前页继续", 当前页=visible_page)
        cycle_start_processed = run.processed_count
        while True:
            self._checkpoint(run, session)
            self._assert_session_active(list_page, "list.discover")
            set_runtime(current_stage="list.discover", current_step="读取项目列表", current_page=page_number, current_url=list_page.url)
            event_log("信息", "列表", "list.discover", "正在读取项目列表", 页码=page_number, URL=list_page.url)
            page_verification = guard.inspect_summary(list_page)
            if not page_verification.ok:
                event_log("警告", "筛选", "filter.summary", "列表页筛选摘要异常，准备执行一次完整弹窗复核", 页码=page_number, 差异=page_verification.differences)
                page_verification = guard.inspect_existing(list_page)
                if not page_verification.ok:
                    raise FilterMismatchError(f"page {page_number} filter drift: {page_verification.differences}")
            else:
                event_log("信息", "筛选", "filter.summary", "列表页筛选摘要校验通过（未打开高级筛选）", 页码=page_number, 可见金额数=len(page_verification.observed.get("visible_investments_wan", [])))
            task.last_verified_json = page_verification.as_json()
            session.commit()
            if page_verification.observed.get("investment_verified_by") == "unverified":
                event_log("警告", "筛选", "filter.amount_unverified", "投资金额暂时无法从条件标签或列表列读取，按业务约定降级放行", 页码=page_number, 期望下限万=guard.definition.investment_min)
            event_log(
                "信息", "筛选", "filter.snapshot", "当前筛选条件快照已保存",
                页码=page_number, 筛选签名=task.signature,
                页面条件=page_verification.observed.get("summary_snapshot", {}),
                条件标签=page_verification.observed.get("summary_items", []),
                金额校验来源=page_verification.observed.get("investment_verified_by", "dialog"),
            )
            items = self._discover_projects(session, list_page, task.signature, page_number)
            completed_on_page = sum(1 for item in items if item.project.status == "completed")
            set_runtime(
                current_page=page_number,
                current_page_item_total=len(items),
                page_completed_count=completed_on_page,
                page_pending_count=max(len(items) - completed_on_page, 0),
                current_step=f"第{page_number}页盘点完成：已采{completed_on_page}，待采{max(len(items) - completed_on_page, 0)}",
            )
            event_log("信息", "列表", "list.discover", "当前页项目发现完成", 页码=page_number, 数量=len(items))
            for item_index, candidate in enumerate(items, start=1):
                project = candidate.project
                self._checkpoint(run, session)
                run.current_project = project.name
                session.commit()
                set_runtime(
                    current_stage="detail.open",
                    current_step="处理当前项目",
                    current_page=page_number,
                    current_page_item_index=item_index,
                    current_page_item_total=len(items),
                    current_project=project.name,
                    current_project_url=project.url or "",
                )
                event_log("信息", "项目", "detail.open", "准备处理项目", 页码=page_number, 序号=f"{item_index}/{len(items)}", 项目=project.name, URL=project.url)
                if project.status == "completed":
                    event_log("信息", "项目", "result.skip", "跳过已完成项目", 项目=project.name)
                    continue
                if project.status == "failed":
                    failed_in_run = session.scalar(
                        select(ProjectAttempt.id).where(
                            ProjectAttempt.run_id == run.id,
                            ProjectAttempt.project_id == project.id,
                            ProjectAttempt.status == "failed",
                        ).limit(1)
                    )
                    if failed_in_run:
                        event_log("警告", "项目", "result.skip_failed", "项目本次运行已经失败，不在同一运行中重复循环；下次运行或人工补采可重试", 项目=project.name)
                        continue
                set_runtime(current_stage="contact.reveal_guard", current_step="付费解锁前轻量复核筛选摘要")
                event_log("信息", "安全门", "contact.reveal_guard", "只读复核筛选摘要后再允许联系TA（不打开高级筛选）", 项目=project.name)
                guard.assert_safe_before_reveal(list_page)
                self._process_with_retry(session, run, project, list_page=list_page, link_index=candidate.link_index)
                if not list_page.is_closed():
                    list_page.bring_to_front()
                    self._assert_session_active(list_page, "detail.return_list")
                    event_log("信息", "详情", "detail.return_list", "项目处理结束，已关闭详情并重新激活筛选列表", 项目=project.name, 页码=page_number)
                completed_on_page += 1 if project.status == "completed" else 0
                set_runtime(
                    page_completed_count=completed_on_page,
                    page_pending_count=max(len(items) - completed_on_page, 0),
                    last_result_status=project.status,
                )
                self._pace(list_page, "project.next", self.settings.project_delay_min_ms, self.settings.project_delay_max_ms)
                if run.max_projects and run.processed_count - cycle_start_processed >= run.max_projects:
                    # 详情页已经在 _process_project finally 中关闭；停在原列表并盘点下一待采项。
                    guard.assert_safe_before_reveal(list_page)
                    self._discover_projects(session, list_page, task.signature, page_number)
                    raise ValidationCycleComplete("已完整处理 1 个项目并返回列表；下一待采项目已盘点但未打开")
            run.current_page = page_number
            session.commit()
            if not self._go_next_page(list_page):
                event_log("信息", "列表", "list.next_page", "已到最后一页", 当前页=page_number)
                break
            page_number += 1
            run.current_page = page_number
            session.commit()

    def _execute_retry_batch(
        self,
        session: Session,
        run: Run,
        list_page: Page,
        guard: FilterGuard,
        project_ids: list[int],
    ) -> None:
        is_recovery = run.run_mode == "discovered_recovery"
        category = "遗留补采" if is_recovery else "重试"
        stage_prefix = "recovery" if is_recovery else "retry"
        set_runtime(current_stage=f"{stage_prefix}.start", current_step=f"{category}队列登录状态检查", current_url=list_page.url)
        event_log("信息", category, f"{stage_prefix}.start", f"人工选择{category}队列开始", 项目数=len(project_ids))
        self._assert_session_active(list_page, "retry.start")
        event_log("信息", category, f"{stage_prefix}.direct_url", "按数据库已保存 URL 直接处理，不重新操作高级筛选", 项目数=len(project_ids))
        projects = session.scalars(select(Project).where(Project.id.in_(project_ids))).all()
        by_id = {project.id: project for project in projects}
        for index, project_id in enumerate(project_ids, start=1):
            self._checkpoint(run, session)
            project = by_id.get(project_id)
            if project is None:
                event_log("警告", category, f"{stage_prefix}.skip", "队列项目不存在，已跳过", 项目编号=project_id)
                continue
            if project.status == "completed":
                event_log("信息", category, f"{stage_prefix}.skip", "项目已被其他流程补全，队列自动跳过", 项目=project.name)
                continue
            run.current_project = project.name
            session.commit()
            set_runtime(
                current_stage="detail.open",
                current_step=f"{category}当前项目",
                current_page_item_index=index,
                current_page_item_total=len(project_ids),
                current_project=project.name,
                current_project_url=project.url or "",
            )
            event_log("信息", category, f"{stage_prefix}.project", f"准备{category}项目", 序号=f"{index}/{len(project_ids)}", 项目=project.name, 原状态=project.status, URL=project.url)
            self._process_with_retry(session, run, project)
            if not list_page.is_closed():
                list_page.bring_to_front()
                self._assert_session_active(list_page, f"{stage_prefix}.return")
                event_log("信息", category, f"{stage_prefix}.return", "项目处理结束，已关闭详情页并返回补采队列", 序号=f"{index}/{len(project_ids)}", 项目=project.name)
                self._pace(list_page, f"{stage_prefix}.next", self.settings.project_delay_min_ms, self.settings.project_delay_max_ms)

    def _discover_projects(self, session: Session, page: Page, signature: str, page_number: int) -> list[PageProjectCandidate]:
        node = self.registry.resolve(page, "engineering", "project_links")
        entries: list[tuple[int, str, str]] = []
        for index in range(node.count):
            link = node.locator.nth(index)
            name = clean_project_title(link.inner_text().strip())
            if not name:
                continue
            normalized = normalize_project_name(name)
            entries.append((index, name, normalized))

        normalized_names = [entry[2] for entry in entries]
        existing = session.scalars(
            select(Project).where(Project.normalized_name.in_(normalized_names))
        ).all() if normalized_names else []
        by_name = {project.normalized_name: project for project in existing}
        projects: list[PageProjectCandidate] = []
        created_count = 0
        for index, name, normalized in entries:
            project = by_name.get(normalized)
            if project is None:
                project = Project(
                    name=name,
                    normalized_name=normalized,
                    status="discovered",
                    last_filter_signature=signature,
                )
                session.add(project)
                session.flush()
                session.add(ProjectStatusEvent(project_id=project.id, run_id=None, from_status=None, to_status="discovered", reason=f"第{page_number}页批量发现"))
                by_name[normalized] = project
                created_count += 1
            else:
                project.last_filter_signature = signature
            decision = "complete_skip" if project.status == "completed" else "need_detail"
            event_log(
                "信息", "列表", "list.dedupe", "列表项目去重判断",
                页码=page_number, 序号=index + 1, 项目=name, 本地项目编号=project.id,
                结论=decision, 原因="项目联系人已完整" if project.status == "completed" else "新项目或联系人尚未全部补全",
            )
            if project.status == "completed":
                projects.append(PageProjectCandidate(project=project, link_index=index))
                continue
            projects.append(PageProjectCandidate(project=project, link_index=index))
        session.commit()
        event_log(
            "信息", "列表", "list.dedupe", "本页去重完成",
            页码=page_number, 项目数=len(projects),
            新发现=created_count,
            可跳过=sum(1 for item in projects if item.project.status == "completed"),
            待进入详情=sum(1 for item in projects if item.project.status != "completed"),
        )
        return projects

    def _go_next_page(self, page: Page) -> bool:
        self._assert_session_active(page, "list.next_page")
        node = self.registry.resolve(page, "engineering", "next_page")
        if node.count != 1 or not node.locator.is_enabled() or not node.locator.is_visible():
            return False
        current = ""
        names = page.locator("tbody.ivu-table-tbody p.project-name")
        if names.count():
            current = names.first.inner_text().strip()
        set_runtime(current_stage="list.next_page", current_step="进入下一页", current_url=page.url)
        event_log("信息", "列表", "list.next_page", "正在点击下一页", 当前首项目=current)
        self._pace(page, "list.next_page.before", self.settings.action_delay_min_ms, self.settings.action_delay_max_ms)
        node.locator.click()
        try:
            if current:
                page.wait_for_function(
                    "old => (document.querySelector('tbody.ivu-table-tbody p.project-name')?.innerText || '').trim() !== old",
                    current,
                    timeout=12_000,
                )
            else:
                page.wait_for_timeout(1800)
        except Exception:
            page.wait_for_timeout(1800)
        self._assert_session_active(page, "list.next_page")
        self._pace(page, "list.next_page.ready", self.settings.project_delay_min_ms, self.settings.project_delay_max_ms)
        return True

    @staticmethod
    def _visible_page_number(page: Page) -> int | None:
        candidates = page.locator(".ivu-page-item-active, li[aria-current='page'], .el-pager li.is-active")
        for index in range(candidates.count()):
            try:
                value = candidates.nth(index).inner_text(timeout=800).strip()
                if value.isdigit():
                    return int(value)
            except Exception:
                continue
        return None

    def _assert_session_active(self, page: Page, stage: str) -> None:
        text = page.locator("body").inner_text(timeout=10_000)
        markers = [
            "登录已过期", "用户未登录", "请先登录", "当前账号已在其他设备登录", "异常登录提示",
        ]
        matched = next((marker for marker in markers if marker in text), "")
        if matched or page.get_by_placeholder("请输入密码", exact=True).count() > 0:
            screenshot, snapshot = save_evidence(page, self.settings, f"session-expired-{stage}")
            set_runtime(status="waiting_login", current_stage="login.verify", current_step="登录态失效，等待人工登录", current_url=page.url)
            event_log(
                "警告", "登录", "login.expired", "运行中检测到登录态失效，已保存现场证据",
                所在节点=stage, 提示=matched or "登录表单", URL=page.url, 截图=screenshot, 快照=snapshot,
            )
            raise HumanActionRequired(f"运行中登录态失效（{matched or '登录表单'}），请人工登录后从断点继续")
        self._maybe_keepalive(page, stage)

    def _maybe_keepalive(self, page: Page, stage: str) -> None:
        """Lightly activate the page every 5-10 minutes only while this worker owns CDP."""
        now = time.monotonic()
        if now < self._next_keepalive_at:
            return
        viewport = page.viewport_size or {"width": 1280, "height": 720}
        x = random.randint(80, max(80, int(viewport["width"]) - 80))
        y = random.randint(80, max(80, int(viewport["height"]) - 80))
        page.mouse.move(x, y, steps=random.randint(2, 5))
        page.keyboard.press("Shift")
        interval = random.randint(300, 600)
        self._next_keepalive_at = now + interval
        event_log(
            "信息", "会话保活", "session.keepalive", "运行中长间隔轻量激活页面，不刷新、不跳转",
            所在节点=stage, URL=page.url, 下次间隔秒=interval,
        )

    def _process_with_retry(
        self,
        session: Session,
        run: Run,
        project: Project,
        *,
        list_page: Page | None = None,
        link_index: int | None = None,
    ) -> None:
        if run.current_project_id != project.id:
            run.current_project_id = project.id
            run.current_project_reveal_count = 0
            run.current_project_reveal_limit = self.settings.reveal_limit_per_run
            session.commit()
            event_log(
                "信息", "本地保护", "quota.project_reset", "切换项目并初始化单项目解锁保护",
                项目=project.name, 单项目上限=run.current_project_reveal_limit,
            )
        for attempt_no in (1, 2):
            attempt = ProjectAttempt(
                run_id=run.id,
                project_id=project.id,
                status="running",
                stage="open_detail",
                attempt_no=attempt_no,
            )
            session.add(attempt)
            session.commit()
            try:
                set_runtime(
                    current_stage="detail.open",
                    current_step="打开项目详情",
                    current_project=project.name,
                    current_project_url=project.url or "",
                    attempt_no=attempt_no,
                )
                event_log("信息", "详情", "detail.open", "开始处理项目详情", 项目=project.name, URL=project.url, 尝试=f"{attempt_no}/2")
                self._process_project(session, run, project, attempt, list_page=list_page, link_index=link_index)
                attempt.status = "completed"
                run.processed_count += 1
                run.success_count += 1
                session.commit()
                event_log("信息", "结果", "result.save", "项目处理完成", 项目=project.name, 项目状态=project.status, 成功数=run.success_count)
                return
            except (FilterMismatchError, HumanActionRequired, QuotaReached, RevealDisabled, ProjectNeedsHuman, StopRequested) as exc:
                attempt.status = (
                    "waiting_login" if isinstance(exc, HumanActionRequired)
                    else "quota_paused" if isinstance(exc, QuotaReached)
                    else "safe_paused" if isinstance(exc, RevealDisabled)
                    else "waiting_human" if isinstance(exc, ProjectNeedsHuman)
                    else "paused"
                )
                attempt.error_code = classify_error(exc)
                attempt.error_message = str(exc)
                session.commit()
                raise
            except Exception as exc:
                session.refresh(project)
                if project.core_complete:
                    attempt.status = "partial"
                    attempt.error_code = classify_error(exc)
                    attempt.error_message = str(exc)
                    self._set_project_status(session, run, project, "partial", f"异常后至少已有一名完整联系人：{exc}")
                    run.processed_count += 1
                    run.success_count += 1
                    session.commit()
                    event_log("警告", "结果", "result.partial", "项目发生异常，但至少已有一名可联系的完整联系人，按半成功继续", 项目=project.name, 原因=exc)
                    return
                attempt.status = "failed"
                attempt.error_code = classify_error(exc)
                attempt.error_message = str(exc)
                self._set_project_status(
                    session, run, project,
                    "retry_wait" if attempt_no == 1 else "failed",
                    f"第{attempt_no}次处理失败：{exc}",
                )
                if attempt_no == 2:
                    run.failure_count += 1
                session.commit()
                logger.warning("project attempt %s failed: %s: %s", attempt_no, project.name, exc)
                event_log("警告", "详情", "detail.failed", "项目处理失败，准备重试或标记失败", 项目=project.name, 尝试=f"{attempt_no}/2", 错误=exc)
                if attempt_no == 1:
                    time.sleep(3)

    def _process_project(
        self,
        session: Session,
        run: Run,
        project: Project,
        attempt: ProjectAttempt,
        *,
        list_page: Page | None = None,
        link_index: int | None = None,
    ) -> None:
        if self._active_context is None:
            raise RuntimeError("browser context is not initialized")
        detail: Page
        if project.url:
            detail = self._active_context.new_page()
        else:
            if list_page is None or link_index is None:
                raise ValueError("project missing URL and list opener")
            links = self.registry.resolve(list_page, "engineering", "project_links")
            if link_index >= links.count:
                raise SelectorError(f"项目列表节点序号越界: {link_index + 1}/{links.count}")
            self._pace(list_page, "detail.open.before", self.settings.action_delay_min_ms, self.settings.action_delay_max_ms)
            with list_page.context.expect_page(timeout=15_000) as popup_info:
                links.locator.nth(link_index).click()
            detail = popup_info.value
        keep_detail_open = False
        cards: list[dict[str, object]] = []
        try:
            set_runtime(
                current_stage="detail.open",
                current_step="打开项目详情页",
                current_project=project.name,
                current_project_url=project.url or "",
                current_url=project.url or "",
            )
            event_log("信息", "详情", "detail.open", "正在打开项目详情页", 项目=project.name, URL=project.url)
            if project.url:
                self._pace(detail, "detail.open.before", self.settings.action_delay_min_ms, self.settings.action_delay_max_ms)
                detail.goto(project.url, wait_until="domcontentloaded", timeout=45_000)
            else:
                detail.wait_for_load_state("domcontentloaded", timeout=45_000)
                if "/centerIndex/projectDetail" not in detail.url:
                    raise RuntimeError(f"项目详情 URL 异常: {project.name} -> {detail.url}")
                project.url = detail.url
                external_id = parse_qs(urlparse(detail.url).query).get("id", [None])[0]
                project.external_id = project.external_id or external_id
                session.commit()
                event_log("信息", "详情", "detail.url", "首次打开详情页并保存项目URL，本页将直接继续采集", 项目=project.name, URL=detail.url)
            set_runtime(current_url=detail.url)
            self._assert_session_active(detail, "detail.open")
            attempt.stage = "detail_verify"
            session.commit()
            self._wait_for_detail_ready(session, run, project, detail)
            body_text = detail.locator("body").inner_text()
            set_runtime(current_stage="detail.extract", current_step="读取项目名称、单位和全部联系人", current_url=detail.url)
            detail_title = extract_detail_title(detail)
            if normalize_project_name(detail_title) != project.normalized_name:
                raise ProjectNeedsHuman(f"详情标题与列表项目不一致: 列表={project.name}; 详情={detail_title}")
            project.name = detail_title
            cards = extract_contact_cards(detail)
            if not cards:
                raise ValueError("项目详情页没有读取到联系人清单")
            groups = group_contact_cards(cards)
            set_runtime(
                current_stage="detail.extract",
                current_step=f"详情已稳定：发现{len(groups)}家公司、{len(cards)}名联系人",
                current_contact_total=len(cards),
                current_company_count=len(groups),
                current_project_url=detail.url,
            )
            project.extra_json = json.dumps(
                {"detail_text_excerpt": body_text[:5000], "contact_cards": cards},
                ensure_ascii=False,
            )
            self._set_project_status(session, run, project, "detail_read", f"已读取{len(cards)}名可见联系人")
            attempt.stage = "contact_cards"
            session.commit()
            set_runtime(current_stage="detail.extract", current_step="读取项目名称、单位和全部联系人", current_url=detail.url)
            event_log("信息", "详情", "detail.extract", "项目详情全部可见信息读取完成", 项目=project.name, 单位数=len(groups), 联系人数=len(cards), URL=detail.url)
            for group in groups:
                event_log("信息", "详情", "detail.extract.group", "单位联系人汇总", 项目=project.name, 单位类型=group.get("unit_type"), 单位=group["organization"], 联系人数=group["contact_count"])
            for card_index, card in enumerate(cards, start=1):
                event_log(
                    "信息", "详情", "detail.extract.contact", "提取联系人可见信息",
                    项目=project.name, 序号=card_index, 公司=card.get("organization"),
                    联系人=card.get("name"), 部门=card.get("department"), 岗位=card.get("role"), 电话=card.get("phone"),
                    微信=card.get("wechat"), 座机=card.get("landline"), 邮箱=card.get("email"),
                    公司地址=card.get("company_address") or card.get("address"), 其他字段=card.get("extra_fields"),
                    是否脱敏=card.get("masked", False), 联系TA按钮序号=card.get("reveal_index"),
                )
            self._save_contacts(session, project, [card for card in cards if card.get("phone") and not card.get("masked")])
            existing_contacts = session.scalars(select(Contact).where(Contact.project_id == project.id)).all()
            completion = contact_completion(cards, existing_contacts)
            if completion["status"] == "completed":
                project.core_complete = True
                self._set_project_status(session, run, project, "completed", "详情页联系人均已是完整信息")
                project.extra_json = json.dumps({"detail_text_excerpt": body_text[:5000], "contact_cards": cards, "completion": completion}, ensure_ascii=False)
                session.commit()
                event_log("信息", "结果", "result.complete", "详情页已经包含全部完整联系人，无需点击联系TA", 项目=project.name, **completion)
                return
            attempt.stage = "reveal_contact"
            session.commit()
            if not self.settings.allow_reveal:
                keep_detail_open = True
                raise RevealDisabled("detail page verified, but paid reveal is disabled; no quota consumed")
            reveal_limit = run.current_project_reveal_limit or self.settings.reveal_limit_per_run
            if run.current_project_reveal_count >= reveal_limit:
                keep_detail_open = True
                raise LocalRevealLimitReached(f"当前项目已执行 {run.current_project_reveal_count} 次联系TA，达到单项目本地保护线 {reveal_limit}")
            reveal = self.registry.resolve(detail, "detail", "reveal_button")
            if reveal.count == 0:
                raise SelectorError("reveal contact button not found")
            resolved_indexes = set(completion["resolved_indexes"])
            for card in cards:
                card_index = int(card.get("card_index") or 0)
                if card_index in resolved_indexes:
                    event_log("信息", "联系人", "contact.reveal.skip", "联系人已有完整信息，跳过联系TA", 项目=project.name, 联系人序号=card_index + 1)
                    continue
                reveal_index = card.get("reveal_index")
                if reveal_index is None:
                    event_log("警告", "联系人", "contact.reveal.missing", "脱敏联系人没有匹配到联系TA按钮", 项目=project.name, 联系人序号=card_index + 1, 联系人=card.get("name"), 电话=card.get("phone"))
                    continue
                self._checkpoint(run, session)
                self._assert_session_active(detail, "contact.reveal")
                reveal_limit = run.current_project_reveal_limit or self.settings.reveal_limit_per_run
                if run.current_project_reveal_count >= reveal_limit:
                    keep_detail_open = True
                    raise LocalRevealLimitReached(f"当前项目已执行 {run.current_project_reveal_count} 次联系TA，达到单项目本地保护线 {reveal_limit}")
                set_runtime(
                    current_stage="contact.reveal",
                    current_step=f"打开联系人“{card.get('name') or '未知'}”的联系电话弹窗",
                    reveal_count=run.current_project_reveal_count,
                    reveal_limit=reveal_limit,
                    current_contact_index=card_index + 1,
                    current_contact_total=len(cards),
                    current_contact_name=str(card.get("name") or ""),
                    current_contact_phone=str(card.get("phone") or ""),
                    current_company=str(card.get("organization") or ""),
                )
                event_log("信息", "联系人", "contact.reveal", "准备补全清单中的联系人", 项目=project.name, 联系人序号=card_index + 1, 脱敏姓名=card.get("name"), 脱敏电话=card.get("phone"), 按钮序号=int(reveal_index) + 1, 当前项目已操作=run.current_project_reveal_count, 单项目上限=reveal_limit, 任务累计=run.reveal_count)
                button = reveal.locator.nth(int(reveal_index))
                if not button.is_visible():
                    event_log("警告", "联系人", "contact.reveal", "联系TA按钮当前不可见，已跳过", 项目=project.name, 联系人序号=card_index + 1)
                    continue
                self._pace(detail, "contact.reveal.before", self.settings.reveal_delay_min_ms, self.settings.reveal_delay_max_ms)
                action = RevealAction(
                    run_id=run.id,
                    project_id=project.id,
                    contact_index=card_index,
                    masked_name=str(card.get("name") or "") or None,
                    masked_phone=str(card.get("phone") or "") or None,
                    outcome="clicking",
                )
                session.add(action)
                session.commit()
                button.click()
                run.reveal_count += 1
                run.current_project_reveal_count += 1
                action.outcome = "clicked"
                session.commit()
                set_runtime(reveal_count=run.current_project_reveal_count)
                self._pace(detail, "contact.dialog.wait", self.settings.action_delay_min_ms, self.settings.action_delay_max_ms)
                self._assert_session_active(detail, "contact.dialog")
                overlay_text = visible_overlay_text(detail)
                if is_quota_message(overlay_text):
                    action.outcome = "quota_reached"
                    action.message = overlay_text[:500]
                    session.commit()
                    keep_detail_open = True
                    raise WebsiteQuotaReached(f"网站提示联系方式额度已达到限制: {overlay_text[:200]}")
                dialog = self.registry.resolve(detail, "detail", "contact_dialog")
                source_text = dialog.locator.inner_text() if dialog.count == 1 else overlay_text
                event_log("信息", "联系人", "contact.dialog", "正在解析联系方式弹窗", 项目=project.name, 弹窗匹配数=dialog.count)
                parsed = parse_contact_dialog(source_text, card)
                if parsed:
                    self._save_contacts(session, project, [parsed])
                    action.outcome = "success"
                    action.result_name = parsed.get("name")
                    action.result_phone = parsed.get("phone")
                    session.commit()
                    set_runtime(
                        last_result_name=parsed.get("name") or "",
                        last_result_phone=parsed.get("phone") or "",
                        last_result_status="success",
                        current_step=f"获取成功：{parsed.get('name') or '-'} / {parsed.get('phone') or '-'}",
                    )
                    resolved_indexes.add(card_index)
                    event_log(
                        "信息", "联系人", "contact.dialog", "联系方式弹窗解析成功",
                        项目=project.name, 联系人序号=card_index + 1, 公司=parsed.get("organization"),
                        联系人=parsed.get("name"), 电话=parsed.get("phone"),
                    )
                else:
                    action.outcome = "parse_failed"
                    action.message = source_text[:500]
                    session.commit()
                    event_log("警告", "联系人", "contact.dialog", "弹窗未解析到姓名和有效电话，保留为未补全联系人", 项目=project.name, 联系人序号=card_index + 1, 弹窗文本=source_text[:300])
                if dialog.count == 1:
                    close = dialog.locator.locator("a.ivu-modal-close, button.el-dialog__headerbtn, .ivu-modal-close")
                    if close.count() >= 1:
                        self._pace(detail, "contact.dialog.close", self.settings.action_delay_min_ms, self.settings.action_delay_max_ms)
                        close.first.click()
            existing_contacts = session.scalars(select(Contact).where(Contact.project_id == project.id)).all()
            completion = contact_completion(cards, existing_contacts)
            project.core_complete = completion["resolved_contacts"] > 0
            self._set_project_status(session, run, project, str(completion["status"]), f"联系人完成度 {completion['resolved_contacts']}/{completion['total_contacts']}")
            project.extra_json = json.dumps({"detail_text_excerpt": body_text[:5000], "contact_cards": cards, "completion": completion}, ensure_ascii=False)
            session.commit()
            event_log("信息", "结果", "result.project", "当前项目联系人处理结束", 项目=project.name, **completion)
            if completion["status"] == "failed":
                raise ValueError("当前项目没有获得任何一名可联系的完整联系人")
        except StopRequested:
            keep_detail_open = True
            raise
        except (HumanActionRequired, QuotaReached, RevealDisabled, ProjectNeedsHuman) as exc:
            keep_detail_open = True
            if cards:
                contacts = session.scalars(select(Contact).where(Contact.project_id == project.id)).all()
                completion = contact_completion(cards, contacts)
                if completion["resolved_contacts"] > 0:
                    project.core_complete = True
                    self._set_project_status(
                        session, run, project,
                        "completed" if completion["status"] == "completed" else "partial",
                        f"暂停时联系人完成度 {completion['resolved_contacts']}/{completion['total_contacts']}：{exc}",
                    )
                    project.extra_json = json.dumps({"contact_cards": cards, "completion": completion}, ensure_ascii=False)
            screenshot, snapshot = save_evidence(detail, self.settings, f"project-{project.id}-{classify_error(exc)}")
            attempt.screenshot_path = screenshot
            attempt.snapshot_path = snapshot
            attempt.error_code = classify_error(exc)
            attempt.error_message = str(exc)
            session.commit()
            event_log("警告", "详情", "detail.evidence", "暂停现场证据已保存", 项目=project.name, 截图=screenshot, 快照=snapshot, 原因=exc)
            raise
        except Exception as exc:
            screenshot, snapshot = save_evidence(detail, self.settings, f"project-{project.id}-{classify_error(exc)}")
            attempt.screenshot_path = screenshot
            attempt.snapshot_path = snapshot
            event_log("错误", "详情", "detail.evidence", "详情处理异常，已保存证据", 项目=project.name, 截图=screenshot, 快照=snapshot, 原因=exc)
            session.commit()
            raise
        finally:
            if not keep_detail_open:
                set_runtime(current_stage="detail.close", current_step="关闭当前详情页")
                event_log("信息", "详情", "detail.close", "关闭当前详情页并返回列表循环", 项目=project.name)
                detail.close()

    def _wait_for_detail_ready(self, session: Session, run: Run, project: Project, detail: Page) -> None:
        """Wait for the site's asynchronous project API to populate title and contacts."""
        timeout_seconds = 30
        deadline = time.monotonic() + timeout_seconds
        stable_key: tuple[str, int] | None = None
        stable_hits = 0
        last_log_second = -5
        set_runtime(current_stage="detail.wait", current_step="等待项目标题和联系人数据加载", current_project=project.name, current_url=detail.url)
        event_log("信息", "详情", "detail.wait", "详情页框架已打开，等待业务数据加载完成", 项目=project.name, 最长等待秒=timeout_seconds)
        while time.monotonic() < deadline:
            self._checkpoint(run, session)
            self._assert_session_active(detail, "detail.wait")
            title = ""
            title_node = detail.locator("h1.project-name, h1.project-name.copyContent, .project-title")
            if title_node.count() > 0:
                try:
                    title = clean_project_title(title_node.first.inner_text(timeout=800).strip())
                except Exception:
                    title = ""
            contact_count = detail.locator(".contacts-item").count()
            current_key = (title, contact_count)
            if title and contact_count > 0 and current_key == stable_key:
                stable_hits += 1
            elif title and contact_count > 0:
                stable_key = current_key
                stable_hits = 1
            else:
                stable_key = None
                stable_hits = 0
            elapsed = int(timeout_seconds - max(deadline - time.monotonic(), 0))
            if stable_hits >= 2:
                event_log("信息", "详情", "detail.ready", "详情业务数据已稳定，开始逐步提取", 项目=project.name, 等待秒=elapsed, 标题=title, 联系人数=contact_count)
                detail.wait_for_timeout(200)
                return
            if elapsed - last_log_second >= 5:
                last_log_second = elapsed
                event_log("信息", "详情", "detail.wait.progress", "仍在等待详情数据", 项目=project.name, 已等待秒=elapsed, 标题就绪=bool(title), 联系人数=contact_count)
            detail.wait_for_timeout(300)
        raise ProjectNeedsHuman(f"详情业务数据等待 {timeout_seconds} 秒仍未就绪（标题或联系人为空），已保留页面等待人工检查")

    def _save_contacts(self, session: Session, project: Project, contacts: list[dict[str, str]]) -> None:
        created = 0
        updated = 0
        for item in contacts:
            name = item.get("name", "").strip()
            phone = normalize_phone(item.get("phone", ""))
            if not name or not is_valid_phone(phone):
                continue
            exists = session.scalar(
                select(Contact).where(Contact.project_id == project.id, Contact.name == name, Contact.phone == phone)
            )
            if exists is None:
                exists = Contact(
                        project_id=project.id,
                        name=name,
                        phone=phone,
                        organization=item.get("organization") or None,
                        department=item.get("department") or None,
                        role=item.get("role") or None,
                        responsibility=item.get("responsibility") or None,
                        landline=item.get("landline") or None,
                        wechat=item.get("wechat") or None,
                        email=item.get("email") or None,
                        company_address=item.get("company_address") or item.get("address") or None,
                        address=item.get("address") or None,
                        extra_json=json.dumps(item.get("extra_fields") or {}, ensure_ascii=False),
                        raw_json=json.dumps(item, ensure_ascii=False),
                    )
                session.add(exists)
                created += 1
                save_action = "新增"
            else:
                changed = False
                for field, value in {
                    "organization": item.get("organization"),
                    "department": item.get("department"),
                    "role": item.get("role"),
                    "responsibility": item.get("responsibility"),
                    "landline": item.get("landline"),
                    "wechat": item.get("wechat"),
                    "email": item.get("email"),
                    "company_address": item.get("company_address") or item.get("address"),
                    "address": item.get("address"),
                }.items():
                    if value and not getattr(exists, field):
                        setattr(exists, field, value)
                        changed = True
                if item.get("extra_fields") and not exists.extra_json:
                    exists.extra_json = json.dumps(item["extra_fields"], ensure_ascii=False)
                    changed = True
                exists.raw_json = json.dumps(item, ensure_ascii=False)
                if changed:
                    updated += 1
                save_action = "补充" if changed else "已存在"
            event_log(
                "信息", "结果", "result.save.contact", "联系人写库结果",
                项目=project.name, 动作=save_action, 公司=exists.organization, 联系人=exists.name,
                部门=exists.department, 岗位=exists.role, 电话=exists.phone, 座机=exists.landline,
                微信=exists.wechat, 邮箱=exists.email, 公司地址=exists.company_address,
            )
            # 单联系人独立提交：程序意外退出时，前一个已完成联系人也不会随当前项目回滚。
            session.commit()
        project.core_complete = session.scalar(
            select(Contact.id).where(Contact.project_id == project.id).limit(1)
        ) is not None
        session.commit()
        if created or updated:
            event_log("信息", "结果", "result.save", "保存联系人", 项目=project.name, 新增联系人=created, 补充联系人=updated)

    @staticmethod
    def _set_project_status(
        session: Session,
        run: Run,
        project: Project,
        status: str,
        reason: str = "",
    ) -> None:
        previous = project.status
        if previous == status:
            return
        project.status = status
        session.add(
            ProjectStatusEvent(
                project_id=project.id,
                run_id=run.id,
                from_status=previous,
                to_status=status,
                reason=reason or None,
            )
        )
        # 状态变化立即持久化，项目表和今日统计无需等待整页处理结束。
        session.commit()

    def _checkpoint(self, run: Run, session: Session) -> None:
        session.refresh(run)
        if self.control.stop.is_set() or run.stop_requested:
            raise StopRequested()
        if self.control.pause.is_set() or run.pause_requested:
            raise StopRequested()

    def _pace(self, page: Page, stage: str, minimum_ms: int, maximum_ms: int) -> None:
        minimum = max(0, minimum_ms)
        maximum = max(minimum, maximum_ms)
        delay = random.randint(minimum, maximum)
        set_runtime(
            current_stage=stage,
            current_step=f"等待页面稳定 {delay / 1000:.1f} 秒",
            message=f"等待页面稳定 {delay / 1000:.1f} 秒",
            action_started_at=datetime.now().astimezone().isoformat(),
            action_duration_ms=delay,
        )
        event_log("信息", "节奏", "action.delay", "动作间隔与页面稳定等待", 所在节点=stage, 等待毫秒=delay)
        page.wait_for_timeout(delay)
        set_runtime(action_duration_ms=0)


def clean_project_title(value: str) -> str:
    text = re.sub(r"\s+", "", value or "").strip()
    return re.sub(r"[vV]\.?\s*\d+(?:已更新)?$", "", text).strip()


def extract_detail_title(page: Page) -> str:
    candidates = page.locator("h1.project-name, h1.project-name.copyContent, .project-title")
    for index in range(candidates.count()):
        candidate = candidates.nth(index)
        if not candidate.is_visible():
            continue
        value = clean_project_title(candidate.inner_text().strip())
        if value:
            return value
    raise SelectorError("详情页项目标题未定位或为空")


def extract_contact_cards(page: Page) -> list[dict[str, object]]:
    raw_cards = page.evaluate(
        r"""() => {
          const clean = value => (value || '').replace(/\s+/g, ' ').trim();
          const visible = el => {
            const rect = el.getBoundingClientRect();
            const style = getComputedStyle(el);
            return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
          };
          const roots = Array.from(document.querySelectorAll('.contacts'));
          const items = Array.from(document.querySelectorAll('.contacts-item'));
          let revealButtons = Array.from(document.querySelectorAll('.right .custom-operate'))
            .filter(el => clean(el.innerText || el.textContent) === '联系TA' && visible(el));
          if (!revealButtons.length) {
            revealButtons = Array.from(document.querySelectorAll('button, a'))
              .filter(el => clean(el.innerText || el.textContent) === '联系TA' && visible(el));
          }
          const addressRe = /(省|市|区|县|镇|乡|路|街|大道|工业园|产业园|开发区|室|号)/;
          return items.filter(visible).map((item, cardIndex) => {
            // 姓名行、电话/联系TA 行和地址行是同级节点，需以整个联系人块读取。
            const entry = item.closest('.indent-3') || item.parentElement || item;
            const rect = entry.getBoundingClientRect();
            const root = item.closest('.contacts') || roots[0] || document.body;
            const company = Array.from(root.querySelectorAll('.company .name'))
              .map(el => ({el, text: clean(el.innerText || el.textContent), rect: el.getBoundingClientRect()}))
              .filter(row => row.rect.height > 0 && row.rect.top <= rect.top + 2)
              .sort((a,b) => b.rect.top - a.rect.top)[0];
            const unitType = Array.from(root.querySelectorAll('.unitName'))
              .map(el => ({text: clean(el.innerText || el.textContent), rect: el.getBoundingClientRect()}))
              .filter(row => row.rect.height > 0 && row.rect.top <= rect.top + 2)
              .sort((a,b) => b.rect.top - a.rect.top)[0];
            const entryText = entry.innerText || entry.textContent || '';
            const lines = entryText.split(String.fromCharCode(10)).map(clean).filter(Boolean);
            const ps = Array.from(item.querySelectorAll('p.item')).map(el => clean(el.innerText || el.textContent));
            const address = lines.find(line => addressRe.test(line) && line.length >= 7) || '';
            let revealIndex = revealButtons.findIndex(button => entry.contains(button));
            if (revealIndex < 0) {
              revealIndex = revealButtons.findIndex(button => {
                const b = button.getBoundingClientRect();
                const center = b.top + b.height / 2;
                return center >= rect.top - 4 && center <= rect.bottom + 4;
              });
            }
            return {
              card_index: cardIndex,
              name: ps[0] || lines[0] || '',
              role: ps[1] || '',
              responsibility: ps[2] || '',
              attributes: ps.slice(1),
              organization: company ? company.text : '',
              unit_type: unitType ? unitType.text : '',
              address,
              text: clean(entryText),
              reveal_index: revealIndex >= 0 ? revealIndex : null,
              has_reveal: revealIndex >= 0,
              reveal_button_count: revealButtons.length
            };
          });
        }"""
    )
    result: list[dict[str, object]] = []
    for raw in raw_cards or []:
        text = str(raw.get("text") or "")
        name_text = str(raw.get("name") or "")
        name_match = re.search(r"([\u4e00-\u9fff]{1,10}(?:\*{1,4})?)", name_text)
        name = name_match.group(1) if name_match else name_text[:40].strip()
        phones = re.findall(r"(?<!\d)(1[3-9](?:\d|\*){9}|0\d{2,3}[- ]?(?:\d|\*){7,8})(?!\d)", text)
        phone = phones[0].replace(" ", "") if phones else ""
        landline = next((item for item in phones if item.startswith("0")), "")
        wechat_match = re.search(r"(?:微信号?|微信)[：:]?\s*([A-Za-z][\w-]{5,19})", text)
        email_match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
        attributes = [str(value).strip() for value in (raw.get("attributes") or []) if str(value).strip()]
        department = next((value for value in attributes if re.search(r"(部|科|处|中心|办公室|事业部|项目组|车间)$", value)), "")
        role = next((value for value in attributes if value != department and re.search(r"(经理|总监|主任|部长|负责人|工程师|总工|法人|董事|采购|专员|主管|院长|总经理)$", value)), "")
        remaining = [value for value in attributes if value not in {department, role}]
        if not department and not role and attributes:
            role = attributes[0]
            remaining = attributes[1:]
        responsibility = "；".join(remaining)
        result.append(
            {
                "card_index": int(raw.get("card_index") or 0),
                "name": name,
                "phone": phone,
                "landline": landline,
                "organization": str(raw.get("organization") or "").strip(),
                "unit_type": str(raw.get("unit_type") or "").strip(),
                "department": department,
                "role": role,
                "responsibility": responsibility or str(raw.get("responsibility") or "").strip(),
                "wechat": wechat_match.group(1) if wechat_match else "",
                "email": email_match.group(0) if email_match else "",
                "company_address": str(raw.get("address") or "").strip(),
                "address": str(raw.get("address") or "").strip(),
                "extra_fields": {"unit_type": str(raw.get("unit_type") or "").strip(), "attributes": attributes},
                "masked": "*" in name or "*" in phone,
                "needs_reveal": bool(("*" in name or "*" in phone) and raw.get("has_reveal")),
                "has_reveal": bool(raw.get("has_reveal")),
                "reveal_index": raw.get("reveal_index"),
                "reveal_button_count": int(raw.get("reveal_button_count") or 0),
                "card_key": f"{int(raw.get('card_index') or 0)}|{str(raw.get('organization') or '').strip()}|{name}|{phone}",
                "raw_text": text,
            }
        )
    return result


def visible_overlay_text(page: Page) -> str:
    return str(
        page.evaluate(
            r"""() => Array.from(document.querySelectorAll(
              '.ivu-modal-wrap, .layui-layer, .ivu-message-notice-content, .el-dialog__wrapper'
            )).filter(el => {
              const rect = el.getBoundingClientRect();
              const style = getComputedStyle(el);
              return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
            }).map(el => (el.innerText || '').trim()).filter(Boolean).join(String.fromCharCode(10))"""
        )
        or ""
    )


def is_quota_message(text: str) -> bool:
    return bool(
        re.search(
            r"(今日.*(查看|获取).*上限|已达到.*(限制|上限)|已经达到.*限制|次数.*(用完|耗尽|限制)|请联系.*(顾问|客服)|操作频繁)",
            text or "",
        )
    )


def parse_contact_dialog(text: str, fallback: dict[str, object] | None = None) -> dict[str, str] | None:
    fallback = fallback or {}
    compact = re.sub(r"[\t\r]+", " ", text or "")
    name_match = re.search(r"(?:联系人|姓名)[：:]\s*([^\n]{1,40})", compact)
    separator = r"[ \u00a0\u2007\u202f-]*"
    mobile = rf"1[3-9](?:{separator}\d){{9}}"
    landline = rf"0\d{{2,3}}(?:{separator}\d){{7,8}}"
    phone_match = re.search(rf"(?:手机号|手机|联系电话|电话)[：:]\s*({mobile}|{landline})", compact)
    if phone_match is None:
        phone_match = re.search(rf"(?<!\d)({mobile}|{landline})(?!\d)", compact)
    name = (name_match.group(1).strip() if name_match else str(fallback.get("name") or "").strip())
    phone = normalize_phone(phone_match.group(1)) if phone_match else ""
    if not name or "*" in name or not is_valid_phone(phone):
        return None
    return {
        "name": name,
        "phone": phone,
        "landline": phone if phone.startswith("0") else str(fallback.get("landline") or ""),
        "organization": str(fallback.get("organization") or ""),
        "department": str(fallback.get("department") or ""),
        "role": str(fallback.get("role") or ""),
        "responsibility": str(fallback.get("responsibility") or ""),
        "wechat": str(fallback.get("wechat") or ""),
        "email": str(fallback.get("email") or ""),
        "company_address": str(fallback.get("company_address") or fallback.get("address") or ""),
        "address": str(fallback.get("address") or ""),
        "extra_fields": fallback.get("extra_fields") or {},
        "card_index": str(fallback.get("card_index", "")),
        "card_key": str(fallback.get("card_key") or ""),
        "masked_name": str(fallback.get("name") or ""),
        "masked_phone": str(fallback.get("phone") or ""),
        "raw_line": compact[:1000],
    }


def group_contact_cards(cards: list[dict[str, object]]) -> list[dict[str, object]]:
    groups: dict[tuple[str, str], list[dict[str, object]]] = {}
    for card in cards:
        organization = str(card.get("organization") or "未识别单位")
        unit_type = str(card.get("unit_type") or "")
        groups.setdefault((unit_type, organization), []).append(card)
    return [
        {"unit_type": unit_type, "organization": organization, "contact_count": len(items), "contacts": items}
        for (unit_type, organization), items in groups.items()
    ]


def contact_matches_card(contact: Contact, card: dict[str, object]) -> bool:
    try:
        raw = json.loads(contact.raw_json or "{}")
    except Exception:
        raw = {}
    if str(raw.get("card_key") or "") and str(raw.get("card_key")) == str(card.get("card_key") or ""):
        return True
    if str(raw.get("card_index", "")) == str(card.get("card_index", "")) and (
        str(raw.get("masked_phone") or "") == str(card.get("phone") or "")
        or str(raw.get("masked_name") or "") == str(card.get("name") or "")
    ):
        return True
    masked_phone = str(card.get("phone") or "")
    if masked_phone and "*" in masked_phone:
        pattern = "^" + re.escape(masked_phone).replace(r"\*", r"\d") + "$"
        return bool(re.match(pattern, normalize_phone(contact.phone)))
    masked_name = str(card.get("name") or "")
    if masked_name and "*" in masked_name:
        prefix = masked_name.split("*", 1)[0]
        if prefix and contact.name.startswith(prefix):
            return True
    return not bool(card.get("masked")) and normalize_phone(contact.phone) == normalize_phone(card.get("phone"))


def contact_completion(cards: list[dict[str, object]], contacts: list[Contact]) -> dict[str, object]:
    resolved_indexes = {
        int(card.get("card_index") or 0)
        for card in cards
        if any(contact_matches_card(contact, card) for contact in contacts)
    }
    total = len(cards)
    resolved = len(resolved_indexes)
    status = "completed" if total > 0 and resolved >= total else "partial" if resolved > 0 else "failed"
    return {
        "status": status,
        "total_contacts": total,
        "resolved_contacts": resolved,
        "unresolved_contacts": max(total - resolved, 0),
        "resolved_indexes": sorted(resolved_indexes),
        "company_count": len(group_contact_cards(cards)),
    }


def parse_contacts_from_text(text: str) -> list[dict[str, str]]:
    lines = [re.sub(r"\s+", " ", line).strip(" ：:") for line in text.splitlines()]
    lines = [line for line in lines if line]
    contacts: list[dict[str, str]] = []
    phone_pattern = re.compile(r"(?<!\d)(?:\+?86[- ]?)?(1[3-9]\d{9}|0\d{2,3}[- ]?\d{7,8})(?!\d)")
    for index, line in enumerate(lines):
        for match in phone_pattern.finditer(line):
            name = _nearby_contact_name(lines, index, line[: match.start()])
            if name:
                contacts.append({"name": name, "phone": match.group(1), "raw_line": line})
    unique = {(item["name"], normalize_phone(item["phone"])): item for item in contacts}
    return list(unique.values())


def _nearby_contact_name(lines: list[str], index: int, prefix: str) -> str:
    prefix = re.sub(r"^(联系人|姓名|手机|电话|联系方式)[：:]?", "", prefix).strip()
    if 1 <= len(prefix) <= 20 and not re.search(r"\d", prefix):
        return prefix
    for candidate in reversed(lines[max(0, index - 3) : index]):
        value = re.sub(r"^(联系人|姓名)[：:]?", "", candidate).strip()
        if 1 <= len(value) <= 20 and not re.search(r"电话|手机|地址|公司|项目|\d", value):
            return value
    return ""


def classify_error(exc: Exception) -> str:
    if isinstance(exc, FilterMismatchError):
        return "FILTER_MISMATCH"
    if isinstance(exc, HumanActionRequired):
        return "LOGIN_REQUIRED"
    if isinstance(exc, ProjectNeedsHuman):
        return "DETAIL_NOT_READY"
    if isinstance(exc, QuotaReached):
        return "QUOTA_REACHED"
    if isinstance(exc, SelectorError):
        return "SELECTOR_DRIFT"
    if isinstance(exc, RevealDisabled):
        return "REVEAL_DISABLED"
    message = str(exc).lower()
    if "timeout" in message or "超时" in message:
        return "PAGE_TIMEOUT"
    if "url" in message:
        return "MISSING_URL"
    return "PARSE_OR_UNKNOWN"
