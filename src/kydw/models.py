from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class FilterTask(TimestampMixin, Base):
    __tablename__ = "filter_tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160), unique=True)
    signature: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    definition_json: Mapped[str] = mapped_column(Text)
    last_verified_json: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    runs: Mapped[list[Run]] = relationship(back_populates="task")


class Run(TimestampMixin, Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("filter_tasks.id"), index=True)
    status: Mapped[str] = mapped_column(String(40), default="pending", index=True)
    current_page: Mapped[int] = mapped_column(Integer, default=1)
    current_project: Mapped[str | None] = mapped_column(String(500))
    processed_count: Mapped[int] = mapped_column(Integer, default=0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    reveal_count: Mapped[int] = mapped_column(Integer, default=0)
    reveal_limit: Mapped[int] = mapped_column(Integer, default=0)
    current_project_id: Mapped[int | None] = mapped_column(Integer)
    current_project_reveal_count: Mapped[int] = mapped_column(Integer, default=0)
    current_project_reveal_limit: Mapped[int] = mapped_column(Integer, default=0)
    target_project_ids_json: Mapped[str | None] = mapped_column(Text)
    run_mode: Mapped[str] = mapped_column(String(40), default="continuous")
    max_projects: Mapped[int | None] = mapped_column(Integer)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    pause_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    task: Mapped[FilterTask] = relationship(back_populates="runs")
    attempts: Mapped[list[ProjectAttempt]] = relationship(back_populates="run")


class Project(TimestampMixin, Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    external_id: Mapped[str | None] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(600))
    normalized_name: Mapped[str] = mapped_column(String(600), unique=True, index=True)
    url: Mapped[str | None] = mapped_column(String(1000), unique=True)
    status: Mapped[str] = mapped_column(String(40), default="discovered", index=True)
    core_complete: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    source: Mapped[str] = mapped_column(String(40), default="crawler")
    extra_json: Mapped[str | None] = mapped_column(Text)
    last_filter_signature: Mapped[str | None] = mapped_column(String(64), index=True)

    contacts: Mapped[list[Contact]] = relationship(back_populates="project", cascade="all, delete-orphan")
    attempts: Mapped[list[ProjectAttempt]] = relationship(back_populates="project")
    status_events: Mapped[list[ProjectStatusEvent]] = relationship(back_populates="project")


class Contact(TimestampMixin, Base):
    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("project_id", "name", "phone", name="uq_project_contact_phone"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    organization: Mapped[str | None] = mapped_column(String(500))
    name: Mapped[str] = mapped_column(String(160))
    department: Mapped[str | None] = mapped_column(String(240))
    role: Mapped[str | None] = mapped_column(String(240))
    responsibility: Mapped[str | None] = mapped_column(String(500))
    phone: Mapped[str] = mapped_column(String(120))
    landline: Mapped[str | None] = mapped_column(String(120))
    wechat: Mapped[str | None] = mapped_column(String(240))
    email: Mapped[str | None] = mapped_column(String(320))
    company_address: Mapped[str | None] = mapped_column(String(1000))
    address: Mapped[str | None] = mapped_column(String(1000))
    extra_json: Mapped[str | None] = mapped_column(Text)
    raw_json: Mapped[str | None] = mapped_column(Text)

    project: Mapped[Project] = relationship(back_populates="contacts")


class ProjectAttempt(TimestampMixin, Base):
    __tablename__ = "project_attempts"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    status: Mapped[str] = mapped_column(String(40), default="pending", index=True)
    stage: Mapped[str] = mapped_column(String(80), default="open_detail")
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    error_code: Mapped[str | None] = mapped_column(String(80), index=True)
    error_message: Mapped[str | None] = mapped_column(Text)
    screenshot_path: Mapped[str | None] = mapped_column(String(1000))
    snapshot_path: Mapped[str | None] = mapped_column(String(1000))
    retry_requested: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    retry_mode: Mapped[str | None] = mapped_column(String(40))

    run: Mapped[Run | None] = relationship(back_populates="attempts")
    project: Mapped[Project] = relationship(back_populates="attempts")


class ProjectStatusEvent(Base):
    __tablename__ = "project_status_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(40))
    to_status: Mapped[str] = mapped_column(String(40), index=True)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    project: Mapped[Project] = relationship(back_populates="status_events")


class RevealAction(Base):
    __tablename__ = "reveal_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    contact_index: Mapped[int | None] = mapped_column(Integer)
    masked_name: Mapped[str | None] = mapped_column(String(160))
    masked_phone: Mapped[str | None] = mapped_column(String(120))
    outcome: Mapped[str] = mapped_column(String(40), default="clicked", index=True)
    result_name: Mapped[str | None] = mapped_column(String(160))
    result_phone: Mapped[str | None] = mapped_column(String(120))
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class NodeHealth(TimestampMixin, Base):
    __tablename__ = "node_health"

    id: Mapped[int] = mapped_column(primary_key=True)
    page: Mapped[str] = mapped_column(String(100), index=True)
    node_key: Mapped[str] = mapped_column(String(160), index=True)
    status: Mapped[str] = mapped_column(String(30), default="unknown")
    match_count: Mapped[int] = mapped_column(Integer, default=0)
    details: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("page", "node_key", name="uq_page_node"),)
