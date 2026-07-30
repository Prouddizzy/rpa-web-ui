from __future__ import annotations


PROJECT_TRANSITIONS: dict[str, set[str]] = {
    "discovered": {"detail_read", "retry_wait", "failed", "partial", "completed", "skipped"},
    "detail_read": {"awaiting_reveal", "partial", "completed", "retry_wait", "failed", "skipped"},
    "awaiting_reveal": {"partial", "completed", "quota_paused", "retry_wait", "failed"},
    "retry_wait": {"detail_read", "awaiting_reveal", "partial", "completed", "failed", "skipped"},
    "quota_paused": {"awaiting_reveal", "partial", "completed", "failed"},
    "failed": {"retry_wait", "partial", "completed", "skipped"},
    "partial": {"detail_read", "awaiting_reveal", "partial", "completed", "failed", "skipped"},
    "completed": {"completed"},
    "skipped": {"retry_wait", "skipped"},
}


def ensure_project_transition(current: str, target: str) -> None:
    allowed = PROJECT_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise ValueError(f"非法项目状态转换: {current} -> {target}")
