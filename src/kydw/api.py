from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from .auth import AuthService, SessionIdentity
from .calibration import CalibrationError, CalibrationManager
from .config import get_settings
from .db import init_db, session_scope
from .domain import FilterDefinition
from .job_manager import JobManager
from .logging_config import configure_logging
from .models import Contact, FilterTask, NodeHealth, Project, ProjectAttempt, ProjectStatusEvent, RevealAction, Run
from .runtime import runtime
from .services.excel_export import export_contacts
from .services.tasks import ensure_default_task


settings = get_settings()
configure_logging()
init_db()
with session_scope() as _session:
    ensure_default_task(_session)

app = FastAPI(title="科易多闻采集工作台", version="0.1.0")
auth = AuthService(settings)
jobs = JobManager(settings)
calibration = CalibrationManager(settings)
bearer = HTTPBearer(auto_error=False)
frontend_dist = settings.root_dir / "frontend" / "dist"


class LoginPayload(BaseModel):
    username: str
    password: str


class RetryPayload(BaseModel):
    project_ids: list[int] = Field(min_length=1)
    task_id: int | None = None


class StartPayload(BaseModel):
    task_id: int | None = None


class CalibrationSetStepPayload(BaseModel):
    key: str | None = None
    index: int | None = None


class CalibrationNeedsFixPayload(BaseModel):
    reason: str = ""


class CalibrationNotePayload(BaseModel):
    note: str = ""


class CalibrationRunStepsPayload(BaseModel):
    keys: list[str] = Field(min_length=1)
    repeat: int = Field(default=1, ge=0, le=100)


class TaskPayload(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    industry: str = "医药"
    subcategory: str
    project_version: str = "最后一个版本"
    investment_min: int = Field(ge=0)
    investment_max: int | None = Field(default=None, ge=0)
    investment_unit: str = "万"
    process_route: str


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> SessionIdentity:
    if credentials is None:
        raise HTTPException(401, "请先登录管理界面")
    identity = auth.verify(credentials.credentials)
    if identity is None:
        raise HTTPException(401, "登录已过期")
    return identity


@app.post("/api/auth/login")
def login(payload: LoginPayload):
    result = auth.login(payload.username, payload.password)
    if result is None:
        raise HTTPException(401, "账号或密码错误")
    token, identity = result
    return {"token": token, "username": identity.username, "role": identity.role}


@app.get("/api/auth/me")
def me(identity: Annotated[SessionIdentity, Depends(current_user)]):
    return {"username": identity.username, "role": identity.role}


@app.get("/api/dashboard")
def dashboard(_: Annotated[SessionIdentity, Depends(current_user)]):
    with session_scope() as session:
        now_shanghai = datetime.now(ZoneInfo("Asia/Shanghai"))
        start_shanghai = now_shanghai.replace(hour=0, minute=0, second=0, microsecond=0)
        # SQLite 将 DateTime 存为 UTC 无时区值，查询边界也使用 UTC naive，避免跨日偏移。
        start_utc = start_shanghai.astimezone(timezone.utc).replace(tzinfo=None)
        total = session.scalar(select(func.count(Project.id))) or 0
        completed = session.scalar(select(func.count(Project.id)).where(Project.status == "completed")) or 0
        partial = session.scalar(select(func.count(Project.id)).where(Project.status == "partial")) or 0
        failed = session.scalar(select(func.count(Project.id)).where(Project.status == "failed")) or 0
        contacts = session.scalar(select(func.count(Contact.id))) or 0
        active_ids = jobs.active_run_ids()
        latest = session.scalar(select(Run).where(Run.id.in_(active_ids)).order_by(Run.started_at.desc()).limit(1)) if active_ids else None
        if latest is None:
            latest = session.scalar(
                select(Run).order_by(func.coalesce(Run.started_at, Run.created_at).desc(), Run.id.desc()).limit(1)
            )
        unhealthy = session.scalar(select(func.count(NodeHealth.id)).where(NodeHealth.status.in_(["failed", "missing"]))) or 0
        today_discovered = session.scalar(select(func.count(Project.id)).where(Project.created_at >= start_utc)) or 0
        today_contacts = session.scalar(select(func.count(Contact.id)).where(Contact.created_at >= start_utc)) or 0
        today_action_clicks = session.scalar(
            select(func.count(RevealAction.id)).where(RevealAction.created_at >= start_utc)
        ) or 0
        legacy_reveal_baseline = 0
        legacy_quota_prompts = 0
        today_runs = session.scalars(select(Run).where(Run.started_at >= start_utc)).all()
        for today_run in today_runs:
            audited = session.scalar(
                select(func.count(RevealAction.id)).where(RevealAction.run_id == today_run.id)
            ) or 0
            legacy_reveal_baseline += max(int(today_run.reveal_count or 0) - int(audited), 0)
            audited_quota = session.scalar(
                select(func.count(RevealAction.id)).where(
                    RevealAction.run_id == today_run.id,
                    RevealAction.outcome == "quota_reached",
                )
            ) or 0
            if today_run.status == "website_quota_paused" and not audited_quota:
                legacy_quota_prompts += 1
        today_reveal_clicks = int(today_action_clicks) + legacy_reveal_baseline
        today_reveal_success = session.scalar(
            select(func.count(RevealAction.id)).where(RevealAction.created_at >= start_utc, RevealAction.outcome == "success")
        ) or 0
        today_quota_prompts = session.scalar(
            select(func.count(RevealAction.id)).where(RevealAction.created_at >= start_utc, RevealAction.outcome == "quota_reached")
        ) or 0
        today_quota_prompts = int(today_quota_prompts) + legacy_quota_prompts

        def today_status_count(status: str) -> int:
            event_count = session.scalar(
                select(func.count(func.distinct(ProjectStatusEvent.project_id))).where(
                    ProjectStatusEvent.created_at >= start_utc,
                    ProjectStatusEvent.to_status == status,
                )
            ) or 0
            if event_count:
                return int(event_count)
            return int(session.scalar(
                select(func.count(Project.id)).where(Project.updated_at >= start_utc, Project.status == status)
            ) or 0)
        runtime_state = runtime.snapshot()
        # 服务重启会清空进程内运行态；用数据库断点恢复只读监控信息，绝不自动续跑。
        if latest is not None and runtime_state.get("status") == "idle":
            project = session.get(Project, latest.current_project_id) if latest.current_project_id else None
            paused_steps = {
                "website_quota_paused": "网站额度已达上限",
                "local_quota_paused": "本地单项目保护暂停",
                "waiting_login": "等待人工恢复登录",
                "waiting_human": "等待人工处理现场",
                "safe_paused": "安全暂停",
                "paused": "任务已暂停",
                "stopped": "任务已结束",
                "failed": "任务执行失败",
                "completed": "采集任务已完成",
            }
            runtime_state.update({
                "mode": "crawl",
                "status": latest.status,
                "current_stage": "contact.reveal" if "quota" in latest.status else "control.release",
                "current_step": paused_steps.get(latest.status, latest.status),
                "current_page": latest.current_page,
                "current_project": latest.current_project or "",
                "current_project_url": project.url if project and project.url else "",
                "reveal_count": latest.current_project_reveal_count,
                "reveal_limit": latest.current_project_reveal_limit or settings.reveal_limit_per_run,
                "message": latest.message or "",
                "control_released": latest.status not in {"running", "pending"},
            })
        return {
            "projects_total": total,
            "projects_completed": completed,
            "projects_partial": partial,
            "projects_pending": max(total - completed - partial - failed, 0),
            "projects_failed": failed,
            "contacts_total": contacts,
            "today": {
                "discovered": int(today_discovered),
                "completed": today_status_count("completed"),
                "partial": today_status_count("partial"),
                "failed": today_status_count("failed"),
                "contacts": int(today_contacts),
                "reveal_clicks": int(today_reveal_clicks),
                "reveal_success": int(today_reveal_success) if not legacy_reveal_baseline else min(int(today_reveal_clicks), int(today_contacts)),
                "reveal_success_estimated": bool(legacy_reveal_baseline),
                "quota_prompts": int(today_quota_prompts),
            },
            "node_unhealthy": unhealthy,
            "login_status": jobs.login_status,
            "login_message": jobs.login_message,
            "probe_status": jobs.probe_status,
            "probe_message": jobs.probe_message,
            "probe_current_step": jobs.probe_current_step,
            "probe_current_url": jobs.probe_current_url,
            "probe_last_error": jobs.probe_last_error,
            "latest_run": serialize_run(latest) if latest else None,
            "runtime": runtime_state,
            "calibration": calibration.snapshot(),
            "reveal_enabled": settings.allow_reveal,
            "reveal_limit_per_run": settings.reveal_limit_per_run,
            "reveal_limit_per_project": settings.reveal_limit_per_run,
        }


@app.get("/api/tasks")
def tasks(_: Annotated[SessionIdentity, Depends(current_user)]):
    with session_scope() as session:
        rows = session.scalars(select(FilterTask).order_by(FilterTask.id)).all()
        return [
            {
                "id": row.id,
                "name": row.name,
                "enabled": row.enabled,
                "definition": json.loads(row.definition_json),
                "last_verified": json.loads(row.last_verified_json) if row.last_verified_json else None,
            }
            for row in rows
        ]


@app.post("/api/tasks")
def create_task(payload: TaskPayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    definition = FilterDefinition(
        industry=payload.industry,
        subcategory=payload.subcategory,
        project_version=payload.project_version,
        investment_min=payload.investment_min,
        investment_max=payload.investment_max,
        investment_unit=payload.investment_unit,
        process_route=payload.process_route,
    )
    with session_scope() as session:
        existing = session.scalar(
            select(FilterTask).where(or_(FilterTask.name == payload.name, FilterTask.signature == definition.signature()))
        )
        if existing:
            raise HTTPException(409, "任务名称或筛选条件已经存在")
        task = FilterTask(
            name=payload.name,
            signature=definition.signature(),
            definition_json=json.dumps(definition.canonical(), ensure_ascii=False, sort_keys=True),
        )
        session.add(task)
        session.flush()
        return {"id": task.id, "name": task.name}


@app.get("/api/runs")
def runs(_: Annotated[SessionIdentity, Depends(current_user)], limit: int = Query(30, ge=1, le=200)):
    with session_scope() as session:
        return [
            serialize_run(row)
            for row in session.scalars(
                select(Run).order_by(func.coalesce(Run.started_at, Run.created_at).desc(), Run.id.desc()).limit(limit)
            ).all()
        ]


@app.get("/api/runtime")
def runtime_state(_: Annotated[SessionIdentity, Depends(current_user)]):
    return runtime.snapshot()


@app.get("/api/timeline")
def timeline(_: Annotated[SessionIdentity, Depends(current_user)], limit: int = Query(120, ge=20, le=1000)):
    return runtime.timeline(limit)


@app.get("/api/calibration")
def calibration_state(_: Annotated[SessionIdentity, Depends(current_user)]):
    snapshot = calibration.snapshot()
    run_id = snapshot.get("delegated_run_id")
    if run_id:
        with session_scope() as session:
            run = session.get(Run, run_id)
            if run:
                snapshot["batch_status"] = "running" if run.status in {"pending", "running"} else run.status
                snapshot["status"] = snapshot["batch_status"]
                snapshot["batch_message"] = run.message or snapshot.get("batch_message", "")
    return snapshot


@app.post("/api/calibration/start")
def calibration_start(_: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.start()
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/step/run")
def calibration_step_run(_: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.run_current_step()
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/steps/run")
def calibration_steps_run(payload: CalibrationRunStepsPayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        production_cycle = {
            "open_next_pending_project", "open_and_read_project_detail", "unlock_and_save_contacts",
            "verify_project_result", "close_detail_return_list", "check_page_remaining",
        }
        if production_cycle.issubset(set(payload.keys)):
            with session_scope() as session:
                task = ensure_default_task(session)
                task_id = task.id
            if payload.repeat == 1:
                run_id = jobs.start_validation_one(task_id)
                return calibration.delegate_workflow(run_id, "validation_single", payload.keys)
            if payload.repeat == 0:
                run_id = jobs.start_main(task_id)
                return calibration.delegate_workflow(run_id, "continuous", payload.keys)
        return calibration.run_steps(payload.keys, payload.repeat)
    except (CalibrationError, RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/step/confirm")
def calibration_step_confirm(_: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.confirm_current_step()
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/step/retry")
def calibration_step_retry(_: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.retry_current_step()
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/step/set")
def calibration_step_set(payload: CalibrationSetStepPayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.set_current_step(key=payload.key, index=payload.index)
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/step/needs-fix")
def calibration_step_needs_fix(payload: CalibrationNeedsFixPayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.mark_current_step_needs_fix(payload.reason)
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/step/mark-ok")
def calibration_step_mark_ok(payload: CalibrationNotePayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.mark_current_step_ok(payload.note)
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/step/note")
def calibration_step_note(payload: CalibrationNotePayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.update_current_step_note(payload.note)
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/sync")
def calibration_sync(_: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        return calibration.sync_current_state()
    except CalibrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/calibration/stop")
def calibration_stop(_: Annotated[SessionIdentity, Depends(current_user)]):
    snapshot = calibration.snapshot()
    delegated_run_id = snapshot.get("delegated_run_id")
    if delegated_run_id and delegated_run_id in jobs.active_run_ids():
        jobs.stop(delegated_run_id)
    return calibration.stop()


@app.post("/api/runs/start")
def start_run(payload: StartPayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        run_id = jobs.start_main(payload.task_id)
        return {"run_id": run_id}
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/runs/validate-one")
def validate_one_project(payload: StartPayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        run_id = jobs.start_validation_one(payload.task_id)
        return {"run_id": run_id, "mode": "validation_single"}
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/runs/{run_id}/pause")
def pause_run(run_id: int, _: Annotated[SessionIdentity, Depends(current_user)]):
    jobs.pause(run_id)
    return {"ok": True}


@app.post("/api/runs/{run_id}/stop")
def stop_run(run_id: int, _: Annotated[SessionIdentity, Depends(current_user)]):
    jobs.stop(run_id)
    return {"ok": True}


@app.post("/api/automation/terminate")
def terminate_automation(_: Annotated[SessionIdentity, Depends(current_user)]):
    jobs.terminate_automation()
    return {"ok": True}


@app.post("/api/runs/{run_id}/resume")
def resume_run(run_id: int, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        jobs.resume(run_id)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/browser/login")
def browser_login(_: Annotated[SessionIdentity, Depends(current_user)]):
    jobs.start_login()
    return {"status": jobs.login_status, "message": jobs.login_message}


@app.post("/api/browser/probe")
def browser_probe(_: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        jobs.start_probe()
        return {"status": jobs.probe_status, "message": jobs.probe_message}
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/browser/probe/pause")
def browser_probe_pause(_: Annotated[SessionIdentity, Depends(current_user)]):
    jobs.pause_probe()
    return {"status": jobs.probe_status, "message": jobs.probe_message}


@app.post("/api/browser/probe/stop")
def browser_probe_stop(_: Annotated[SessionIdentity, Depends(current_user)]):
    jobs.stop_probe()
    return {"status": jobs.probe_status, "message": jobs.probe_message}


@app.get("/api/projects")
def projects(
    _: Annotated[SessionIdentity, Depends(current_user)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    keyword: str = "",
    status: str = "",
):
    with session_scope() as session:
        conditions = []
        if keyword:
            conditions.append(or_(Project.name.contains(keyword), Project.url.contains(keyword)))
        if status:
            conditions.append(Project.status == status)
        query = select(Project).options(selectinload(Project.contacts)).where(*conditions).order_by(Project.id.desc())
        count_query = select(func.count(Project.id)).where(*conditions)
        total = session.scalar(count_query) or 0
        rows = session.scalars(query.offset((page - 1) * page_size).limit(page_size)).all()
        signatures = {row.last_filter_signature for row in rows if row.last_filter_signature}
        batch_names = {
            task.signature: task.name
            for task in session.scalars(select(FilterTask).where(FilterTask.signature.in_(signatures))).all()
        } if signatures else {}

        def iso_utc(value: datetime | None) -> str | None:
            if value is None:
                return None
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.isoformat()

        def collection_time(project: Project) -> str | None:
            acquired = max((contact.created_at for contact in project.contacts), default=None)
            return iso_utc(acquired or project.updated_at or project.created_at)

        return {
            "total": total,
            "items": [
                {
                    "id": row.id,
                    "name": row.name,
                    "url": row.url,
                    "status": row.status,
                    "core_complete": row.core_complete,
                    "source": row.source,
                    "batch_signature": row.last_filter_signature,
                    "batch_name": (
                        batch_names.get(row.last_filter_signature, f"筛选批次 {row.last_filter_signature[:8]}")
                        if row.last_filter_signature
                        else "历史导入/未关联筛选"
                    ),
                    "collection_time": collection_time(row),
                    "contacts": [
                        {
                            "id": contact.id,
                            "name": contact.name,
                            "phone": contact.phone,
                            "organization": contact.organization,
                            "department": contact.department,
                            "role": contact.role,
                            "company_address": contact.company_address or contact.address,
                            "email": contact.email,
                            "wechat": contact.wechat,
                            "landline": contact.landline,
                        }
                        for contact in row.contacts
                    ],
                }
                for row in rows
            ],
        }


@app.get("/api/failures")
def failures(_: Annotated[SessionIdentity, Depends(current_user)], limit: int = Query(300, ge=1, le=1000)):
    with session_scope() as session:
        attempts = session.scalars(
            select(ProjectAttempt)
            .options(selectinload(ProjectAttempt.project))
            .where(ProjectAttempt.status == "failed")
            .order_by(ProjectAttempt.id.desc())
            .limit(limit)
        ).all()
        seen: set[int] = set()
        result = []
        for row in attempts:
            if row.project_id in seen or row.project.status == "completed":
                continue
            seen.add(row.project_id)
            result.append(
                {
                    "attempt_id": row.id,
                    "project_id": row.project_id,
                    "project_name": row.project.name,
                    "project_url": row.project.url,
                    "stage": row.stage,
                    "error_code": row.error_code,
                    "error_message": row.error_message,
                    "attempt_no": row.attempt_no,
                    "screenshot_path": row.screenshot_path,
                    "snapshot_path": row.snapshot_path,
                    "created_at": row.created_at.isoformat(),
                }
            )
        return result


@app.post("/api/failures/retry")
def retry_failures(payload: RetryPayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        run_id = jobs.retry_projects(payload.project_ids, payload.task_id)
        return {"run_id": run_id, "project_ids": payload.project_ids}
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/projects/recover")
def recover_projects(payload: RetryPayload, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        run_id = jobs.recover_discovered_projects(payload.project_ids, payload.task_id)
        return {"run_id": run_id, "project_ids": payload.project_ids, "mode": "discovered_recovery"}
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/nodes")
def nodes(_: Annotated[SessionIdentity, Depends(current_user)]):
    with session_scope() as session:
        rows = session.scalars(select(NodeHealth).order_by(NodeHealth.page, NodeHealth.node_key)).all()
        return [
            {
                "page": row.page,
                "node": row.node_key,
                "status": row.status,
                "match_count": row.match_count,
                "details": row.details,
                "updated_at": row.updated_at.isoformat(),
            }
            for row in rows
        ]


@app.get("/api/logs")
def logs(_: Annotated[SessionIdentity, Depends(current_user)], lines: int = Query(300, ge=20, le=2000)):
    path = settings.log_dir / "kydw.log"
    if not path.exists():
        return {"lines": []}
    content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"lines": content[-lines:]}


@app.get("/api/export")
def export(_: Annotated[SessionIdentity, Depends(current_user)]):
    output = settings.data_dir / "exports" / f"contacts-{datetime.now():%Y%m%d-%H%M%S}.xlsx"
    with session_scope() as session:
        export_contacts(session, output)
    return FileResponse(output, filename=output.name)


@app.get("/api/evidence")
def evidence(path: str, _: Annotated[SessionIdentity, Depends(current_user)]):
    requested = Path(path).resolve()
    allowed = [settings.screenshot_dir.resolve(), settings.snapshot_dir.resolve()]
    if not any(requested.is_relative_to(root) for root in allowed) or not requested.exists():
        raise HTTPException(404, "证据文件不存在")
    return FileResponse(requested)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.post("/api/runs/{run_id}/continue-local-limit")
def continue_local_limit(run_id: int, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        jobs.continue_local_limit(run_id)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"status": "ok"}


@app.post("/api/runs/{run_id}/continue-website-quota")
def continue_website_quota(run_id: int, _: Annotated[SessionIdentity, Depends(current_user)]):
    try:
        jobs.continue_website_quota_once(run_id)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"status": "ok"}


@app.get("/{full_path:path}")
def frontend(full_path: str):
    candidate = frontend_dist / full_path
    if full_path and candidate.is_file():
        return FileResponse(candidate)
    index = frontend_dist / "index.html"
    if index.exists():
        return FileResponse(index)
    raise HTTPException(503, "前端尚未构建，请先在 frontend 目录执行 pnpm build")


def serialize_run(row: Run) -> dict:
    return {
        "id": row.id,
        "task_id": row.task_id,
        "status": row.status,
        "current_page": row.current_page,
        "current_project": row.current_project,
        "processed_count": row.processed_count,
        "success_count": row.success_count,
        "failure_count": row.failure_count,
        "reveal_count": row.reveal_count,
        "reveal_limit": row.reveal_limit,
        "current_project_id": row.current_project_id,
        "current_project_reveal_count": row.current_project_reveal_count,
        "current_project_reveal_limit": row.current_project_reveal_limit,
        "run_mode": row.run_mode,
        "max_projects": row.max_projects,
        "message": row.message,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }
