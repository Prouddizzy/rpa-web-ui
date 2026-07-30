from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml
from playwright.sync_api import Locator, Page


class SelectorError(RuntimeError):
    pass


@dataclass(slots=True)
class ResolvedNode:
    locator: Locator
    strategy: dict[str, Any]
    count: int


class SelectorRegistry:
    def __init__(self, path: Path | None = None) -> None:
        source = path or Path(str(files("kydw.browser").joinpath("selectors.yaml")))
        self.path = source
        self.data = yaml.safe_load(source.read_text(encoding="utf-8"))

    @property
    def site(self) -> dict[str, str]:
        return self.data["site"]

    def node(self, page_name: str, node_key: str) -> dict[str, Any]:
        try:
            return self.data["pages"][page_name][node_key]
        except KeyError as exc:
            raise SelectorError(f"选择器配置不存在: {page_name}.{node_key}") from exc

    def resolve(
        self,
        page: Page,
        page_name: str,
        node_key: str,
        *,
        scope: Locator | None = None,
        require_unique: bool | None = None,
    ) -> ResolvedNode:
        spec = self.node(page_name, node_key)
        base: Page | Locator = scope or page
        errors: list[str] = []
        for strategy in spec.get("strategies", []):
            locator = self._build(base, strategy)
            count = locator.count()
            if count == 0:
                errors.append(f"{strategy}: 0")
                continue
            unique = require_unique if require_unique is not None else not spec.get("multiple", False)
            if unique and count != 1:
                errors.append(f"{strategy}: {count} (应为1)")
                continue
            return ResolvedNode(locator=locator, strategy=strategy, count=count)
        if spec.get("required", False):
            raise SelectorError(f"节点定位失败 {page_name}.{node_key}: {'; '.join(errors)}")
        empty = page.locator("[data-kydw-node-does-not-exist]")
        return ResolvedNode(locator=empty, strategy={}, count=0)

    @staticmethod
    def _build(base: Page | Locator, strategy: dict[str, Any]) -> Locator:
        kind = strategy["type"]
        value = strategy["value"]
        exact = bool(strategy.get("exact", False))
        if kind == "css":
            return base.locator(value)
        if kind == "text":
            return base.get_by_text(value, exact=exact)
        if kind == "placeholder":
            return base.get_by_placeholder(value, exact=exact)
        if kind == "label":
            return base.get_by_label(value, exact=exact)
        if kind == "role":
            return base.get_by_role(strategy["role"], name=value, exact=exact)
        raise SelectorError(f"未知选择器策略: {kind}")

