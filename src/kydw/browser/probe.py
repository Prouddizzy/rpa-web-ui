from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import NodeHealth
from .selectors import SelectorRegistry


def probe_page_nodes(
    session: Session,
    page,
    registry: SelectorRegistry,
    page_name: str,
    *,
    scope=None,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
) -> list[dict]:
    results: list[dict] = []
    node_specs = registry.data["pages"].get(page_name, {})
    for node_key, spec in node_specs.items():
        if only is not None and node_key not in only:
            continue
        if exclude is not None and node_key in exclude:
            continue
        try:
            resolved = registry.resolve(
                page,
                page_name,
                node_key,
                scope=scope,
                require_unique=not spec.get("multiple", False),
            )
            status = "ok" if resolved.count else ("missing" if spec.get("required") else "optional_missing")
            details = str(resolved.strategy) if resolved.strategy else None
            count = resolved.count
        except Exception as exc:
            status, count, details = "failed", 0, str(exc)
        record = session.scalar(
            select(NodeHealth).where(NodeHealth.page == page_name, NodeHealth.node_key == node_key)
        )
        if record is None:
            record = NodeHealth(page=page_name, node_key=node_key)
            session.add(record)
        record.status = status
        record.match_count = count
        record.details = details
        results.append({"page": page_name, "node": node_key, "status": status, "count": count, "details": details})
    session.flush()
    return results
