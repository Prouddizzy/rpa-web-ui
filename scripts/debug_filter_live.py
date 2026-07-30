from __future__ import annotations

import json
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

from kydw.config import get_settings


def main() -> None:
    settings = get_settings()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    evidence = settings.data_dir / "debug" / stamp
    evidence.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(settings.browser_profile_dir),
            executable_path=str(settings.edge_path),
            headless=False,
            ignore_default_args=["--no-sandbox"],
            viewport={"width": 1440, "height": 960},
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            print("STEP 1 打开工程信息页", flush=True)
            page.goto("https://keyscoops.com/centerIndex/engineeringInfo", wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            page.screenshot(path=str(evidence / "01-engineering.png"), full_page=True)
            body = page.locator("body").inner_text()
            print(json.dumps({"url": page.url, "login_required": "用户未登录" in body}, ensure_ascii=False), flush=True)

            print("STEP 2 定位高级筛选按钮", flush=True)
            advanced = page.locator("button.custom-btn").filter(has_text="高级筛选")
            print(json.dumps({"advanced_count": advanced.count()}, ensure_ascii=False), flush=True)
            if advanced.count() != 1:
                raise RuntimeError(f"高级筛选按钮数量异常: {advanced.count()}")
            advanced.click()

            print("STEP 3 等待可见高级筛选弹窗", flush=True)
            modal = page.locator(".ivu-modal:visible")
            modal.wait_for(state="visible", timeout=15_000)
            page.wait_for_timeout(2000)
            if modal.count() != 1:
                raise RuntimeError(f"可见筛选弹窗数量异常: {modal.count()}")
            page.screenshot(path=str(evidence / "02-filter-modal.png"), full_page=True)
            (evidence / "02-filter-modal.html").write_text(modal.evaluate("el => el.outerHTML"), encoding="utf-8")

            controls = modal.locator("input[type=checkbox], input[type=radio]").evaluate_all(
                """els => els.map((el, index) => {
                  const label = el.closest('label');
                  const row = el.closest('.ivu-form-item, tr, li, div');
                  return {
                    index,
                    type: el.type,
                    value: el.value,
                    checked: el.checked,
                    disabled: el.disabled,
                    label: label ? label.innerText.trim() : '',
                    rowText: row ? row.innerText.trim().slice(0, 160) : ''
                  };
                })"""
            )
            inputs = modal.locator("input[type=text]").evaluate_all(
                "els => els.map((el, index) => ({index, placeholder: el.placeholder, value: el.value}))"
            )
            buttons = modal.locator("button").evaluate_all(
                "els => els.map((el, index) => ({index, text: el.innerText.trim(), disabled: el.disabled}))"
            )
            report = {
                "url": page.url,
                "modal_count": modal.count(),
                "controls": controls,
                "text_inputs": inputs,
                "buttons": buttons,
                "modal_text": modal.inner_text()[:5000],
            }
            (evidence / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False), flush=True)
            print(f"现场保留 20 秒，证据目录: {evidence}", flush=True)
            time.sleep(20)
        except Exception:
            page.screenshot(path=str(evidence / "error.png"), full_page=True)
            (evidence / "error-page.html").write_text(page.content(), encoding="utf-8")
            print(f"发生错误，现场保留 45 秒，证据目录: {evidence}", flush=True)
            time.sleep(45)
            raise
        finally:
            context.close()


if __name__ == "__main__":
    main()
