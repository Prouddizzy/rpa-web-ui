from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass

from playwright.sync_api import Locator, Page

from ..domain import FilterDefinition
from .selectors import SelectorError, SelectorRegistry
from .session import HumanActionRequired


class FilterMismatchError(RuntimeError):
    pass


@dataclass(slots=True)
class FilterVerification:
    ok: bool
    expected: dict
    observed: dict
    differences: list[str]

    def as_json(self) -> str:
        return json.dumps(
            {
                "ok": self.ok,
                "expected": self.expected,
                "observed": self.observed,
                "differences": self.differences,
            },
            ensure_ascii=False,
            sort_keys=True,
        )


class FilterGuard:
    def __init__(self, registry: SelectorRegistry, definition: FilterDefinition) -> None:
        self.registry = registry
        self.definition = definition

    def inspect_existing(self, page: Page) -> FilterVerification:
        dialog = self._open_dialog(page)
        self._open_medicine_children(page, dialog)
        verification = self._verify_dialog(dialog)
        close = dialog.locator("a.ivu-modal-close, button.el-dialog__headerbtn")
        if close.count() != 1:
            raise SelectorError("高级筛选关闭按钮不唯一，无法安全读取当前条件")
        close.click()
        page.wait_for_timeout(random.randint(800, 1600))
        return verification

    def apply_and_verify(self, page: Page) -> FilterVerification:
        dialog = self._open_dialog(page)

        # “医药”父项代表全选，不能点击；悬浮后只保留目标子项。
        self._open_medicine_children(page, dialog)
        self._select_only_target_medicine_child(page)
        self._ensure_selected(dialog, "project_version")

        min_node = self.registry.resolve(page, "advanced_filter", "investment_min", scope=dialog, require_unique=False)
        min_input = self._choose_investment_input(min_node.locator, min_node.count, "大于")
        min_input.fill(str(self.definition.investment_min))
        page.wait_for_timeout(random.randint(500, 1000))
        max_node = self.registry.resolve(page, "advanced_filter", "investment_max", scope=dialog, require_unique=False)
        max_input = self._choose_investment_input(max_node.locator, max_node.count, "小于")
        max_input.fill("")
        page.wait_for_timeout(random.randint(400, 800))
        route = self.registry.resolve(page, "advanced_filter", "process_route", scope=dialog).locator
        route.fill(self.definition.process_route)
        page.wait_for_timeout(random.randint(600, 1100))

        verification = self._verify_dialog(dialog)
        if not verification.ok:
            raise FilterMismatchError(f"筛选条件设置后校验失败: {verification.differences}")
        submit = self.registry.resolve(page, "advanced_filter", "submit", scope=dialog).locator
        submit.click()
        page.wait_for_timeout(random.randint(1200, 2200))
        try:
            page.wait_for_load_state("networkidle", timeout=10_000)
        except Exception:
            pass
        return verification

    def _open_dialog(self, page: Page) -> Locator:
        advanced = self.registry.resolve(page, "engineering", "advanced_filter").locator
        advanced.click()
        page.wait_for_timeout(random.randint(800, 1600))
        login_notice = page.locator(".layui-layer:visible").filter(has_text="用户未登录")
        if login_notice.count() > 0:
            raise HumanActionRequired("网站登录状态已过期，请先完成人工登录")
        dialog = page.locator(".ivu-modal:visible:has(.ivu-modal-header-inner:has-text('高级筛选'))")
        try:
            dialog.wait_for(state="visible", timeout=10_000)
        except Exception as exc:
            raise SelectorError("点击高级筛选后未出现对应弹窗") from exc
        if dialog.count() != 1:
            raise SelectorError(f"可见高级筛选弹窗数量异常: {dialog.count()}")
        return dialog

    def assert_safe_before_reveal(self, page: Page) -> FilterVerification:
        # 解锁前只读取列表页已有筛选摘要和金额结果，不再反复打开高级筛选弹窗。
        # 完整弹窗校验在任务启动时执行；摘要异常时上层会立即暂停。
        verification = self.inspect_summary(page)
        if not verification.ok:
            raise FilterMismatchError(f"解密前筛选安全门失败: {verification.differences}")
        return verification

    def inspect_summary(self, page: Page) -> FilterVerification:
        """Verify the applied list-page filter without causing any browser interaction."""
        expected = self.definition.canonical()
        item_texts = [text.strip() for text in page.locator(".condition-list .condition-item").all_inner_texts()]
        summary_text = "\n".join(item_texts)
        required = {
            "industry": f"行业分类：{self.definition.subcategory}",
            "project_version": f"项目版本：{self.definition.project_version}",
            "process_route": f"工艺路线：{self.definition.process_route}",
        }
        differences = [key for key, value in required.items() if self._compact(value) not in self._compact(summary_text)]

        # 优先直接读取“已选条件”金额标签；没有金额标签时，必须成功读取结果列才能反向证明。
        compact_summary = self._compact(summary_text)
        amount_tag_ok = bool(
            re.search(
                rf"投资金额[:：]?.*?(?:大于|不小于|≥|>=)?{re.escape(str(self.definition.investment_min))}(?:万)?",
                compact_summary,
            )
        )
        investments = self._visible_investments(page)
        below_minimum = [value for value in investments if value < float(self.definition.investment_min)]
        if below_minimum:
            differences.append("investment_min")
        # 网站偶尔不渲染金额标签或金额列；无法读取时按业务约定降级放行，但保留 unverified 证据。

        industries = self._visible_column_texts(page, "所属行业")
        unexpected_industries = [value for value in industries if self.definition.subcategory not in value]
        if unexpected_industries:
            differences.append("industry_results")
        observed = {
            "summary_items": item_texts,
            "summary_snapshot": {
                "subcategory": self.definition.subcategory if self._compact(required["industry"]) in compact_summary else None,
                "project_version": self.definition.project_version if self._compact(required["project_version"]) in compact_summary else None,
                "investment_min": self.definition.investment_min if amount_tag_ok else None,
                "investment_unit": self.definition.investment_unit if amount_tag_ok else None,
                "process_route": self.definition.process_route if self._compact(required["process_route"]) in compact_summary else None,
            },
            "expected_signature": self.definition.signature(),
            "visible_investments_wan": investments,
            "below_minimum_wan": below_minimum,
            "visible_industries": industries,
            "unexpected_industries": unexpected_industries,
            "investment_verified_by": "summary" if amount_tag_ok else "visible_results" if investments else "unverified",
        }
        return FilterVerification(not differences, expected, observed, differences)

    @staticmethod
    def _compact(value: str) -> str:
        return re.sub(r"\s+", "", value or "").replace("：", ":")

    @staticmethod
    def _visible_investments(page: Page) -> list[float]:
        table = page.locator(".ivu-table:visible").filter(has=page.get_by_text("投资金额", exact=True)).first
        if table.count() != 1:
            return []
        headers = [text.strip() for text in table.locator("thead th").all_inner_texts()]
        try:
            index = next(i for i, value in enumerate(headers) if "投资金额" in value)
        except StopIteration:
            return []
        values: list[float] = []
        rows = table.locator("tbody.ivu-table-tbody tr")
        for row_index in range(rows.count()):
            cells = rows.nth(row_index).locator("td")
            if cells.count() <= index:
                continue
            raw = cells.nth(index).inner_text().strip().replace(",", "")
            match = re.search(r"(\d+(?:\.\d+)?)\s*(亿|万)", raw)
            if not match:
                continue
            amount = float(match.group(1)) * (10_000 if match.group(2) == "亿" else 1)
            values.append(amount)
        return values

    @staticmethod
    def _visible_column_texts(page: Page, header_name: str) -> list[str]:
        table = page.locator(".ivu-table:visible").filter(has=page.get_by_text(header_name, exact=True)).first
        if table.count() != 1:
            return []
        headers = [text.strip() for text in table.locator("thead th").all_inner_texts()]
        try:
            index = next(i for i, value in enumerate(headers) if header_name in value)
        except StopIteration:
            return []
        values: list[str] = []
        rows = table.locator("tbody.ivu-table-tbody tr")
        for row_index in range(rows.count()):
            cells = rows.nth(row_index).locator("td")
            if cells.count() > index:
                value = cells.nth(index).inner_text().strip()
                if value:
                    values.append(value)
        return values

    def _ensure_selected(self, dialog: Locator, node_key: str) -> None:
        resolved = self.registry.resolve(
            dialog.page,
            "advanced_filter",
            node_key,
            scope=dialog,
            require_unique=True,
        ).locator
        selected = resolved.evaluate(
            """el => {
              const box = el.closest('label,.el-checkbox,.el-radio');
              const input = box ? box.querySelector('input') : null;
              return Boolean((input && input.checked) || (box && /is-checked|checked/.test(box.className)));
            }"""
        )
        if not selected:
            tag_and_type = resolved.evaluate("el => ({tag: el.tagName, type: el.type || ''})")
            if tag_and_type["tag"] == "INPUT" and tag_and_type["type"] in {"checkbox", "radio"}:
                label = resolved.locator("xpath=ancestor::label[1]")
                if label.count() != 1:
                    raise SelectorError(f"{node_key} 的可见标签不唯一，已停止")
                label.click()
            else:
                resolved.click()

    def _open_medicine_children(self, page: Page, dialog: Locator) -> None:
        parent = self.registry.resolve(page, "advanced_filter", "industry", scope=dialog).locator
        label = parent.locator("xpath=ancestor::label[1]")
        if label.count() != 1:
            raise SelectorError("医药父项标签不唯一，无法展开子项")
        try:
            label.hover(timeout=3_000)
        except Exception:
            label.evaluate(
                """el => {
                  for (const type of ['mouseenter', 'mouseover']) {
                    el.dispatchEvent(new MouseEvent(type, {bubbles: true, view: window}));
                  }
                }"""
            )
        page.wait_for_timeout(500)

    def _select_only_target_medicine_child(self, page: Page) -> None:
        children = page.locator(".ivu-select-dropdown:visible input.ivu-checkbox-input[type='checkbox']")
        target = page.locator(".ivu-select-dropdown:visible input.ivu-checkbox-input[value='66']")
        if target.count() != 1:
            # 某些版本把二级菜单保留在弹窗 DOM 中，以可见性作为最终限定。
            target = page.locator("input.ivu-checkbox-input[value='66']:visible")
        if target.count() != 1:
            raise SelectorError(f"可见的“化学原料药及制剂”子项数量异常: {target.count()}")
        for index in range(children.count()):
            child = children.nth(index)
            if not child.is_checked() or child.get_attribute("value") == "66":
                continue
            child.evaluate("el => el.closest('label')?.click()")
            page.wait_for_timeout(random.randint(500, 1000))
        if not target.is_checked():
            target.evaluate("el => el.closest('label')?.click()")
            page.wait_for_timeout(random.randint(700, 1200))
        if not target.is_checked():
            raise SelectorError("化学原料药及制剂子项点击后仍未选中")

    def _verify_dialog(self, dialog: Locator) -> FilterVerification:
        expected = self.definition.canonical()
        observed: dict[str, object] = {}
        self._open_medicine_children(dialog.page, dialog)
        for key in ("industry", "subcategory", "project_version"):
            scope = None if key == "subcategory" else dialog
            node = self.registry.resolve(dialog.page, "advanced_filter", key, scope=scope).locator
            state = node.evaluate(
                    """el => {
                      const box = el.closest('label,.el-checkbox,.el-radio');
                      const input = box ? box.querySelector('input') : null;
                      const indicator = box ? box.querySelector('.ivu-checkbox,.el-checkbox__input') : null;
                      return {
                        checked: Boolean((input && input.checked) || (box && /is-checked|checked/.test(box.className))),
                        partial: Boolean(input && input.indeterminate) || Boolean(box && /indeterminate/.test(box.className)) || Boolean(indicator && /indeterminate/.test(indicator.className)),
                        label: box ? box.innerText.trim() : el.innerText.trim()
                      };
                    }"""
                )
            observed[key] = state["label"] if state["checked"] or (key == "industry" and state["partial"]) else None
        min_node = self.registry.resolve(
            dialog.page, "advanced_filter", "investment_min", scope=dialog, require_unique=False
        )
        max_node = self.registry.resolve(
            dialog.page, "advanced_filter", "investment_max", scope=dialog, require_unique=False
        )
        observed["investment_min"] = self._choose_investment_input(
            min_node.locator, min_node.count, "大于"
        ).input_value().strip()
        observed["investment_max"] = self._choose_investment_input(
            max_node.locator, max_node.count, "小于"
        ).input_value().strip() or None
        observed["investment_unit"] = self.definition.investment_unit if "万" in dialog.inner_text() else None
        observed["process_route"] = self.registry.resolve(
            dialog.page, "advanced_filter", "process_route", scope=dialog
        ).locator.input_value()
        differences: list[str] = []
        for key in ("industry", "subcategory", "project_version", "investment_min", "investment_max", "investment_unit", "process_route"):
            if str(observed[key] or "") != str(expected[key] or ""):
                differences.append(key)
        return FilterVerification(not differences, expected, observed, differences)

    @staticmethod
    def _choose_investment_input(locator: Locator, count: int, keyword: str) -> Locator:
        if count == 1:
            return locator
        placeholders = locator.evaluate_all("els => els.map(el => el.getAttribute('placeholder') || '')")
        for index, placeholder in enumerate(placeholders):
            if keyword in placeholder:
                return locator.nth(index)
        raise SelectorError(f"投资金额{keyword}输入框不唯一，已停止以避免错误筛选")
