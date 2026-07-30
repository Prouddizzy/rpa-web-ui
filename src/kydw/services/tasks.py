from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain import FilterDefinition
from ..models import FilterTask


DEFAULT_TASK_NAME = "医药-化学原料药及制剂-5000万以上-原料反应"


def ensure_default_task(session: Session) -> FilterTask:
    definition = FilterDefinition()
    signature = definition.signature()
    task = session.scalar(select(FilterTask).where(FilterTask.signature == signature))
    if task:
        return task
    task = FilterTask(
        name=DEFAULT_TASK_NAME,
        signature=signature,
        definition_json=json.dumps(definition.canonical(), ensure_ascii=False, sort_keys=True),
    )
    session.add(task)
    session.flush()
    return task

