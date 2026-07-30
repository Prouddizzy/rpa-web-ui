from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page

from ..config import Settings


def save_evidence(page: Page, settings: Settings, prefix: str) -> tuple[str, str]:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    safe_prefix = re.sub(r"[^a-zA-Z0-9_-]+", "-", prefix)[:80]
    screenshot = settings.screenshot_dir / f"{timestamp}-{safe_prefix}.png"
    snapshot = settings.snapshot_dir / f"{timestamp}-{safe_prefix}.html"
    page.screenshot(path=str(screenshot), full_page=True)
    html = _sanitize_html(page.content())
    snapshot.write_text(html, encoding="utf-8")
    return str(screenshot), str(snapshot)


def _sanitize_html(html: str) -> str:
    html = re.sub(r"(1\d{2})\d{4}(\d{4})", r"\1****\2", html)
    html = re.sub(r"(value=[\"'])[^\"']+([\"'])", r"\1***\2", html, flags=re.IGNORECASE)
    return html

