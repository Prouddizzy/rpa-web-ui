from __future__ import annotations

import json
import logging
import threading
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import get_settings


logger = logging.getLogger("kydw.timeline")


FLOW_STEPS: dict[str, list[dict[str, str]]] = {
    "idle": [{"key": "idle", "label": "空闲"}],
    "login": [
        {"key": "browser.connect", "label": "连接 Edge"},
        {"key": "login.open", "label": "打开登录页"},
        {"key": "login.verify", "label": "验证登录"},
        {"key": "control.release", "label": "释放控制"},
    ],
    "probe": [
        {"key": "browser.connect", "label": "连接 Edge"},
        {"key": "login.verify", "label": "验证登录"},
        {"key": "probe.engineering", "label": "探测工程页"},
        {"key": "probe.filter", "label": "探测高级筛选"},
        {"key": "probe.detail", "label": "探测详情页"},
        {"key": "control.release", "label": "释放控制"},
    ],
    "calibration": [
        {"key": "calibration.start", "label": "开始校准"},
        {"key": "calibration.open_home_check_login", "label": "首页预填"},
        {"key": "calibration.handle_login_conflict", "label": "登录冲突"},
        {"key": "calibration.verify_home_index", "label": "会员首页"},
        {"key": "calibration.click_engineering_tab", "label": "点击工程Tab"},
        {"key": "calibration.verify_engineering_page", "label": "校验工程页"},
        {"key": "calibration.open_filter", "label": "打开筛选"},
        {"key": "calibration.select_medicine_api_preparation", "label": "医药子项"},
        {"key": "calibration.select_version", "label": "选择版本"},
        {"key": "calibration.fill_investment", "label": "投资金额"},
        {"key": "calibration.fill_process_route", "label": "工艺路线"},
        {"key": "calibration.submit_search", "label": "搜索"},
        {"key": "calibration.verify_list", "label": "校验列表"},
        {"key": "calibration.open_next_pending_project", "label": "打开下一待采项目"},
        {"key": "calibration.open_and_read_project_detail", "label": "读取项目详情"},
        {"key": "calibration.unlock_and_save_contacts", "label": "补全全部联系人"},
        {"key": "calibration.verify_project_result", "label": "核验项目结果"},
        {"key": "calibration.close_detail_return_list", "label": "返回列表"},
        {"key": "calibration.check_page_remaining", "label": "检查本页剩余项目"},
        {"key": "calibration.next_page", "label": "下一页"},
        {"key": "calibration.verify_next_page", "label": "循环入口"},
        {"key": "calibration.save_snapshot", "label": "保存快照"},
        {"key": "calibration.completed", "label": "校准完成"},
        {"key": "control.release", "label": "释放控制"},
    ],
    "crawl": [
        {"key": "browser.connect", "label": "连接 Edge"},
        {"key": "state.detect", "label": "识别现场"},
        {"key": "login.open_home", "label": "打开首页"},
        {"key": "login.verify", "label": "检测登录态"},
        {"key": "engineering.open", "label": "点击工程信息"},
        {"key": "filter.verify", "label": "检查筛选"},
        {"key": "filter.apply", "label": "应用并复核筛选"},
        {"key": "list.discover", "label": "读取列表"},
        {"key": "list.dedupe", "label": "项目去重"},
        {"key": "detail.open", "label": "打开详情"},
        {"key": "detail.extract", "label": "读取项目及全部联系人"},
        {"key": "contact.reveal_guard", "label": "解锁安全门"},
        {"key": "contact.reveal", "label": "点击联系TA"},
        {"key": "contact.dialog", "label": "解析联系方式弹窗"},
        {"key": "result.save", "label": "保存结果"},
        {"key": "detail.close", "label": "关闭详情"},
        {"key": "list.next_page", "label": "进入下一页"},
        {"key": "crawl.summary", "label": "汇总结果"},
        {"key": "control.release", "label": "释放控制"},
    ],
}


@dataclass(slots=True)
class RuntimeState:
    mode: str = "idle"
    status: str = "idle"
    current_stage: str = "idle"
    current_step: str = "空闲"
    current_url: str = ""
    current_page: int | None = None
    current_page_item_index: int | None = None
    current_page_item_total: int | None = None
    current_project: str = ""
    current_project_url: str = ""
    current_contact_index: int | None = None
    current_contact_total: int | None = None
    current_contact_name: str = ""
    current_contact_phone: str = ""
    current_company: str = ""
    current_company_count: int | None = None
    page_completed_count: int = 0
    page_pending_count: int = 0
    login_ok: bool = False
    filter_ok: bool = False
    last_result_name: str = ""
    last_result_phone: str = ""
    last_result_status: str = ""
    action_started_at: str = ""
    action_duration_ms: int = 0
    attempt_no: int | None = None
    reveal_count: int = 0
    reveal_limit: int = 0
    message: str = ""
    control_released: bool = True
    updated_at: str = ""


@dataclass(slots=True)
class TimelineEvent:
    time: str
    level: str
    module: str
    stage: str
    message: str
    fields: dict[str, Any] = field(default_factory=dict)


class RuntimeMonitor:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state = RuntimeState(updated_at=self._now())
        self._events: deque[TimelineEvent] = deque(maxlen=1000)

    def set_state(self, **updates: Any) -> dict[str, Any]:
        with self._lock:
            for key, value in updates.items():
                if hasattr(self._state, key):
                    setattr(self._state, key, value)
            self._state.updated_at = self._now()
            return self.snapshot()

    def event(self, level: str, module: str, stage: str, message: str, **fields: Any) -> dict[str, Any]:
        event = TimelineEvent(
            time=self._now(),
            level=level,
            module=module,
            stage=stage,
            message=message,
            fields={key: _json_safe(value) for key, value in fields.items() if value not in (None, "")},
        )
        with self._lock:
            self._events.append(event)
            self._append_jsonl(event)
        text_fields = " | ".join(f"{key}={value}" for key, value in event.fields.items())
        text = f"【科易多闻】【{module}】{message}"
        if text_fields:
            text = f"{text} | {text_fields}"
        getattr(logger, _python_level(level), logger.info)(text)
        return asdict(event)

    def snapshot(self) -> dict[str, Any]:
        data = _json_safe(asdict(self._state))
        data["flow_steps"] = FLOW_STEPS.get(self._state.mode, FLOW_STEPS["idle"])
        return data

    def timeline(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            return [_json_safe(asdict(item)) for item in list(self._events)[-limit:]]

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _append_jsonl(event: TimelineEvent) -> None:
        settings = get_settings()
        path = settings.log_dir / "timeline.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(_json_safe(asdict(event)), ensure_ascii=False, default=str) + "\n")


def _json_safe(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _python_level(level: str) -> str:
    return {
        "调试": "debug",
        "信息": "info",
        "警告": "warning",
        "错误": "error",
        "严重": "critical",
    }.get(level, "info")


runtime = RuntimeMonitor()


def set_runtime(**updates: Any) -> dict[str, Any]:
    return runtime.set_state(**updates)


def event_log(level: str, module: str, stage: str, message: str, **fields: Any) -> dict[str, Any]:
    return runtime.event(level, module, stage, message, **fields)
