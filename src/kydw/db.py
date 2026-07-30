from __future__ import annotations

from contextlib import contextmanager
import json
import re
from typing import Iterator

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


_settings = get_settings()
_connect_args = {"check_same_thread": False} if _settings.database_url.startswith("sqlite") else {}
engine = create_engine(_settings.database_url, future=True, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def init_db() -> None:
    from . import models  # noqa: F401
    from .domain import normalize_project_name
    from .models import Contact, Project, ProjectAttempt

    Base.metadata.create_all(bind=engine)
    # SQLite 的 create_all 不会给旧表补列；按列名做幂等迁移，保留既有联系人数据。
    if engine.dialect.name == "sqlite":
        existing_columns = {column["name"] for column in inspect(engine).get_columns("contacts")}
        contact_columns = {
            "department": "VARCHAR(240)",
            "email": "VARCHAR(320)",
            "company_address": "VARCHAR(1000)",
            "extra_json": "TEXT",
        }
        with engine.begin() as connection:
            for name, sql_type in contact_columns.items():
                if name not in existing_columns:
                    connection.execute(text(f"ALTER TABLE contacts ADD COLUMN {name} {sql_type}"))
        run_columns = {column["name"] for column in inspect(engine).get_columns("runs")}
        run_column_defs = {
            "reveal_limit": "INTEGER NOT NULL DEFAULT 0",
            "run_mode": "VARCHAR(40) NOT NULL DEFAULT 'continuous'",
            "max_projects": "INTEGER",
            "current_project_id": "INTEGER",
            "current_project_reveal_count": "INTEGER NOT NULL DEFAULT 0",
            "current_project_reveal_limit": "INTEGER NOT NULL DEFAULT 0",
            "target_project_ids_json": "TEXT",
        }
        with engine.begin() as connection:
            for name, sql_type in run_column_defs.items():
                if name not in run_columns:
                    connection.execute(text(f"ALTER TABLE runs ADD COLUMN {name} {sql_type}"))
    # 旧采集表把标题尾部的 V1/V2 当成项目名。启动时做幂等修复，避免列表去重失效。
    with SessionLocal() as session:
        projects = session.scalars(select(Project).order_by(Project.id)).all()
        occupied = {project.normalized_name: project.id for project in projects}
        for project in projects:
            clean_name = re.sub(r"\s*[vV]\.?\s*\d+(?:\s*已更新)?\s*$", "", project.name).strip()
            normalized = normalize_project_name(clean_name)
            conflict_id = occupied.get(normalized)
            if conflict_id not in (None, project.id):
                continue
            occupied.pop(project.normalized_name, None)
            project.name = clean_name
            project.normalized_name = normalized
            occupied[normalized] = project.id
        contacts = session.scalars(select(Contact).order_by(Contact.id)).all()
        for contact in contacts:
            raw: dict = {}
            try:
                raw = json.loads(contact.raw_json or "{}")
            except Exception:
                raw = {}
            if not contact.department and contact.role and re.search(r"(部|科|处|中心|办公室|事业部|项目组|车间)$", contact.role):
                contact.department = contact.role
                contact.role = None
            contact.department = contact.department or raw.get("department") or None
            contact.email = contact.email or raw.get("email") or None
            contact.company_address = contact.company_address or raw.get("company_address") or contact.address or None
            contact.extra_json = contact.extra_json or json.dumps(raw.get("extra_fields") or {}, ensure_ascii=False)

        # 早期正式流程在 DOMContentLoaded 后立即读标题，网站异步数据尚未返回时会被误报为节点漂移。
        # 保留证据和错误文本，但从待人工失败中移出，并让没有任何联系人数据的项目重新进入安全采集队列。
        load_race_attempts = session.scalars(
            select(ProjectAttempt).where(
                ProjectAttempt.status == "failed",
                ProjectAttempt.stage == "detail_verify",
                ProjectAttempt.error_message == "详情页项目标题未定位或为空",
            )
        ).all()
        affected_project_ids: set[int] = set()
        for attempt in load_race_attempts:
            attempt.status = "superseded"
            attempt.error_code = "DETAIL_LOAD_RACE"
            affected_project_ids.add(attempt.project_id)
        for project_id in affected_project_ids:
            project = session.get(Project, project_id)
            if project is None:
                continue
            has_contact = session.scalar(select(Contact.id).where(Contact.project_id == project_id).limit(1)) is not None
            if not has_contact and project.status in {"failed", "retry_wait"}:
                project.status = "discovered"
                project.core_complete = False
        session.commit()


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
