from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class FilterDefinition:
    industry: str = "医药"
    subcategory: str = "化学原料药及制剂"
    project_version: str = "最后一个版本"
    investment_min: int = 5000
    investment_max: int | None = None
    investment_unit: str = "万"
    process_route: str = "原料--反应"

    def canonical(self) -> dict[str, Any]:
        return asdict(self)

    def signature(self) -> str:
        payload = json.dumps(self.canonical(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_project_name(value: str) -> str:
    text = value.replace("\u3000", " ").strip()
    # 项目列表/详情标题会把阶段版本显示成尾随的 V1、V2……，它不是项目名的一部分。
    text = re.sub(r"\s*[vV]\.?\s*\d+(?:\s*已更新)?\s*$", "", text)
    text = re.sub(r"\s+", "", text)
    return text.casefold()


def normalize_phone(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip().replace(".0", "")
    text = re.sub(r"[^0-9+\-转]", "", text)
    return text


def is_valid_phone(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    return 7 <= len(digits) <= 15
