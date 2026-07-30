from __future__ import annotations

import json
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeoutError
from sqlalchemy import select

from .browser.evidence import save_evidence
from .browser.selectors import SelectorRegistry
from .browser.session import EdgeSession
from .config import Settings
from .db import session_scope
from .domain import FilterDefinition, normalize_phone, normalize_project_name
from .models import Contact, Project
from .runtime import event_log, set_runtime
from .workflow import contact_completion, extract_contact_cards, group_contact_cards, is_quota_message, parse_contact_dialog, visible_overlay_text


HOME_URL = "https://keyscoops.com/"
_LOGIN_FLOW_STEPS = {"open_home_check_login", "handle_login_conflict", "verify_home_index"}


@dataclass(slots=True)
class CalibrationStep:
    key: str
    label: str
    description: str
    phase: str = ""
    node_type: str = "动作"
    loop_note: str = ""
    status: str = "pending"
    message: str = ""
    url: str = ""
    screenshot_path: str = ""
    snapshot_path: str = ""
    node_results: list[dict[str, Any]] = field(default_factory=list)
    last_run_status: str = ""
    last_error: str = ""
    human_note: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""
    confirmed_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class CalibrationState:
    status: str = "idle"
    current_index: int = 0
    message: str = "尚未开始打点校准"
    control_released: bool = True
    completed_snapshot_path: str = ""
    batch_status: str = "idle"
    batch_keys: list[str] = field(default_factory=list)
    batch_current_key: str = ""
    batch_cycle: int = 0
    batch_completed: int = 0
    batch_total: int = 0
    batch_repeat: int = 1
    batch_message: str = ""
    delegated_run_id: int | None = None
    delegated_mode: str = ""
    updated_at: str = ""
    steps: list[CalibrationStep] = field(default_factory=list)


class CalibrationError(RuntimeError):
    pass


class CalibrationSessionBlocked(CalibrationError):
    def __init__(self, message: str, session_state: dict[str, Any], screenshot_path: str = "", snapshot_path: str = "") -> None:
        super().__init__(message)
        self.session_state = session_state
        self.screenshot_path = screenshot_path
        self.snapshot_path = snapshot_path


class CalibrationManager:
    """人工确认的单步校准器。

    每步只短暂接管真实 Edge，执行一个小动作/探测，保存证据后马上释放 CDP。
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.registry = SelectorRegistry()
        self._lock = threading.RLock()
        self._execution_lock = threading.Lock()
        self._batch_stop = threading.Event()
        self._batch_thread: threading.Thread | None = None
        self.dir = settings.data_dir / "calibration"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.dir / "state.json"
        self.snapshot_path = self.dir / "last_completed.json"
        self.state = CalibrationState(updated_at=_now(), steps=_default_steps())
        self._load()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return asdict(self.state)

    def delegate_workflow(self, run_id: int, mode: str, keys: list[str]) -> dict[str, Any]:
        """Represent a production-engine validation run inside the calibration workbench."""
        with self._lock:
            self.state.status = "running"
            self.state.batch_status = "running"
            self.state.batch_keys = keys
            self.state.batch_current_key = ""
            self.state.batch_cycle = 1
            self.state.batch_completed = 0
            self.state.batch_total = 0
            self.state.batch_repeat = 1 if mode == "validation_single" else 0
            self.state.delegated_run_id = run_id
            self.state.delegated_mode = mode
            self.state.batch_message = "单次完整项目闭环正在使用正式工作流" if mode == "validation_single" else "循环执行正在使用正式任务工作流"
            self.state.message = self.state.batch_message
            self.state.updated_at = _now()
            self._persist()
        event_log("info", "校准", "calibration.workflow.delegate", "打点工作台已委托正式工作流引擎", 运行编号=run_id, 模式=mode)
        return self.snapshot()

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.state.status in {"running", "await_confirm"}:
                raise CalibrationError("已有校准正在进行，请先确认、重试或停止当前步骤")
            self.state = CalibrationState(
                status="running",
                current_index=0,
                message="校准已开始，请先执行第 1 步：打开首页/预填登录",
                updated_at=_now(),
                steps=_default_steps(),
            )
            self._persist()
        set_runtime(mode="calibration", status="running", current_stage="calibration.start", current_step="开始打点校准", control_released=True)
        event_log("info", "校准", "calibration.start", "打点校准已开始")
        return self.snapshot()

    def run_current_step(self) -> dict[str, Any]:
        if not self._execution_lock.acquire(blocking=False):
            raise CalibrationError("当前校准节点仍在执行，请勿重复点击；可等待完成或点击停止后再处理")
        try:
            return self._run_current_step_impl()
        finally:
            self._execution_lock.release()

    def run_steps(self, keys: list[str], repeat: int = 1) -> dict[str, Any]:
        """按流程顺序后台执行所选节点；repeat=0 表示循环到人工停止或异常。"""
        with self._lock:
            if self._batch_thread is not None and self._batch_thread.is_alive():
                raise CalibrationError("已有节点队列正在执行，请先停止或等待完成")
            if self._execution_lock.locked():
                raise CalibrationError("当前校准节点仍在执行，请等待完成后再启动队列")
            if repeat < 0 or repeat > 100:
                raise CalibrationError("循环次数必须为 0 至 100；0 表示持续循环")
            requested = set(keys)
            ordered = [step.key for step in self.state.steps if step.key in requested]
            if not ordered:
                raise CalibrationError("请至少选择一个有效流程节点")
            unknown = requested.difference(ordered)
            if unknown:
                raise CalibrationError(f"包含不存在的流程节点：{', '.join(sorted(unknown))}")
            self._batch_stop.clear()
            self.state.batch_status = "running"
            self.state.batch_keys = ordered
            self.state.batch_current_key = ""
            self.state.batch_cycle = 0
            self.state.batch_completed = 0
            self.state.batch_repeat = repeat
            self.state.batch_total = len(ordered) * repeat if repeat else 0
            self.state.batch_message = "节点队列已启动"
            self.state.status = "running"
            self.state.message = f"准备按流程顺序执行 {len(ordered)} 个所选节点"
            self.state.updated_at = _now()
            self._persist()
            self._batch_thread = threading.Thread(
                target=self._run_steps_worker,
                args=(ordered, repeat),
                name="kydw-calibration-batch",
                daemon=True,
            )
            self._batch_thread.start()
        event_log("info", "校准", "calibration.batch.start", "所选节点队列已启动", 节点数=len(ordered), 循环次数=repeat or "持续")
        return self.snapshot()

    def _run_steps_worker(self, keys: list[str], repeat: int) -> None:
        if not self._execution_lock.acquire(blocking=False):
            self._finish_batch("failed", "其他校准操作正在执行，节点队列未能启动")
            return
        try:
            cycle = 0
            while repeat == 0 or cycle < repeat:
                cycle += 1
                with self._lock:
                    self.state.batch_cycle = cycle
                    self.state.batch_message = f"正在执行第 {cycle} 轮"
                    self.state.updated_at = _now()
                    self._persist()
                position = 0
                while position < len(keys):
                    key = keys[position]
                    if self._batch_stop.is_set():
                        self._finish_batch("stopped", "节点队列已由人工停止；浏览器控制已释放")
                        return
                    with self._lock:
                        index = self._find_step_index_locked(key)
                        self.state.current_index = index
                        self.state.batch_current_key = key
                        self.state.batch_message = f"第 {cycle} 轮：{self.state.steps[index].label}"
                        self.state.updated_at = _now()
                        self._persist()
                    event_log("info", "校准", "calibration.batch.step", "批量执行当前节点", 轮次=cycle, 节点=key, 序号=position + 1, 总数=len(keys))
                    self._run_current_step_impl()
                    with self._lock:
                        executed = self.state.steps[self._find_step_index_locked(key)]
                        last_status = executed.last_run_status
                        state_status = self.state.status
                        loop_complete = any(bool(item.get("loop_complete")) for item in executed.node_results)
                        next_key = next((str(item.get("batch_next_key")) for item in executed.node_results if item.get("batch_next_key")), "")
                        if last_status == "success":
                            self.state.batch_completed += 1
                            self.state.updated_at = _now()
                            self._persist()
                    if last_status == "success" and loop_complete:
                        self._finish_batch("completed", "所有分页项目均已处理，循环自动结束")
                        return
                    if last_status != "success":
                        if last_status == "blocked_login" or state_status == "waiting_login":
                            self._finish_batch("waiting_login", f"节点“{executed.label}”检测到登录异常，队列已暂停")
                        else:
                            self._finish_batch("failed", f"节点“{executed.label}”执行失败，队列已停止")
                        return
                    if next_key:
                        if next_key not in keys:
                            self._finish_batch("failed", f"节点“{executed.label}”要求跳转到未选中的节点：{next_key}")
                            return
                        target_position = keys.index(next_key)
                        event_log(
                            "info", "校准", "calibration.batch.jump", "根据节点结果智能跳转流程",
                            轮次=cycle, 来源节点=key, 目标节点=next_key, 目标序号=target_position + 1,
                        )
                        with self._lock:
                            self.state.batch_message = f"智能流转：从 {executed.label} 跳转到 {self.state.steps[self._find_step_index_locked(next_key)].label}"
                            self.state.updated_at = _now()
                            self._persist()
                        position = target_position
                        continue
                    position += 1
            self._finish_batch("completed", f"所选节点已按顺序完成 {cycle} 轮")
        except Exception as exc:
            event_log("error", "校准", "calibration.batch.failed", "节点队列发生未处理错误", error=str(exc))
            self._finish_batch("failed", f"节点队列异常：{exc}")
        finally:
            self._execution_lock.release()

    def _finish_batch(self, status: str, message: str) -> None:
        with self._lock:
            self.state.batch_status = status
            self.state.batch_current_key = ""
            self.state.batch_message = message
            self.state.control_released = True
            if status in {"failed", "stopped", "waiting_login"}:
                self.state.status = status
            elif status == "completed":
                self.state.status = "running"
            self.state.message = message
            self.state.updated_at = _now()
            self._persist()
        set_runtime(status=status, current_stage="calibration.batch", current_step=message, control_released=True)
        event_log("warn" if status in {"failed", "stopped", "waiting_login"} else "info", "校准", f"calibration.batch.{status}", message)

    def _run_current_step_impl(self) -> dict[str, Any]:
        with self._lock:
            if self.state.status not in {"running", "await_confirm", "failed", "needs_fix", "completed", "stopped", "waiting_login"}:
                raise CalibrationError("请先点击“开始打点校准”")
            step = self._current_step_locked()
            previous_status = step.status
            step.last_run_status = "running"
            step.message = "正在执行当前打点步骤"
            step.updated_at = _now()
            self.state.status = "running"
            self.state.control_released = False
            self.state.message = f"正在执行：{step.label}"
            self.state.updated_at = _now()
            self._persist()

        set_runtime(mode="calibration", status="running", current_stage=f"calibration.{step.key}", current_step=step.label, control_released=False)
        event_log("info", "校准", f"calibration.{step.key}", f"执行打点步骤：{step.label}")

        try:
            result = self._execute_step(step.key)
            with self._lock:
                step = self._current_step_locked()
                if previous_status in {"confirmed", "needs_fix"}:
                    step.status = previous_status
                elif previous_status == "pending":
                    step.status = "tested"
                elif previous_status in {"failed", "await_confirm", "tested", "running", ""}:
                    step.status = "tested"
                step.message = result.get("message", "请人工检查浏览器现场和截图，确认正确后记录")
                step.url = result.get("url", "")
                step.screenshot_path = result.get("screenshot_path", "")
                step.snapshot_path = result.get("snapshot_path", "")
                step.node_results = result.get("node_results", [])
                step.last_run_status = "success"
                step.last_error = ""
                _append_step_event(step, "program_success", step.message, {"url": step.url})
                step.updated_at = _now()
                self.state.status = "running"
                self.state.control_released = True
                self.state.message = f"已执行：{step.label}；状态保持为 {step.status}"
                self.state.updated_at = _now()
                self._persist()
            set_runtime(status="running", current_step=f"已执行：{step.label}", current_url=step.url, control_released=True)
            event_log("info", "校准", f"calibration.{step.key}", "当前步骤已执行，状态由人工按钮决定", URL=step.url, status=step.status)
        except CalibrationSessionBlocked as exc:
            session_state = _json_safe(exc.session_state)
            blocked_url = str(session_state.get("url", ""))
            with self._lock:
                blocked_step = self._current_step_locked()
                blocked_step.last_run_status = "blocked_login"
                blocked_step.last_error = str(exc)
                blocked_step.message = str(exc)
                blocked_step.url = blocked_url
                if exc.screenshot_path:
                    blocked_step.screenshot_path = exc.screenshot_path
                if exc.snapshot_path:
                    blocked_step.snapshot_path = exc.snapshot_path
                blocked_step.node_results = [{"label": "登录状态守卫", **session_state}]
                _append_step_event(blocked_step, "program_blocked_login", str(exc), session_state)
                blocked_step.updated_at = _now()
                login_index = self._find_step_index_locked("open_home_check_login")
                self.state.current_index = login_index
                login_step = self.state.steps[login_index]
                login_step.last_run_status = "blocked_login"
                login_step.last_error = str(exc)
                login_step.message = "检测到登录已过期/需要重新登录；请人工处理后执行或同步当前状态"
                login_step.url = blocked_url
                login_step.node_results = [{"label": "登录状态守卫", **session_state}]
                _append_step_event(login_step, "program_blocked_login", str(exc), session_state)
                login_step.updated_at = _now()
                self.state.status = "waiting_login"
                self.state.control_released = True
                self.state.message = str(exc)
                self.state.updated_at = _now()
                self._persist()
            set_runtime(
                mode="calibration",
                status="waiting_login",
                current_stage="calibration.open_home_check_login",
                current_step="登录已过期，请人工登录后继续",
                current_url=blocked_url,
                message=str(exc),
                control_released=True,
            )
            event_log("warn", "校准", f"calibration.{step.key}", "检测到登录状态失效，已释放控制并回到登录流程", **session_state)
        except Exception as exc:
            with self._lock:
                step = self._current_step_locked()
                if step.status not in {"confirmed", "needs_fix"}:
                    step.status = "failed"
                step.last_run_status = "failed"
                step.last_error = str(exc)
                step.message = str(exc)
                _append_step_event(step, "program_error", str(exc), {"url": step.url})
                step.updated_at = _now()
                self.state.status = "running" if step.status in {"confirmed", "needs_fix"} else "failed"
                self.state.control_released = True
                self.state.message = f"校准步骤失败：{step.label}；{exc}"
                self.state.updated_at = _now()
                self._persist()
            set_runtime(status="failed", current_step=f"校准失败：{step.label}", message=str(exc), control_released=True)
            event_log("error", "校准", f"calibration.{step.key}", "打点步骤失败，已释放控制", error=str(exc))
        return self.snapshot()

    def confirm_current_step(self) -> dict[str, Any]:
        with self._lock:
            step = self._current_step_locked()
            step.status = "confirmed"
            step.confirmed_at = _now()
            step.updated_at = _now()
            if self.state.current_index >= len(self.state.steps) - 1:
                self.state.status = "completed"
                self.state.message = "所有打点步骤已人工确认，校准快照已保存"
                self.state.completed_snapshot_path = str(self._write_completed_snapshot())
                next_stage = "calibration.completed"
                next_step = "校准完成"
            else:
                self.state.current_index += 1
                next_model = self.state.steps[self.state.current_index]
                self.state.status = "running"
                self.state.message = f"已记录：{step.label}；下一步：{next_model.label}"
                next_stage = f"calibration.{next_model.key}"
                next_step = f"等待执行：{next_model.label}"
            self.state.updated_at = _now()
            self._persist()
        set_runtime(mode="calibration", status=self.state.status, current_stage=next_stage, current_step=next_step, control_released=True)
        event_log("info", "校准", f"calibration.{step.key}", "人工确认通过，节点已记录")
        return self.snapshot()

    def mark_current_step_ok(self, note: str = "") -> dict[str, Any]:
        with self._lock:
            step = self._current_step_locked()
            step.status = "confirmed"
            if note:
                step.note = note
                step.human_note = note
            _append_step_event(step, "human_confirmed", note or "人工标记节点正确")
            step.confirmed_at = _now()
            step.updated_at = _now()
            self.state.status = "running"
            self.state.message = f"已标记正确：{step.label}"
            self.state.control_released = True
            self.state.updated_at = _now()
            self._persist()
        set_runtime(mode="calibration", status="running", current_stage=f"calibration.{step.key}", current_step=f"已标记正确：{step.label}", control_released=True)
        event_log("info", "校准", f"calibration.{step.key}", "人工标记节点正确", note=note)
        return self.snapshot()

    def update_current_step_note(self, note: str) -> dict[str, Any]:
        with self._lock:
            step = self._current_step_locked()
            step.note = note
            step.human_note = note
            _append_step_event(step, "human_note", note)
            step.updated_at = _now()
            self.state.message = f"已备注：{step.label}"
            self.state.updated_at = _now()
            self._persist()
        event_log("info", "校准", f"calibration.{step.key}", "人工添加节点备注", note=note)
        return self.snapshot()

    def retry_current_step(self) -> dict[str, Any]:
        with self._lock:
            if self.state.status not in {"await_confirm", "failed", "running", "needs_fix", "completed", "stopped", "waiting_login"}:
                raise CalibrationError("当前状态不支持重试")
            step = self._current_step_locked()
            step.status = "pending"
            step.message = "已准备重试当前步骤"
            step.updated_at = _now()
            self.state.status = "running"
            self.state.message = f"请重新执行：{step.label}"
            self.state.control_released = True
            self.state.updated_at = _now()
            self._persist()
        event_log("warn", "校准", f"calibration.{step.key}", "人工要求重试当前打点步骤")
        return self.snapshot()

    def mark_current_step_needs_fix(self, reason: str = "") -> dict[str, Any]:
        with self._lock:
            step = self._current_step_locked()
            step.status = "needs_fix"
            step.human_note = reason or "人工标记：节点有误，需要修复"
            step.note = step.human_note
            step.message = step.human_note
            _append_step_event(step, "human_needs_fix", step.human_note)
            step.updated_at = _now()
            self.state.status = "needs_fix"
            self.state.message = f"节点有误：{step.label}；{step.message}"
            self.state.control_released = True
            self.state.updated_at = _now()
            self._persist()
        set_runtime(mode="calibration", status="needs_fix", current_stage=f"calibration.{step.key}", current_step=f"节点有误：{step.label}", control_released=True)
        event_log("warn", "校准", f"calibration.{step.key}", "人工标记节点有误", reason=step.message)
        return self.snapshot()

    def stop(self) -> dict[str, Any]:
        self._batch_stop.set()
        with self._lock:
            self.state.status = "stopped"
            self.state.message = "打点校准已停止；浏览器现场保留给人工处理"
            self.state.control_released = True
            if self.state.batch_status == "running":
                self.state.batch_status = "stopping"
                self.state.batch_message = "已请求停止；将在当前原子步骤结束后释放控制"
            self.state.updated_at = _now()
            self._persist()
        set_runtime(mode="calibration", status="stopped", current_stage="calibration.stop", current_step="校准已停止", control_released=True)
        event_log("warn", "校准", "calibration.stop", "打点校准已停止")
        return self.snapshot()

    def set_current_step(self, key: str | None = None, index: int | None = None) -> dict[str, Any]:
        with self._lock:
            if key is not None:
                indexes = [i for i, step in enumerate(self.state.steps) if step.key == key]
                if not indexes:
                    raise CalibrationError(f"校准步骤不存在：{key}")
                index = indexes[0]
            if index is None:
                raise CalibrationError("缺少步骤 key 或 index")
            if index < 0 or index >= len(self.state.steps):
                raise CalibrationError(f"步骤序号超出范围：{index}")
            self.state.current_index = index
            self.state.status = "running"
            self.state.message = f"已人工切换到步骤：{self.state.steps[index].label}"
            self.state.control_released = True
            self.state.updated_at = _now()
            for i, step in enumerate(self.state.steps):
                if i == index and step.status in {"failed", "await_confirm"}:
                    step.status = "pending"
                    step.message = "已人工设为当前步骤"
            self._persist()
        set_runtime(mode="calibration", status="running", current_stage=f"calibration.{self.state.steps[index].key}", current_step=f"等待执行：{self.state.steps[index].label}", control_released=True)
        event_log("info", "校准", "calibration.set_step", "人工切换当前步骤", step=self.state.steps[index].key, index=index)
        return self.snapshot()

    def sync_current_state(self) -> dict[str, Any]:
        with EdgeSession(self.settings, self.registry) as edge:
            page = edge.page
            if page is None:
                raise CalibrationError("未能取得 Edge 页面")
            detected = _detect_current_step(page)
            screenshot, snapshot = save_evidence(page, self.settings, "calibration-sync")
        with self._lock:
            index = self._find_step_index_locked(detected["step_key"])
            self.state.current_index = index
            self.state.status = "running"
            self.state.message = detected["message"]
            self.state.control_released = True
            self.state.updated_at = _now()
            step = self.state.steps[index]
            step.status = "pending"
            step.message = detected["message"]
            step.url = detected.get("url", "")
            step.screenshot_path = screenshot
            step.snapshot_path = snapshot
            step.node_results = [{"label": "同步检测", **detected}]
            step.updated_at = _now()
            self._persist()
        set_runtime(mode="calibration", status="running", current_stage=f"calibration.{detected['step_key']}", current_step=f"同步到：{self.state.steps[index].label}", current_url=detected.get("url", ""), control_released=True)
        event_log("info", "校准", "calibration.sync", "已根据浏览器现场同步当前步骤", **detected)
        return self.snapshot()

    def _execute_step(self, key: str) -> dict[str, Any]:
        handler = _STEP_HANDLERS.get(key)
        if handler is None:
            raise CalibrationError(f"未实现的校准步骤：{key}")
        with EdgeSession(self.settings, self.registry) as edge:
            page = edge.page
            if page is None:
                raise CalibrationError("未能取得 Edge 页面")
            if key not in _LOGIN_FLOW_STEPS:
                _ensure_session_ok(page, f"执行前：{key}")
            result = handler(self, page)
            evidence_page = result.pop("_page", page)
            evidence_page.wait_for_timeout(400)
            screenshot, snapshot = save_evidence(evidence_page, self.settings, f"calibration-{key}")
            if key not in _LOGIN_FLOW_STEPS:
                _ensure_session_ok(evidence_page, f"执行后：{key}", screenshot_path=screenshot, snapshot_path=snapshot)
            result.setdefault("url", evidence_page.url)
            result["screenshot_path"] = screenshot
            result["snapshot_path"] = snapshot
            return result

    def _current_step_locked(self) -> CalibrationStep:
        if not self.state.steps:
            self.state.steps = _default_steps()
        index = max(0, min(self.state.current_index, len(self.state.steps) - 1))
        self.state.current_index = index
        return self.state.steps[index]

    def _find_step_index_locked(self, key: str) -> int:
        for index, step in enumerate(self.state.steps):
            if step.key == key:
                return index
        raise CalibrationError(f"校准步骤不存在：{key}")

    def _write_completed_snapshot(self) -> Path:
        payload = asdict(self.state)
        payload["completed_at"] = _now()
        self.snapshot_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return self.snapshot_path

    def _persist(self) -> None:
        self.state_path.write_text(json.dumps(asdict(self.state), ensure_ascii=False, indent=2), encoding="utf-8")

    def _load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            steps = [CalibrationStep(**item) for item in data.get("steps", [])]
            expected_keys = [step.key for step in _default_steps()]
            loaded_keys = [step.key for step in steps]
            if loaded_keys != expected_keys:
                old_index = max(0, min(int(data.get("current_index", 0)), len(steps) - 1)) if steps else 0
                old_current_key = steps[old_index].key if steps else ""
                existing = {step.key: step for step in steps}
                merged = [existing.get(step.key, step) for step in _default_steps()]
                data["steps"] = merged
                data["current_index"] = (
                    next((index for index, step in enumerate(merged) if step.key == old_current_key), 0)
                    if old_current_key
                    else 0
                )
                data["message"] = "检测到新版完整采集流程，已保留原节点记录并补充后续节点"
                data["updated_at"] = _now()
                self.state = CalibrationState(**data)
                self._persist()
                return
            definitions = {step.key: step for step in _default_steps()}
            for step in steps:
                definition = definitions[step.key]
                step.label = definition.label
                step.description = definition.description
                step.phase = definition.phase
                step.node_type = definition.node_type
                step.loop_note = definition.loop_note
            data["steps"] = steps or _default_steps()
            self.state = CalibrationState(**data)
            self._persist()
        except Exception:
            self.state = CalibrationState(updated_at=_now(), steps=_default_steps(), message="旧校准状态读取失败，已重置")


def _default_steps() -> list[CalibrationStep]:
    return [
        CalibrationStep("open_home_check_login", "检测并连接专用 Edge", "Edge 未启动才启动；已在网站内则保留现场，识别登录或验证状态", "A 启动与现场路由", "守卫"),
        CalibrationStep("handle_login_conflict", "处理登录冲突提示", "仅在登录阶段出现其他设备登录提示时执行确认", "A 启动与现场路由", "异常分支"),
        CalibrationStep("verify_home_index", "确认登录状态有效", "确认已登录且不存在验证码、登录过期或异常提示", "A 启动与现场路由", "守卫"),
        CalibrationStep("click_engineering_tab", "进入工程信息", "从会员首页点击顶部工程信息；已在工程列表则跳过", "A 启动与现场路由", "路由"),
        CalibrationStep("verify_engineering_page", "确认工程列表现场", "确认工程列表、高级筛选入口及当前页面状态可用", "A 启动与现场路由", "守卫"),
        CalibrationStep("open_filter", "读取高级筛选现场", "打开高级筛选并读取真实控件状态", "B 任务与筛选安全门", "守卫"),
        CalibrationStep("select_medicine_api_preparation", "设置医药子项", "医药父项保持半选，只保留化学原料药及制剂子项", "B 任务与筛选安全门", "动作"),
        CalibrationStep("select_version", "设置最后一个版本", "项目版本选择最后一个版本", "B 任务与筛选安全门", "动作"),
        CalibrationStep("fill_investment", "设置投资金额 5000 万", "投资金额下限输入5000；无法读取时警告并按业务规则放行", "B 任务与筛选安全门", "动作"),
        CalibrationStep("fill_process_route", "设置工艺路线", "工艺路线输入原料--反应", "B 任务与筛选安全门", "动作"),
        CalibrationStep("submit_search", "提交筛选并等待稳定", "点击搜索，等待条件标签和列表数据稳定", "B 任务与筛选安全门", "动作"),
        CalibrationStep("verify_list", "读取本页并建立待采队列", "读取当前页项目、按任务记录去重并建立待采项目队列", "C 分页循环", "分页入口", "下一页后返回此节点"),
        CalibrationStep("open_next_pending_project", "打开下一待采项目", "从当前页队列打开下一项未完成项目", "D 项目循环", "项目入口", "当前页仍有待采项目时返回此节点"),
        CalibrationStep("open_and_read_project_detail", "等待并读取完整项目详情", "等待标题和联系人区域稳定，再一次性读取项目、单位和全部联系人", "D 项目循环", "动作"),
        CalibrationStep("unlock_and_save_contacts", "联系人循环：补全并立即保存", "逐个处理未补全联系人；每次检查登录、额度、弹窗并立即写库", "E 联系人循环", "联系人循环", "还有未补全联系人时在本节点内部循环"),
        CalibrationStep("verify_project_result", "核验项目完成状态", "判断完整成功、半成功或失败，并保存联系人完成数量", "D2 项目循环返回", "决策"),
        CalibrationStep("close_detail_return_list", "返回原筛选列表", "关闭详情并回到保留筛选状态的列表页", "D2 项目循环返回", "动作"),
        CalibrationStep("check_page_remaining", "判断当前页是否还有待采项目", "有则返回项目入口；没有才进入下一页判断", "D2 项目循环返回", "循环决策", "有待采项目 → 节点13；无 → 节点19"),
        CalibrationStep("next_page", "当前页完成后进入下一页", "只有当前页待采队列为空时才允许翻页", "C 分页循环", "分页决策"),
        CalibrationStep("verify_next_page", "等待下一页稳定并重校筛选", "确认页码和项目变化，重新检查登录与筛选快照，再返回分页入口", "C 分页循环", "循环返回", "返回节点12继续分页循环"),
        CalibrationStep("save_snapshot", "任务完成与证据汇总", "所有分页完成后保存筛选、项目、联系人和异常证据汇总", "F 任务完成", "结束"),
    ]


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _json_safe(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [_json_safe(item) for item in value]
    return value


def _append_step_event(step: CalibrationStep, event_type: str, message: str, fields: dict[str, Any] | None = None) -> None:
    step.events.append(
        {
            "time": _now(),
            "type": event_type,
            "message": message,
            "fields": _json_safe(fields or {}),
        }
    )
    if len(step.events) > 80:
        step.events = step.events[-80:]


def _goto_home(page: Page) -> bool:
    """登录校准只在浏览器不属于目标站点时导航；站内页面一律保留现场。"""
    if "keyscoops.com" in page.url:
        event_log("info", "登录保护", "login.navigation.skip", "打点登录检查保留当前网站页面，不导航、不刷新", URL=page.url)
        return False
    event_log("info", "登录保护", "login.navigation.once", "打点登录检查仅打开一次网站首页", 原URL=page.url)
    page.goto(HOME_URL, wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    return True


def _body_text(page: Page) -> str:
    try:
        return page.locator("body").inner_text(timeout=5000)
    except Exception:
        return ""


def _visible_dialog_text(page: Page) -> str:
    chunks: list[str] = []
    for selector in [
        ".layui-layer:visible",
        ".ivu-modal:visible",
        ".el-message-box:visible",
        ".ant-modal:visible",
        "[role='dialog']:visible",
    ]:
        try:
            locator = page.locator(selector)
            for index in range(min(locator.count(), 3)):
                text = locator.nth(index).inner_text(timeout=800).strip()
                if text:
                    chunks.append(text)
        except Exception:
            continue
    return "\n".join(chunks)


def _has_login_conflict(page: Page) -> bool:
    text = _body_text(page)
    return any(word in text[:4000] for word in ["当前账号已在其他设备登录", "其他设备登录", "异常登录提示", "异常登录"])


def _detect_session_state(page: Page) -> dict[str, Any]:
    body_text = _body_text(page)
    dialog_text = _visible_dialog_text(page)
    probe_text = f"{dialog_text}\n{body_text}"[:6000]
    password_count = page.locator("input[type='password']:visible").count()
    username_count = page.locator("input[type='text']:visible, input[type='tel']:visible").count()
    expired_words = ["登录已过期", "登录过期", "用户未登录", "请先登录", "请登录后"]
    conflict_words = ["当前账号已在其他设备登录", "其他设备登录", "异常登录提示", "异常登录"]
    verification_words = ["手机号验证", "短信验证码", "手机验证码", "图形验证码", "验证码", "滑块", "验证"]
    login_words = ["登录", "账号", "密码", "用户名"]

    status = "ok"
    reason = "登录状态正常"
    if any(word in probe_text for word in expired_words):
        status = "expired"
        reason = "检测到登录已过期/未登录提示"
    elif any(word in probe_text for word in conflict_words):
        status = "conflict_confirm"
        reason = "检测到其他设备登录/异常登录确认"
    elif password_count > 0:
        status = "needs_login"
        reason = "检测到登录表单"
    elif any(word in probe_text for word in verification_words) and any(word in probe_text for word in login_words):
        status = "verification_required"
        reason = "检测到登录验证信息"

    return {
        "session_status": status,
        "reason": reason,
        "url": page.url,
        "has_password": password_count > 0,
        "has_username": username_count > 0,
        "has_conflict_text": any(word in probe_text for word in conflict_words),
        "has_expired_text": any(word in probe_text for word in expired_words),
        "has_verification_text": any(word in probe_text for word in verification_words),
        "dialog_preview": dialog_text[:500],
        "body_preview": body_text[:500],
    }


def _ensure_session_ok(page: Page, stage: str, screenshot_path: str = "", snapshot_path: str = "") -> None:
    state = _detect_session_state(page)
    if state["session_status"] == "ok":
        return
    message = f"{stage} 检测到登录状态异常：{state['reason']}。已停止自动操作并释放控制；请人工点确认/重新登录后，再执行或同步当前状态。"
    raise CalibrationSessionBlocked(message, state, screenshot_path=screenshot_path, snapshot_path=snapshot_path)


def _looks_like_login_or_verification(page: Page) -> dict[str, Any]:
    session = _detect_session_state(page)
    text = session["body_preview"]
    return {
        "has_password": session["has_password"],
        "has_username": session["has_username"],
        "has_conflict_text": session["has_conflict_text"],
        "has_expired_text": session["has_expired_text"],
        "has_verification_text": session["has_verification_text"],
        "has_login_text": any(word in text[:4000] for word in ["登录", "账号", "密码", "用户名"]),
        "session_status": session["session_status"],
        "session_reason": session["reason"],
        "dialog_preview": session["dialog_preview"],
        "body_preview": text[:500],
    }


def _first_existing(candidates: list[Locator]) -> Locator | None:
    for locator in candidates:
        try:
            if locator.count() >= 1:
                return locator.first
        except Exception:
            continue
    return None


def _prefill_login_if_present(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    username = manager.settings.keyscoops_username
    password = manager.settings.keyscoops_password
    if not username or not password:
        return {"prefilled": False, "reason": "未配置账号密码"}
    user_box = _first_existing(
        [
            page.get_by_placeholder("请输入用户名"),
            page.get_by_placeholder("请输入账号"),
            page.get_by_placeholder("账号"),
            page.get_by_placeholder("用户名"),
            page.locator("input[type='text']:visible").nth(0),
            page.locator("input[type='tel']:visible").nth(0),
        ]
    )
    pass_box = _first_existing(
        [
            page.get_by_placeholder("请输入密码"),
            page.get_by_placeholder("密码"),
            page.locator("input[type='password']:visible").nth(0),
        ]
    )
    if user_box is None or pass_box is None:
        return {"prefilled": False, "reason": "没有发现可预填的账号/密码输入框"}
    user_box.fill(username)
    pass_box.fill(password)
    page.wait_for_timeout(400)
    return {"prefilled": True, "username": username}


def _click_login_conflict_confirm(page: Page) -> dict[str, Any]:
    if not _has_login_conflict(page):
        return {"found": False, "clicked": False, "message": "未发现其他设备登录/异常登录提示"}
    candidates = [
        page.locator(".layui-layer:visible button:has-text('确认登录')"),
        page.locator(".layui-layer:visible a:has-text('确认登录')"),
        page.locator(".layui-layer:visible button:has-text('确定')"),
        page.locator(".layui-layer:visible a:has-text('确定')"),
        page.locator(".ivu-modal:visible button:has-text('确认登录')"),
        page.locator(".ivu-modal:visible button:has-text('确定')"),
        page.get_by_role("button", name="确认登录"),
        page.get_by_role("button", name="确定"),
        page.get_by_text("确认登录", exact=True),
        page.get_by_text("确定", exact=True),
    ]
    for locator in candidates:
        try:
            if locator.count() >= 1:
                button = locator.first
                try:
                    button_text = button.inner_text(timeout=1000)
                except Exception:
                    button_text = ""
                button.click()
                page.wait_for_timeout(1500)
                return {"found": True, "clicked": True, "button_text": button_text}
        except Exception:
            continue
    return {"found": True, "clicked": False, "message": "发现冲突提示，但未定位到确认按钮"}


def _click_visible_text_near_top(page: Page, text: str) -> dict[str, Any] | None:
    return page.evaluate(
        """(targetText) => {
            const items = [];
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
            while (walker.nextNode()) {
                const el = walker.currentNode;
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                const visible = rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
                if (!visible) continue;
                const txt = (el.innerText || el.textContent || '').trim();
                if (!txt) continue;
                const normalized = txt.replace(/\\s+/g, '');
                const exact = normalized === targetText;
                const short = normalized.length <= targetText.length + 4;
                const nearTop = rect.top >= 0 && rect.top < Math.min(220, window.innerHeight * 0.35);
                const notHuge = rect.width < Math.min(360, window.innerWidth * 0.35) && rect.height < 90;
                const tagOk = ['A', 'LI', 'SPAN', 'BUTTON', 'DIV', 'P'].includes(el.tagName);
                if (exact && short && nearTop && notHuge && tagOk) {
                    const parent = el.parentElement;
                    items.push({
                        x: rect.left + rect.width / 2,
                        y: rect.top + rect.height / 2,
                        top: rect.top,
                        left: rect.left,
                        width: rect.width,
                        height: rect.height,
                        tag: el.tagName,
                        className: el.className || '',
                        parentTag: parent ? parent.tagName : '',
                        parentClass: parent ? (parent.className || '') : '',
                        text: txt.slice(0, 80),
                    });
                }
            }
            items.sort((a, b) => {
                const scoreA = Math.abs(a.top - 72) + Math.abs(a.left - 170) * 0.01;
                const scoreB = Math.abs(b.top - 72) + Math.abs(b.left - 170) * 0.01;
                return scoreA - scoreB;
            });
            return items[0] || null;
        }""",
        text,
    )


def _detect_current_step(page: Page) -> dict[str, Any]:
    url = page.url
    text = _body_text(page)
    info = _looks_like_login_or_verification(page)
    if info.get("session_status") in {"expired", "needs_login", "verification_required"}:
        return {"step_key": "open_home_check_login", "message": f"检测到登录流程/登录失效：{info.get('session_reason')}，请从首页预填/人工登录步骤继续", "url": url, **info}
    if info.get("session_status") == "conflict_confirm":
        return {"step_key": "handle_login_conflict", "message": "检测到其他设备登录/异常登录提示，应处理登录冲突", "url": url, **info}
    if "工程信息详情" in text[:5000] or (page.locator("text=联系TA").count() > 0 and "基本信息" in text[:5000]):
        return {"step_key": "open_and_read_project_detail", "message": "当前是项目详情页，可直接读取项目名称、单位和全部联系人", "url": url, **info}
    if info["has_password"]:
        return {"step_key": "open_home_check_login", "message": "检测到登录框，应停在首页预填/人工登录步骤", "url": url, **info}
    if info["has_conflict_text"]:
        return {"step_key": "handle_login_conflict", "message": "检测到其他设备登录/异常登录提示，应处理登录冲突", "url": url, **info}
    if "centerIndex/homeIndex" in url:
        return {"step_key": "click_engineering_tab", "message": "当前在会员首页，可执行点击顶部工程信息 Tab", "url": url, **info}
    if "engineeringInfo" in url or "高级筛选" in text[:5000]:
        dialog_open = page.locator(".ivu-modal:visible").filter(has_text="高级筛选").count() > 0
        if dialog_open:
            return {"step_key": "select_medicine_api_preparation", "message": "高级筛选弹窗已打开，可从选择医药子项开始", "url": url, **info}
        return {"step_key": "open_filter", "message": "当前在工程信息页，可执行打开高级筛选", "url": url, **info}
    if page.locator("h1.project-name, .project-name.copyContent, text=联系TA").count() > 0:
        return {"step_key": "open_and_read_project_detail", "message": "当前像是项目详情页，可直接读取项目名称、单位和全部联系人", "url": url, **info}
    return {"step_key": "open_home_check_login", "message": "无法明确识别当前位置，建议从首页登录态开始", "url": url, **info}


def _advanced_button(page: Page) -> Locator:
    return _first_unique(
        [
            page.locator("button.custom-btn:has-text('高级筛选')"),
            page.get_by_role("button", name="高级筛选", exact=True),
            page.get_by_text("高级筛选", exact=True),
        ],
        "高级筛选按钮",
    )


def _filter_dialog(page: Page) -> Locator:
    return _first_unique(
        [
            page.locator(".ivu-modal:visible:has(.ivu-modal-header-inner:has-text('高级筛选'))"),
            page.locator(".ivu-modal:visible").filter(has_text="高级筛选"),
        ],
        "高级筛选弹窗",
    )


def _ensure_filter_open(page: Page) -> Locator:
    dialog = page.locator(".ivu-modal:visible").filter(has_text="高级筛选")
    if dialog.count() == 1:
        return dialog
    _advanced_button(page).click()
    page.wait_for_timeout(800)
    return _filter_dialog(page)


def _first_unique(candidates: list[Locator], label: str) -> Locator:
    seen: list[dict[str, Any]] = []
    for locator in candidates:
        count = locator.count()
        seen.append({"label": label, "count": count})
        if count == 1:
            return locator.first
    raise CalibrationError(f"{label} 定位失败或不唯一：{seen}")


def _click_checked_input(page: Page, selector: str, label: str) -> dict[str, Any]:
    dialog = _ensure_filter_open(page)
    locator = dialog.locator(selector)
    count = locator.count()
    if count != 1:
        raise CalibrationError(f"{label} 节点数量异常：{count}")
    checked = bool(locator.first.is_checked())
    if not checked:
        locator.first.locator("xpath=ancestor::label[1]").click()
        page.wait_for_timeout(500)
        checked = bool(locator.first.is_checked())
    if not checked:
        raise CalibrationError(f"{label} 勾选后仍未选中")
    return {"message": f"{label} 已选中", "node_results": [{"label": label, "selector": selector, "count": count, "checked": checked}]}


def _set_checkbox(dialog: Locator, selector: str, checked: bool, label: str) -> dict[str, Any]:
    locator = dialog.locator(selector)
    count = locator.count()
    if count != 1:
        raise CalibrationError(f"{label} 节点数量异常：{count}")
    current = bool(locator.first.is_checked())
    if current != checked:
        locator.first.locator("xpath=ancestor::label[1]").click()
        locator.page.wait_for_timeout(250)
        current = bool(locator.first.is_checked())
    if current != checked:
        raise CalibrationError(f"{label} 设置失败，期望={checked}，实际={current}")
    return {"label": label, "selector": selector, "count": count, "checked": current}


def _click_checkbox_by_visible_text(page: Page, text: str) -> dict[str, Any]:
    result = page.evaluate(
        """(targetText) => {
            const normalize = (s) => (s || '').replace(/\\s+/g, '').trim();
            const items = [];
            const elements = Array.from(document.querySelectorAll('label, span, div, li, p'));
            for (const el of elements) {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                if (rect.width <= 0 || rect.height <= 0 || style.visibility === 'hidden' || style.display === 'none') continue;
                const txt = normalize(el.innerText || el.textContent);
                if (txt !== targetText) continue;
                if (txt.length > targetText.length + 4) continue;
                let clickable = el;
                let input = null;
                const label = el.closest('label');
                if (label) {
                    clickable = label;
                    input = label.querySelector('input[type=checkbox]');
                }
                if (!input) {
                    const row = el.closest('li,div,label') || el.parentElement;
                    input = row ? row.querySelector('input[type=checkbox]') : null;
                    clickable = row || el;
                }
                const crect = clickable.getBoundingClientRect();
                if (crect.width <= 0 || crect.height <= 0) continue;
                items.push({
                    x: crect.left + Math.min(18, Math.max(8, crect.width / 2)),
                    y: crect.top + crect.height / 2,
                    tag: clickable.tagName,
                    text: (clickable.innerText || clickable.textContent || '').trim().slice(0, 80),
                    inputValue: input ? input.getAttribute('value') : '',
                    checked: input ? input.checked : null,
                    top: crect.top,
                    left: crect.left,
                    width: crect.width,
                    height: crect.height,
                });
            }
            items.sort((a, b) => (a.top - b.top) || (a.left - b.left));
            return items[0] || null;
        }""",
        text,
    )
    if not result:
        raise CalibrationError(f"未找到可见选项：{text}")
    page.mouse.click(float(result["x"]), float(result["y"]))
    page.wait_for_timeout(500)
    result["after_click"] = True
    return result


def _reset_medicine_children(dialog: Locator) -> list[dict[str, Any]]:
    """Best-effort cleanup: uncheck visible medicine child checkboxes except value=66.

    The site currently exposes stable input values: 35 is medicine parent, 66 is the
    required child. We avoid selecting parent 35 because it means selecting all
    medicine children.
    """
    results: list[dict[str, Any]] = []
    child_inputs = dialog.locator("input.ivu-checkbox-input[type='checkbox']:visible")
    for index in range(child_inputs.count()):
        item = child_inputs.nth(index)
        value = item.get_attribute("value") or ""
        if value in {"35", "66"}:
            continue
        try:
            label_text = item.locator("xpath=ancestor::label[1]").inner_text(timeout=500).strip()
        except Exception:
            label_text = ""
        # Limit cleanup to the medicine row/subcategory area by text hints.
        if label_text and any(word in label_text for word in ["兽用药品制造", "中药材", "中药饮片加工", "中成药生产", "抗生素", "生物药品制品制造", "医疗器械及耗材"]):
            if item.is_checked():
                item.locator("xpath=ancestor::label[1]").click()
                item.page.wait_for_timeout(150)
            results.append({"label": label_text, "value": value, "checked": bool(item.is_checked())})
    return results


def _hover_medicine_parent(page: Page) -> dict[str, Any]:
    dialog = _ensure_filter_open(page)
    candidates = [
        dialog.locator("label:has-text('医药')").filter(has=dialog.locator("input.ivu-checkbox-input[value='35']")),
        dialog.locator("input.ivu-checkbox-input[value='35']").locator("xpath=ancestor::label[1]"),
        dialog.get_by_text("医药", exact=True),
    ]
    target = _first_unique(candidates, "医药大类")
    box = target.bounding_box()
    if box is None:
        raise CalibrationError("医药大类不可见，无法悬浮")
    target.hover()
    page.wait_for_timeout(800)
    return {"label": "医药大类悬浮", "x": box["x"], "y": box["y"], "width": box["width"], "height": box["height"], "text": target.inner_text(timeout=1000).strip()}


def _fill_by_near_label(dialog: Locator, page: Page, label: str, value: str) -> dict[str, Any]:
    input_box = dialog.locator(f"xpath=.//*[contains(normalize-space(), '{label}')]/following::input[not(@type='checkbox') and not(@type='radio')][1]")
    if input_box.count() < 1:
        raise CalibrationError(f"未找到 {label} 输入框")
    input_box.first.fill(value)
    page.wait_for_timeout(300)
    return {"message": f"{label} 已输入 {value}", "node_results": [{"label": label, "count": input_box.count(), "value": value}]}


def _open_home_check_login(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    navigated = _goto_home(page)
    if "centerIndex/homeIndex" in page.url:
        info = _looks_like_login_or_verification(page)
        return {"message": "打开首页后已自动进入会员首页 homeIndex，登录态有效；请确认后进入下一步", "node_results": [{"label": "登录态检测", **info}]}
    info = _looks_like_login_or_verification(page)
    if info["has_password"]:
        prefill = _prefill_login_if_present(manager, page)
        return {
            "message": "首页显示登录框，已尝试预填账号2；请人工输入验证码并点击登录，进入 homeIndex 后再确认本步骤",
            "node_results": [{"label": "登录态检测", **info}, {"label": "预填结果", **prefill}],
        }
    action = "已打开一次首页" if navigated else "已保留当前站内页面"
    return {"message": f"{action}，未发现登录框；请人工确认当前登录状态", "node_results": [{"label": "登录态检测", "navigated": navigated, **info}]}


def _handle_login_conflict(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    info = _looks_like_login_or_verification(page)
    result = _click_login_conflict_confirm(page)
    if result.get("clicked"):
        return {"message": "已在登录阶段点击“其他设备登录”确认；请确认页面是否进入 homeIndex", "node_results": [{"label": "登录态检测", **info}, {"label": "冲突确认", **result}]}
    if "centerIndex/homeIndex" in page.url:
        return {"message": "未发现登录冲突弹窗，当前已在 homeIndex，可进入下一步", "node_results": [{"label": "登录态检测", **info}, {"label": "冲突确认", **result}]}
    if info["has_password"] or info["has_verification_text"]:
        prefill = _prefill_login_if_present(manager, page)
        raise CalibrationError(f"当前仍在登录/验证码阶段，已释放控制给人工处理；预填结果={prefill}")
    return {"message": "未发现登录冲突弹窗；请确认页面状态后继续", "node_results": [{"label": "登录态检测", **info}, {"label": "冲突确认", **result}]}


def _verify_home_index(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    info = _looks_like_login_or_verification(page)
    if "centerIndex/homeIndex" not in page.url:
        raise CalibrationError(f"当前不在会员首页 homeIndex，禁止进入工程信息；当前URL={page.url}")
    if info["has_password"] or info["has_verification_text"] or info["has_conflict_text"]:
        raise CalibrationError("homeIndex 校验失败：页面仍有登录框/验证码/其他设备登录提示")
    return {"message": "已确认当前在会员首页 homeIndex，且没有登录/异常提示", "node_results": [{"label": "登录态检测", **info}]}


def _click_engineering_tab(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    if "centerIndex/homeIndex" not in page.url:
        raise CalibrationError(f"当前不在 homeIndex，禁止直接跳工程 URL；当前URL={page.url}")
    if _has_login_conflict(page):
        raise CalibrationError("homeIndex 阶段出现其他设备登录/异常登录提示，停止操作")
    target = _click_visible_text_near_top(page, "工程信息")
    if not target:
        raise CalibrationError("未找到顶部“工程信息”Tab，禁止 URL 兜底跳转")
    page.mouse.click(float(target["x"]), float(target["y"]))
    page.wait_for_timeout(1800)
    if _has_login_conflict(page):
        raise CalibrationError("点击工程信息后出现其他设备登录/异常登录提示，说明会话上下文异常，已停止")
    return {"message": "已点击顶部工程信息 Tab；请确认页面是否进入工程信息", "node_results": [{"label": "点击目标", **target}], "url": page.url}


def _verify_engineering_page(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    if _has_login_conflict(page):
        raise CalibrationError("工程信息页出现其他设备登录/异常登录提示，停止操作")
    if "engineeringInfo" not in page.url and page.locator("text=高级筛选").count() < 1:
        raise CalibrationError(f"未进入工程信息页，也未看到高级筛选；当前URL={page.url}")
    button = _advanced_button(page)
    return {"message": "已确认工程信息页可用，并定位到高级筛选入口", "node_results": [{"label": "高级筛选按钮", "count": button.count()}]}


def _open_filter(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    if "engineeringInfo" not in page.url:
        raise CalibrationError(f"当前不在工程信息页，禁止直接 URL 跳转；当前URL={page.url}")
    if _has_login_conflict(page):
        raise CalibrationError("打开高级筛选前出现异常登录/其他设备登录提示，停止操作")
    _advanced_button(page).click()
    page.wait_for_timeout(800)
    dialog = _filter_dialog(page)
    return {"message": "高级筛选弹窗已打开，请确认弹窗正确", "node_results": [{"label": "高级筛选弹窗", "count": dialog.count()}]}


def _select_medicine_api_preparation(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    dialog = _ensure_filter_open(page)
    results: list[dict[str, Any]] = []
    results.append(_hover_medicine_parent(page))
    option = dialog.locator("input.ivu-checkbox-input[value='66']")
    if option.count() == 1 and option.first.is_visible():
        results.append(_set_checkbox(dialog, "input.ivu-checkbox-input[value='66']", True, "医药子项：化学原料药及制剂"))
    else:
        results.append(_click_checkbox_by_visible_text(page, "化学原料药及制剂"))
    page.wait_for_timeout(500)
    parent = dialog.locator("input.ivu-checkbox-input[value='35']")
    child = dialog.locator("input.ivu-checkbox-input[value='66']")
    parent_class = ""
    child_checked = False
    if parent.count() == 1:
        try:
            parent_class = parent.first.locator("xpath=ancestor::span[contains(@class,'ivu-checkbox')][1]").get_attribute("class") or ""
        except Exception:
            parent_class = ""
    if child.count() == 1:
        child_checked = bool(child.first.is_checked())
    if not child_checked:
        raise CalibrationError("化学原料药及制剂未成功勾选")
    results.append({"label": "选择后校验", "medicine_parent_class": parent_class, "target_child_checked": child_checked})
    return {
        "message": "已悬浮医药并只选择“化学原料药及制剂”子项",
        "node_results": results,
    }


def _select_version(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    dialog = _ensure_filter_open(page)
    locator = _first_unique([dialog.locator("label:has-text('最后一个版本') input[type='radio']"), dialog.locator("input.ivu-radio-input[value='last']")], "项目版本：最后一个版本")
    checked = bool(locator.is_checked())
    if not checked:
        locator.locator("xpath=ancestor::label[1]").click()
        page.wait_for_timeout(500)
        checked = bool(locator.is_checked())
    if not checked:
        raise CalibrationError("最后一个版本选择后仍未选中")
    return {"message": "项目版本：最后一个版本已选中", "node_results": [{"label": "最后一个版本", "checked": checked}]}


def _fill_investment(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    return _fill_by_near_label(_ensure_filter_open(page), page, "投资金额", "5000")


def _fill_process_route(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    dialog = _ensure_filter_open(page)
    target = _first_unique([dialog.get_by_placeholder("请输入工艺路线"), dialog.locator("xpath=.//*[contains(normalize-space(), '工艺路线')]/following::input[1]")], "工艺路线输入框")
    target.fill("原料--反应")
    page.wait_for_timeout(300)
    return {"message": "工艺路线已输入：原料--反应", "node_results": [{"label": "工艺路线", "value": "原料--反应"}]}


def _submit_search(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    dialog = _ensure_filter_open(page)
    _first_unique([dialog.get_by_role("button", name="搜索", exact=True), dialog.locator(".ivu-modal-footer button:has-text('搜索')"), dialog.locator("button:has-text('搜索')")], "搜索按钮").click()
    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except PlaywrightTimeoutError:
        page.wait_for_timeout(1500)
    return {"message": "已点击搜索，请确认列表结果符合筛选条件"}


def _extract_list_projects(page: Page) -> list[dict[str, Any]]:
    projects = page.evaluate(
        """() => {
            const rows = Array.from(document.querySelectorAll('tbody.ivu-table-tbody tr, .ivu-table-row'));
            const picked = [];
            const clean = (text) => (text || '').replace(/\\s+/g, ' ').trim();
            for (const row of rows) {
                const titleEl = row.querySelector('p.project-name, .project-name, [class*=project-name]');
                if (!titleEl) continue;
                const name = clean(titleEl.innerText || titleEl.textContent);
                if (!name || name.length < 6) continue;
                const linkEl = titleEl.closest('a') || row.querySelector('a[href*="engineering"], a[href*="project"], a[href]');
                const href = linkEl ? linkEl.getAttribute('href') : '';
                const cells = Array.from(row.querySelectorAll('td')).map((td) => clean(td.innerText || td.textContent)).filter(Boolean);
                const rowText = clean(row.innerText || row.textContent);
                picked.push({
                    name,
                    href: href ? new URL(href, location.href).href : '',
                    row_text: rowText,
                    cells,
                });
            }
            return picked.slice(0, 30);
        }"""
    )
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for index, item in enumerate(projects or [], start=1):
        name = _clean_project_title(str(item.get("name") or ""))
        normalized = normalize_project_name(name)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(
            {
                "index": len(result) + 1,
                "name": name,
                "normalized_name": normalized,
                "url": item.get("href") or "",
                "row_text": item.get("row_text") or "",
                "cells": item.get("cells") or [],
            }
        )
    return result


def _match_list_projects_with_db(items: list[dict[str, Any]]) -> dict[str, Any]:
    summary = {"total": len(items), "new": 0, "need_fill": 0, "complete_skip": 0, "matched": 0}
    checked: list[dict[str, Any]] = []
    with session_scope() as session:
        for item in items:
            project = None
            if item.get("url"):
                project = session.scalar(select(Project).where(Project.url == item["url"]))
            if project is None:
                project = session.scalar(select(Project).where(Project.normalized_name == item["normalized_name"]))

            result = dict(item)
            if project is None:
                result.update({"dedupe_status": "new", "dedupe_reason": "本地未登记，后续需要进入详情采集", "project_id": None, "core_complete": False})
                summary["new"] += 1
            else:
                contacts = session.scalars(select(Contact).where(Contact.project_id == project.id)).all()
                has_core_contact = any((contact.name or "").strip() and (contact.phone or "").strip() for contact in contacts)
                result.update(
                    {
                        "dedupe_status": "complete_skip" if project.status == "completed" else "need_fill",
                        "dedupe_reason": "本地项目联系人已全部完成，可跳过" if project.status == "completed" else "本地项目尚未完成或只有部分联系人，需要继续补采",
                        "project_id": project.id,
                        "stored_url": project.url,
                        "core_complete": bool(has_core_contact or project.core_complete),
                        "project_status": project.status,
                        "contact_count": len(contacts),
                    }
                )
                summary["matched"] += 1
                if project.status == "completed":
                    summary["complete_skip"] += 1
                else:
                    summary["need_fill"] += 1
            checked.append(result)
    return {"summary": summary, "items": checked}


def _verify_list(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    links = page.locator("tbody.ivu-table-tbody p.project-name, p.project-name")
    count = links.count()
    if count < 1:
        raise CalibrationError("未定位到项目列表项")
    first_text = links.first.inner_text(timeout=3000).strip()
    list_items = _extract_list_projects(page)
    dedupe = _match_list_projects_with_db(list_items)
    summary = dedupe["summary"]
    event_log(
        "info",
        "校准",
        "calibration.verify_list",
        "列表页项目盘点完成",
        total=summary["total"],
        new=summary["new"],
        need_fill=summary["need_fill"],
        complete_skip=summary["complete_skip"],
    )
    for item in dedupe["items"]:
        event_log(
            "info",
            "校准",
            "calibration.verify_list.item",
            "列表项目去重判断",
            index=item["index"],
            project_name=item["name"],
            dedupe_status=item["dedupe_status"],
            reason=item["dedupe_reason"],
            project_id=item.get("project_id"),
        )
    return {
        "message": f"已定位项目列表，共发现 {count} 个候选节点；本页盘点 {summary['total']} 个：新项目 {summary['new']}，需补采 {summary['need_fill']}，可跳过 {summary['complete_skip']}",
        "node_results": [
            {"label": "项目列表", "count": count, "first_text": first_text},
            {"label": "本页去重汇总", **summary},
            {"label": "本页项目明细", "items": dedupe["items"]},
        ],
    }


def _find_next_page_control(page: Page) -> Locator | None:
    candidates = [
        page.locator(".ivu-page-next:not(.ivu-page-disabled)"),
        page.locator("li.ivu-page-next:not(.ivu-page-disabled)"),
        page.get_by_text("下一页", exact=True),
        page.locator("button:has-text('下一页'):not([disabled])"),
    ]
    for locator in candidates:
        try:
            if locator.count() >= 1 and locator.first.is_visible():
                return locator.first
        except Exception:
            continue
    return None


def _open_first_detail(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    links = page.locator("tbody.ivu-table-tbody p.project-name, p.project-name")
    if links.count() < 1:
        raise CalibrationError("没有可打开的项目列表项")
    inventory = _match_list_projects_with_db(_extract_list_projects(page))
    target = next((item for item in inventory["items"] if item["dedupe_status"] != "complete_skip"), None)
    if target is None:
        raise CalibrationError("当前页项目均已有完整联系人和电话；请执行下一页节点后再选择待采项目")
    target_index = int(target["index"]) - 1
    before_pages = list(page.context.pages)
    links.nth(target_index).click()
    page.wait_for_timeout(1200)
    pages = page.context.pages
    detail = pages[-1] if len(pages) > len(before_pages) else page
    detail.bring_to_front()
    detail.wait_for_timeout(800)
    return {
        "message": f"已按去重结果打开本页第一个待采项目：{target['name']}；未点击任何解锁按钮",
        "url": detail.url,
        "_page": detail,
        "node_results": [{"label": "待采项目选择", **target}],
    }


def _open_next_pending_project(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    listing = _pick_engineering_page(page)
    if listing is None and "engineeringInfo" in page.url and "projectDetail" not in page.url:
        listing = page
    if listing is None:
        raise CalibrationError("未找到工程信息列表页，请先关闭详情并返回原列表")
    skipped_pages: list[dict[str, Any]] = []
    for scan_no in range(1, 501):
        _ensure_session_ok(listing, "智能寻找下一待采项目")
        inventory = _match_list_projects_with_db(_extract_list_projects(listing))
        pending = [item for item in inventory["items"] if item["dedupe_status"] != "complete_skip"]
        active_page = _active_page_number(listing)
        event_log(
            "info", "校准", "calibration.project.smart_scan", "智能盘点当前页待采项目",
            page=active_page or "未知", total=len(inventory["items"]), pending=len(pending), scan_no=scan_no,
        )
        if pending:
            result = _open_first_detail(manager, listing)
            result["message"] = (
                f"智能扫描跳过 {len(skipped_pages)} 个已完成分页；" if skipped_pages else ""
            ) + result["message"].replace("已按去重结果打开本页第一个待采项目", "已按本页盘点结果打开下一待采项目")
            result.setdefault("node_results", []).insert(
                0,
                {
                    "label": "智能跨页扫描",
                    "skipped_page_count": len(skipped_pages),
                    "skipped_pages": skipped_pages,
                    "target_page": active_page,
                },
            )
            return result

        next_result = _next_page(manager, listing)
        if any(bool(item.get("loop_complete")) for item in next_result.get("node_results", [])):
            event_log(
                "info", "校准", "calibration.project.smart_complete", "智能扫描已到最后一页，没有剩余待采项目",
                scanned_pages=len(skipped_pages) + 1,
            )
            return {
                "message": f"智能扫描完成：共检查 {len(skipped_pages) + 1} 个分页，所有项目均已有完整联系人和电话",
                "url": listing.url,
                "_page": listing,
                "node_results": [
                    {
                        "label": "全部分页完成",
                        "loop_complete": True,
                        "skipped_page_count": len(skipped_pages) + 1,
                        "skipped_pages": skipped_pages + [{"page": active_page, "status": "complete"}],
                    }
                ],
            }
        skipped_pages.append(
            {
                "page": active_page,
                "total": len(inventory["items"]),
                "status": "complete_skip",
            }
        )
        _ensure_session_ok(listing, "智能翻页后校验")
        event_log(
            "info", "校准", "calibration.project.smart_next_page", "当前页无待采项目，已自动翻页并继续盘点",
            from_page=active_page or "未知", skipped_pages=len(skipped_pages),
        )
    raise CalibrationError("连续扫描 500 页仍未结束，已停止以防分页节点循环")


def _active_page_number(page: Page) -> int | None:
    candidates = page.locator(".ivu-page-item-active, li[aria-current='page'], .el-pager li.is-active")
    for index in range(candidates.count()):
        try:
            value = candidates.nth(index).inner_text(timeout=600).strip()
            if value.isdigit():
                return int(value)
        except Exception:
            continue
    return None


def _open_and_read_project_detail(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    if "projectDetail" not in detail.url:
        raise CalibrationError("当前不是项目详情页，请先执行“打开当前页下一待采项目”")
    title = _extract_detail_title(detail)
    cards = extract_contact_cards(detail)
    if not cards:
        raise CalibrationError("项目详情已打开，但没有提取到任何联系人")
    groups = group_contact_cards(cards)
    reveal_count = max((int(card.get("reveal_button_count") or 0) for card in cards), default=0)
    unmatched = [card for card in cards if card.get("masked") and card.get("reveal_index") is None]
    event_log(
        "info", "校准", "calibration.detail.extract", "项目详情业务信息一次性提取完成",
        project=title["clean_title"], company_count=len(groups), contact_count=len(cards), reveal_button_count=reveal_count,
    )
    for group in groups:
        event_log("info", "校准", "calibration.detail.extract.group", "提取单位及联系人", organization=group["organization"], contact_count=group["contact_count"])
    return {
        "message": f"已读取项目“{title['clean_title']}”：{len(groups)} 个单位、{len(cards)} 名联系人、{reveal_count} 个联系TA按钮",
        "url": detail.url,
        "_page": detail,
        "node_results": [
            {"label": "项目详情", "project_name": title["clean_title"], "project_url": detail.url},
            {"label": "提取汇总", "company_count": len(groups), "contact_count": len(cards), "reveal_button_count": reveal_count, "unmatched_masked_count": len(unmatched)},
            {"label": "单位及全部联系人", "groups": groups},
        ],
    }


def _ensure_calibration_project(detail: Page, title: str) -> int:
    filter_signature = FilterDefinition().signature()
    with session_scope() as session:
        project = session.scalar(select(Project).where(Project.normalized_name == normalize_project_name(title)))
        if project is None:
            project = Project(
                name=title,
                normalized_name=normalize_project_name(title),
                url=detail.url,
                status="detail_read",
                source="calibration",
                last_filter_signature=filter_signature,
            )
            session.add(project)
            session.flush()
        else:
            project.name = title
            project.url = project.url or detail.url
            project.last_filter_signature = project.last_filter_signature or filter_signature
        return project.id


def _save_calibration_contact(project_id: int, item: dict[str, Any]) -> bool:
    phone = normalize_phone(item.get("phone", ""))
    name = str(item.get("name") or "").strip()
    if not name or "*" in name or not phone or "*" in phone:
        return False
    with session_scope() as session:
        exists = session.scalar(select(Contact).where(Contact.project_id == project_id, Contact.name == name, Contact.phone == phone))
        if exists:
            return False
        session.add(
            Contact(
                project_id=project_id,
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
        )
    return True


def _finish_calibration_project(project_id: int, cards: list[dict[str, Any]]) -> dict[str, Any]:
    with session_scope() as session:
        project = session.get(Project, project_id)
        if project is None:
            raise CalibrationError("项目记录不存在，无法核验联系人结果")
        contacts = session.scalars(select(Contact).where(Contact.project_id == project_id)).all()
        completion = contact_completion(cards, contacts)
        project.core_complete = completion["resolved_contacts"] > 0
        project.status = str(completion["status"])
        previous: dict[str, Any] = {}
        try:
            previous = json.loads(project.extra_json or "{}")
        except Exception:
            previous = {}
        previous.update({"contact_cards": cards, "completion": completion})
        project.extra_json = json.dumps(previous, ensure_ascii=False)
        return completion


def _close_visible_contact_dialog(detail: Page) -> None:
    visible_dialog = detail.locator(
        ".ivu-modal-wrap:visible:has-text('联系人电话'), "
        ".el-dialog__wrapper:visible:has-text('联系人电话'), "
        ".layui-layer:visible:has-text('联系人电话')"
    )
    if visible_dialog.count() == 0:
        return
    candidates = [
        visible_dialog.get_by_role("button", name="关闭", exact=True),
        visible_dialog.locator("button:has-text('关闭')"),
        visible_dialog.locator(".ivu-modal-close, button.el-dialog__headerbtn, .layui-layer-close, .layui-layer-btn a"),
    ]
    clicked = False
    for locator in candidates:
        try:
            if locator.count() >= 1 and locator.first.is_visible():
                locator.first.click(timeout=3000)
                clicked = True
                break
        except Exception:
            continue
    if not clicked:
        detail.keyboard.press("Escape")
    try:
        visible_dialog.first.wait_for(state="hidden", timeout=3000)
    except Exception as exc:
        raise CalibrationError("联系人弹窗未完全关闭，已停止后续联系TA点击，避免遮罩导致错点或重复消耗额度") from exc
    detail.wait_for_timeout(200)


def _unlock_and_save_contacts(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    if "projectDetail" not in detail.url:
        raise CalibrationError("当前不是项目详情页，请先执行“打开并读取项目详情”")
    if not manager.settings.allow_reveal:
        raise CalibrationError("联系TA开关尚未开启，未执行任何付费点击")
    title = _extract_detail_title(detail)["clean_title"]
    cards = extract_contact_cards(detail)
    if not cards:
        raise CalibrationError("没有读取到上一节点应有的联系人清单")
    project_id = _ensure_calibration_project(detail, title)
    results: list[dict[str, Any]] = []
    for card in cards:
        if card.get("phone") and not card.get("masked"):
            created = _save_calibration_contact(project_id, card)
            results.append({"card_index": int(card["card_index"]) + 1, "organization": card.get("organization"), "masked_name": card.get("name"), "masked_phone": card.get("phone"), "status": "visible_saved", "created": created, "full_name": card.get("name"), "full_phone": card.get("phone")})
    with session_scope() as session:
        contacts = session.scalars(select(Contact).where(Contact.project_id == project_id)).all()
        completion_before = contact_completion(cards, contacts)
    resolved = set(completion_before["resolved_indexes"])
    buttons = detail.locator(".right .custom-operate").filter(has_text="联系TA")
    for card in cards:
        card_index = int(card.get("card_index") or 0)
        if card_index in resolved:
            continue
        reveal_index = card.get("reveal_index")
        if reveal_index is None or int(reveal_index) >= buttons.count():
            results.append({"card_index": card_index + 1, "masked_name": card.get("name"), "masked_phone": card.get("phone"), "status": "button_missing"})
            continue
        button = buttons.nth(int(reveal_index))
        if not button.is_visible():
            results.append({"card_index": card_index + 1, "masked_name": card.get("name"), "masked_phone": card.get("phone"), "status": "button_hidden"})
            continue
        event_log("info", "校准", "calibration.contact.reveal", "点击清单联系人对应的联系TA", project=title, card_index=card_index + 1, masked_name=card.get("name"), masked_phone=card.get("phone"))
        button.click()
        detail.wait_for_timeout(900)
        overlay = visible_overlay_text(detail)
        if is_quota_message(overlay):
            completion = _finish_calibration_project(project_id, cards)
            event_log("warn", "校准", "calibration.contact.quota", "网站提示额度限制，已保存此前成功联系人", project=title, **completion)
            raise CalibrationError(f"网站提示联系方式额度限制；此前成功联系人已保存：{overlay[:300]}")
        parsed = parse_contact_dialog(overlay, card)
        if parsed:
            created = _save_calibration_contact(project_id, parsed)
            resolved.add(card_index)
            results.append({"card_index": card_index + 1, "masked_name": card.get("name"), "masked_phone": card.get("phone"), "status": "saved", "created": created, "full_name": parsed.get("name"), "full_phone": parsed.get("phone"), "organization": parsed.get("organization")})
            event_log("info", "校准", "calibration.contact.saved", "联系人已补全并立即保存", project=title, card_index=card_index + 1, name=parsed.get("name"), phone=parsed.get("phone"), created=created)
        else:
            results.append({"card_index": card_index + 1, "masked_name": card.get("name"), "masked_phone": card.get("phone"), "status": "parse_failed", "overlay_preview": overlay[:300]})
            event_log("warn", "校准", "calibration.contact.parse_failed", "联系TA弹窗未解析到完整联系人", project=title, card_index=card_index + 1)
        _close_visible_contact_dialog(detail)
    completion = _finish_calibration_project(project_id, cards)
    status_label = {"completed": "完整成功", "partial": "半成功", "failed": "失败"}[str(completion["status"])]
    return {
        "message": f"当前项目联系人处理结束：{status_label}，共 {completion['total_contacts']} 人，已获得 {completion['resolved_contacts']} 人完整信息",
        "url": detail.url,
        "_page": detail,
        "node_results": [
            {"label": "项目处理结果", "project_id": project_id, "project_name": title, "status_label": status_label, **completion},
            {"label": "联系人补全明细", "items": results},
        ],
    }


def _verify_project_result(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    title = _extract_detail_title(detail)["clean_title"]
    cards = extract_contact_cards(detail)
    project_id = _ensure_calibration_project(detail, title)
    completion = _finish_calibration_project(project_id, cards)
    with session_scope() as session:
        contacts = session.scalars(select(Contact).where(Contact.project_id == project_id)).all()
        saved = [{"name": contact.name, "phone": contact.phone, "organization": contact.organization, "role": contact.role} for contact in contacts]
    status_label = {"completed": "完整成功", "partial": "半成功（至少一人可联系）", "failed": "失败（无人可联系）"}[str(completion["status"])]
    return {
        "message": f"项目核验结果：{status_label}；联系人 {completion['resolved_contacts']}/{completion['total_contacts']} 已完整",
        "url": detail.url,
        "_page": detail,
        "node_results": [
            {"label": "项目结果", "project_id": project_id, "project_name": title, "status_label": status_label, **completion},
            {"label": "已保存完整联系人", "count": len(saved), "items": saved},
        ],
    }


def _pick_detail_page(page: Page) -> Page:
    scored: list[tuple[int, Page]] = []
    for candidate in page.context.pages:
        if "keyscoops.com" not in candidate.url:
            continue
        score = 0
        if "engineeringInfo" not in candidate.url:
            score += 1
        try:
            text = candidate.locator("body").inner_text(timeout=1000)
            if "工程信息详情" in text:
                score += 5
            if "基本信息" in text and "联系人" in text:
                score += 3
            if candidate.locator("h1, .detail-title, .project-title").count() > 0:
                score += 2
        except Exception:
            pass
        scored.append((score, candidate))
    scored.sort(key=lambda item: item[0], reverse=True)
    if scored and scored[0][0] > 0:
        detail = scored[0][1]
        detail.bring_to_front()
        detail.wait_for_timeout(300)
        return detail
    return page


def _clean_project_title(text: str) -> str:
    title = re.sub(r"\s+", "", text).strip()
    title = re.sub(r"V\d+$", "", title, flags=re.IGNORECASE)
    return title


def _extract_detail_title(page: Page) -> dict[str, Any]:
    result = page.evaluate(
        """() => {
            const candidates = [];
            const elements = Array.from(document.querySelectorAll('h1, h2, .project-name, .project-title, [class*=title], [class*=name]'));
            for (const el of elements) {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                const text = (el.innerText || el.textContent || '').trim();
                if (!text) continue;
                if (rect.width <= 0 || rect.height <= 0 || style.visibility === 'hidden' || style.display === 'none') continue;
                const looksProject = /项目/.test(text) && text.length >= 12;
                if (!looksProject) continue;
                const nearTop = rect.top >= 80 && rect.top < 420;
                candidates.push({
                    text,
                    tag: el.tagName,
                    className: el.className || '',
                    top: rect.top,
                    left: rect.left,
                    width: rect.width,
                    height: rect.height,
                    score: (nearTop ? 10 : 0) + Math.min(text.length, 80) - rect.top * 0.01,
                });
            }
            candidates.sort((a, b) => b.score - a.score);
            return candidates[0] || null;
        }"""
    )
    if not result:
        raise CalibrationError("未定位到详情页项目标题")
    result["clean_title"] = _clean_project_title(result["text"])
    return result


def _read_detail_title(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    page = _pick_detail_page(page)
    title = _extract_detail_title(page)
    return {
        "message": f"已读取项目标题：{title['clean_title']}",
        "url": page.url,
        "_page": page,
        "node_results": [{"label": "详情标题", **title}],
    }


def _locate_contact_section(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    page = _pick_detail_page(page)
    section = _first_unique([page.locator("xpath=//*[contains(normalize-space(), '联系人') or contains(normalize-space(), '联系方式')]/ancestor::*[self::div or self::section][1]"), page.locator("body").filter(has_text="联系人")], "联系人区域")
    text = section.inner_text(timeout=3000).strip()[:500]
    return {"message": "已定位联系人/联系方式区域，请确认区域正确", "url": page.url, "_page": page, "node_results": [{"label": "联系人区域", "preview": text}]}


def _locate_reveal_button(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    page = _pick_detail_page(page)
    candidates = [
        page.locator("text=联系TA"),
        page.locator("button:has-text('联系TA')"),
        page.locator("a:has-text('联系TA')"),
        page.locator("button:has-text('查看')").filter(has_text="联系方式"),
        page.locator("button:has-text('获取')"),
        page.locator("button:has-text('解锁')"),
        page.locator("a:has-text('查看')").filter(has_text="联系方式"),
    ]
    results = []
    for locator in candidates:
        count = locator.count()
        results.append({"count": count})
        if count >= 1:
            target = locator.first
            text = target.inner_text(timeout=3000).strip()
            context = ""
            try:
                context = target.locator("xpath=ancestor::*[self::div or self::li or self::section][1]").inner_text(timeout=1000).strip()[:500]
            except Exception:
                context = ""
            return {"message": "已定位“联系TA”/解锁按钮，但没有点击", "url": page.url, "_page": page, "node_results": [{"label": "联系TA按钮", "count": count, "text": text, "context": context}]}
    raise CalibrationError(f"未定位到解锁按钮候选：{results}")


def _read_contact_cards(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    cards = extract_contact_cards(detail)
    if not cards:
        raise CalibrationError("未读取到任何 .contacts-item 联系人卡片")
    return {
        "message": f"已读取 {len(cards)} 个联系人卡片；请核对公司、联系人、岗位、地址和脱敏电话的归属",
        "url": detail.url,
        "_page": detail,
        "node_results": [{"label": "联系人卡片", "count": len(cards), "items": cards}],
    }


def _verify_reveal_guard(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    title = _extract_detail_title(detail)["clean_title"]
    buttons = detail.locator(".right .custom-operate:has-text('联系TA'), text=联系TA")
    visible_count = sum(1 for index in range(buttons.count()) if buttons.nth(index).is_visible())
    project_state: dict[str, Any] = {"exists": False, "core_complete": False, "project_id": None}
    with session_scope() as session:
        project = session.scalar(select(Project).where(Project.normalized_name == normalize_project_name(title)))
        if project:
            project_state = {"exists": True, "core_complete": bool(project.core_complete), "project_id": project.id}
    should_reveal = bool(manager.settings.allow_reveal and visible_count and not project_state["core_complete"])
    return {
        "message": (
            f"解锁安全门已检查：可见联系TA={visible_count}，付费开关={'开' if manager.settings.allow_reveal else '关'}，"
            f"本地核心数据={'完整，应跳过' if project_state['core_complete'] else '不完整'}"
        ),
        "url": detail.url,
        "_page": detail,
        "node_results": [{"label": "解锁安全门", "button_count": visible_count, "allow_reveal": manager.settings.allow_reveal, "should_reveal": should_reveal, **project_state}],
    }


def _reveal_one_contact(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    if not manager.settings.allow_reveal:
        raise CalibrationError("KYDW_ALLOW_REVEAL=false，安全锁生效，未点击联系TA；开启后才能测试此付费节点")
    title = _extract_detail_title(detail)["clean_title"]
    with session_scope() as session:
        existing = session.scalar(select(Project).where(Project.normalized_name == normalize_project_name(title)))
        if existing and existing.core_complete:
            raise CalibrationError("本地该项目已有完整联系人和电话，为避免浪费额度，禁止再次点击联系TA")
    buttons = detail.locator(".right .custom-operate:has-text('联系TA'), text=联系TA")
    target = next((buttons.nth(index) for index in range(buttons.count()) if buttons.nth(index).is_visible()), None)
    if target is None:
        raise CalibrationError("没有可见的联系TA按钮")
    target.click()
    detail.wait_for_timeout(900)
    overlay = visible_overlay_text(detail)
    if is_quota_message(overlay):
        raise CalibrationError(f"网站提示解锁额度限制：{overlay[:300]}")
    return {
        "message": "已按安全门许可点击一个联系TA，请确认弹窗及联系人对应关系",
        "url": detail.url,
        "_page": detail,
        "node_results": [{"label": "付费点击结果", "clicked": True, "overlay_preview": overlay[:500]}],
    }


def _parse_contact_dialog_step(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    overlay = visible_overlay_text(detail)
    cards = extract_contact_cards(detail)
    parsed = parse_contact_dialog(overlay, cards[0] if cards else {})
    if not parsed:
        raise CalibrationError(f"弹窗未解析到完整姓名和有效电话；弹窗预览={overlay[:300]}")
    return {
        "message": f"弹窗解析成功：{parsed['name']} / {parsed['phone']}",
        "url": detail.url,
        "_page": detail,
        "node_results": [{"label": "弹窗联系人", **parsed}],
    }


def _save_sample_contact(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    title = _extract_detail_title(detail)["clean_title"]
    overlay = visible_overlay_text(detail)
    cards = extract_contact_cards(detail)
    parsed = parse_contact_dialog(overlay, cards[0] if cards else {})
    if not parsed:
        raise CalibrationError("当前没有可保存的完整弹窗联系人，请先执行并校验上一节点")
    phone = normalize_phone(parsed["phone"])
    with session_scope() as session:
        project = session.scalar(select(Project).where(Project.normalized_name == normalize_project_name(title)))
        if project is None:
            project = Project(name=title, normalized_name=normalize_project_name(title), url=detail.url, status="detail_read", source="calibration")
            session.add(project)
            session.flush()
        else:
            project.url = project.url or detail.url
        contact = session.scalar(select(Contact).where(Contact.project_id == project.id, Contact.name == parsed["name"], Contact.phone == phone))
        created = contact is None
        if contact is None:
            contact = Contact(
                project_id=project.id,
                name=parsed["name"],
                phone=phone,
                organization=parsed.get("organization") or None,
                role=parsed.get("role") or None,
                responsibility=parsed.get("responsibility") or None,
                landline=parsed.get("landline") or None,
                wechat=parsed.get("wechat") or None,
                address=parsed.get("address") or None,
                raw_json=json.dumps(parsed, ensure_ascii=False),
            )
            session.add(contact)
        project.core_complete = True
        project.status = "completed"
        session.flush()
        project_id = project.id
    event_log("info", "校准", "calibration.save_sample_contact", "测试联系人已增量入库", project=title, name=parsed["name"], phone=phone, created=created)
    return {
        "message": f"测试联系人已{'新增' if created else '查重确认'}入库：{title} / {parsed['name']} / {phone}",
        "url": detail.url,
        "_page": detail,
        "node_results": [{"label": "入库结果", "project_id": project_id, "created": created, "project": title, **parsed}],
    }


def _close_contact_dialog(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    close = detail.locator(".ivu-modal-wrap:visible .ivu-modal-close, .el-dialog__wrapper:visible button.el-dialog__headerbtn")
    if close.count() < 1:
        raise CalibrationError("当前没有可见的联系方式弹窗关闭按钮")
    close.first.click()
    detail.wait_for_timeout(400)
    return {"message": "联系方式弹窗已关闭，项目详情页仍保留", "url": detail.url, "_page": detail}


def _pick_engineering_page(page: Page) -> Page | None:
    for candidate in page.context.pages:
        if "engineeringInfo" in candidate.url and "projectDetail" not in candidate.url:
            return candidate
    return None


def _close_detail_return_list(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    detail = _pick_detail_page(page)
    listing = _pick_engineering_page(page)
    if listing is None:
        raise CalibrationError("未找到仍然保留的工程信息列表标签页")
    if detail is not listing and not detail.is_closed():
        detail.close()
    listing.bring_to_front()
    listing.wait_for_timeout(400)
    return {"message": "项目详情已关闭，已返回原筛选列表", "url": listing.url, "_page": listing}


def _check_page_remaining(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    listing = _pick_engineering_page(page) or page
    if "engineeringInfo" not in listing.url or "projectDetail" in listing.url:
        raise CalibrationError("当前不是工程信息列表页，无法盘点本页剩余项目")
    inventory = _match_list_projects_with_db(_extract_list_projects(listing))
    pending = [item for item in inventory["items"] if item["dedupe_status"] != "complete_skip"]
    completed = len(inventory["items"]) - len(pending)
    node = {
        "label": "当前页剩余项目",
        "total": len(inventory["items"]),
        "completed_or_skipped": completed,
        "remaining": len(pending),
        "page_complete": not pending,
        "next_project": pending[0]["name"] if pending else "",
        "items": pending,
    }
    if pending:
        node["batch_next_key"] = "open_next_pending_project"
        event_log(
            "info", "校准", "calibration.page.remaining", "当前页仍有待采项目，下一轮继续本页",
            total=len(inventory["items"]), completed=completed, remaining=len(pending), next_project=pending[0]["name"],
        )
        return {
            "message": f"当前页共 {len(inventory['items'])} 项，已完成/跳过 {completed} 项，剩余 {len(pending)} 项；下一项目：{pending[0]['name']}；循环将返回打开下一待采项目",
            "url": listing.url,
            "_page": listing,
            "node_results": [node],
        }
    event_log(
        "info", "校准", "calibration.page.complete", "当前页项目已全部完成，可以进入下一页",
        total=len(inventory["items"]), completed=completed,
    )
    return {
        "message": f"当前页共 {len(inventory['items'])} 项，均已完成或跳过；允许进入下一页",
        "url": listing.url,
        "_page": listing,
        "node_results": [node],
    }


def _next_page(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    listing = _pick_engineering_page(page) or page
    inventory = _match_list_projects_with_db(_extract_list_projects(listing))
    pending = [item for item in inventory["items"] if item["dedupe_status"] != "complete_skip"]
    if pending:
        event_log(
            "info", "校准", "calibration.page.continue", "当前页仍有待采项目，本轮不翻页",
            remaining=len(pending), next_project=pending[0]["name"],
        )
        return {
            "message": f"当前页还有 {len(pending)} 个待采/待补项目，本轮保持当前页；下一轮将处理“{pending[0]['name']}”",
            "url": listing.url,
            "_page": listing,
            "node_results": [{"label": "当前页继续", "page_complete": False, "remaining": len(pending), "next_project": pending[0]["name"]}],
        }
    control = _find_next_page_control(listing)
    if control is None:
        return {
            "message": "当前页项目均已完成，并且已经是最后一页；循环可以正常结束",
            "url": listing.url,
            "_page": listing,
            "node_results": [{"label": "全部分页完成", "available": False, "page_complete": True, "loop_complete": True}],
        }
    before = listing.locator("tbody.ivu-table-tbody p.project-name").first.inner_text().strip()
    control.click()
    listing.wait_for_timeout(1800)
    after = listing.locator("tbody.ivu-table-tbody p.project-name").first.inner_text().strip()
    if before == after:
        raise CalibrationError("点击下一页后首个项目没有变化，请检查分页节点或加载状态")
    return {"message": "当前页项目均已完成，已点击下一页且列表内容发生变化", "url": listing.url, "_page": listing, "node_results": [{"label": "分页变化", "page_complete": True, "before_first": before, "after_first": after}]}


def _verify_next_page(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    listing = _pick_engineering_page(page) or page
    result = _verify_list(manager, listing)
    result["message"] = f"下一页循环入口校验成功；{result['message']}"
    result["url"] = listing.url
    result["_page"] = listing
    # 无论本页是否有待采项目，都交给智能打开节点处理；它会自动跳过整页已完成数据。
    result.setdefault("node_results", []).append(
        {"label": "分页循环路由", "batch_next_key": "open_next_pending_project"}
    )
    return result


def _save_snapshot(manager: CalibrationManager, page: Page) -> dict[str, Any]:
    page = _pick_detail_page(page)
    path = manager._write_completed_snapshot()
    return {"message": f"校准快照已保存：{path}", "url": page.url, "_page": page, "node_results": [{"label": "校准快照", "path": str(path)}]}


_STEP_HANDLERS: dict[str, Callable[[CalibrationManager, Page], dict[str, Any]]] = {
    "open_home_check_login": _open_home_check_login,
    "handle_login_conflict": _handle_login_conflict,
    "verify_home_index": _verify_home_index,
    "click_engineering_tab": _click_engineering_tab,
    "verify_engineering_page": _verify_engineering_page,
    "open_filter": _open_filter,
    "select_medicine_api_preparation": _select_medicine_api_preparation,
    "select_version": _select_version,
    "fill_investment": _fill_investment,
    "fill_process_route": _fill_process_route,
    "submit_search": _submit_search,
    "verify_list": _verify_list,
    "open_next_pending_project": _open_next_pending_project,
    "open_and_read_project_detail": _open_and_read_project_detail,
    "unlock_and_save_contacts": _unlock_and_save_contacts,
    "verify_project_result": _verify_project_result,
    "close_detail_return_list": _close_detail_return_list,
    "check_page_remaining": _check_page_remaining,
    "next_page": _next_page,
    "verify_next_page": _verify_next_page,
    "save_snapshot": _save_snapshot,
}
