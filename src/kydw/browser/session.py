from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import urlopen

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from ..config import Settings
from ..runtime import event_log, set_runtime
from .selectors import SelectorRegistry


class HumanActionRequired(RuntimeError):
    pass


_CDP_CONTROL_LOCK = threading.Lock()


def _is_keyscoops_page(url: str) -> bool:
    try:
        return urlparse(url).hostname in {"keyscoops.com", "www.keyscoops.com"}
    except ValueError:
        return False


def _is_public_home(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return parsed.hostname in {"keyscoops.com", "www.keyscoops.com"} and parsed.path in {"", "/", "/index"}
    except ValueError:
        return False


@dataclass(slots=True)
class EdgeSession:
    settings: Settings
    registry: SelectorRegistry
    playwright: Playwright | None = None
    browser: Browser | None = None
    context: BrowserContext | None = None
    page: Page | None = None
    edge_process: subprocess.Popen | None = None
    owns_control: bool = False

    def __enter__(self) -> EdgeSession:
        if not _CDP_CONTROL_LOCK.acquire(blocking=False):
            raise RuntimeError("已有自动化步骤正在控制专用 Edge；请等待当前步骤完成或先停止任务")
        self.owns_control = True
        try:
            self.playwright = sync_playwright().start()
            if not self.settings.edge_path.exists():
                raise FileNotFoundError(f"未找到 Microsoft Edge: {self.settings.edge_path}")
            if self.settings.headless:
                raise RuntimeError("CDP 人工接管模式需要 KYDW_HEADLESS=false")

            set_runtime(current_stage="browser.connect", current_step="连接真实 Edge", control_released=False)
            self._ensure_edge_cdp()
            event_log("信息", "浏览器", "browser.connect", "正在连接浏览器调试端口", CDP=self.cdp_url)
            self.browser = self.playwright.chromium.connect_over_cdp(self.cdp_url)
            self.context = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            self.page.set_viewport_size({"width": 1440, "height": 960})
            set_runtime(current_url=self.page.url, control_released=False)
            event_log("信息", "浏览器", "browser.connect", "已连接真实 Edge", URL=self.page.url)
            return self
        except Exception:
            self.release_control()
            raise

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release_control()

    @property
    def cdp_url(self) -> str:
        return f"http://127.0.0.1:{self.settings.edge_cdp_port}"

    def release_control(self) -> None:
        """Disconnect CDP control while leaving the real Edge window open for manual handling."""
        self.page = None
        self.context = None
        self.browser = None
        if self.playwright:
            self.playwright.stop()
            self.playwright = None
        if self.owns_control:
            self.owns_control = False
            _CDP_CONTROL_LOCK.release()
        set_runtime(current_stage="control.release", current_step="释放自动化控制", control_released=True)
        event_log("信息", "浏览器", "control.release", "自动化控制已释放")

    def _ensure_edge_cdp(self) -> None:
        if self._cdp_ready():
            event_log("信息", "浏览器", "browser.connect", "检测到已有项目 Edge CDP", CDP=self.cdp_url)
            return
        args = [
            str(self.settings.edge_path),
            f"--remote-debugging-port={self.settings.edge_cdp_port}",
            f"--user-data-dir={self.settings.browser_profile_dir}",
            "--no-first-run",
            self.registry.site["home_url"],
        ]
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP") else 0
        self.edge_process = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        event_log(
            "信息",
            "浏览器",
            "browser.start",
            "未检测到项目 Edge，正在自动启动",
            浏览器=self.settings.edge_path,
            用户目录=self.settings.browser_profile_dir,
            打开页面=self.registry.site["home_url"],
            CDP=self.cdp_url,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            if self._cdp_ready():
                return
            time.sleep(0.25)
        raise RuntimeError(f"Edge CDP 端口未就绪: {self.cdp_url}")

    def _cdp_ready(self) -> bool:
        try:
            with urlopen(f"{self.cdp_url}/json/version", timeout=0.5) as response:
                return response.status == 200
        except (OSError, URLError):
            return False

    def ensure_login(self, interactive: bool = False) -> Page:
        assert self.page is not None
        assert self.context is not None
        pages = [candidate for candidate in self.context.pages if "keyscoops.com" in candidate.url]
        listing = next((candidate for candidate in reversed(pages) if "engineeringInfo" in candidate.url and "projectDetail" not in candidate.url), None)
        detail = next((candidate for candidate in reversed(pages) if "projectDetail" in candidate.url), None)
        home = next((candidate for candidate in reversed(pages) if "centerIndex/homeIndex" in candidate.url), None)
        self.page = listing or detail or home or (pages[-1] if pages else self.page)
        page = self.page
        set_runtime(
            mode="crawl",
            status="running",
            current_stage="state.detect",
            current_step="识别浏览器当前现场",
            current_url=page.url,
        )
        event_log("信息", "状态路由", "state.detect", "正在识别当前浏览器现场并选择续跑节点", URL=page.url, 页面数=len(pages))

        body_text = page.locator("body").inner_text(timeout=10_000)
        blocked = next((text for text in ("登录已过期", "用户未登录", "当前账号已在其他设备登录", "异常登录提示") if text in body_text), "")
        username = page.get_by_placeholder("请输入用户名", exact=True)
        if blocked or username.count() == 1:
            if username.count() == 1 and self.settings.keyscoops_username:
                username.fill(self.settings.keyscoops_username)
            password = page.get_by_placeholder("请输入密码", exact=True)
            if password.count() == 1 and self.settings.keyscoops_password:
                password.fill(self.settings.keyscoops_password)
            event_log("警告", "状态路由", "state.login", "检测到登录流程，已预填并等待人工处理", URL=page.url, 提示=blocked or "登录表单")
            raise HumanActionRequired("检测到登录过期/验证流程，已定位到登录节点并预填账号；请人工完成后再次点击启动任务")

        if listing is not None and listing.locator("text=高级筛选").count() > 0:
            listing.bring_to_front()
            self.page = listing
            event_log("信息", "状态路由", "state.engineering", "检测到工程信息列表页，跳过首页和登录步骤", URL=listing.url)
            return listing

        if detail is not None:
            # 优先使用仍保留的列表标签；若只剩详情标签，按原浏览历史返回列表以保留筛选状态。
            if listing is None:
                detail.go_back(wait_until="domcontentloaded")
                detail.wait_for_timeout(1200)
                if "engineeringInfo" in detail.url and "projectDetail" not in detail.url:
                    listing = detail
            if listing is not None:
                listing.bring_to_front()
                self.page = listing
                event_log("信息", "状态路由", "state.detail_resume", "检测到项目详情现场，已定位原工程列表并从项目盘点继续", URL=listing.url)
                return listing

        if home is not None:
            home.bring_to_front()
            self.page = home
            event_log("信息", "状态路由", "state.home", "检测到会员首页，从点击工程信息节点继续", URL=home.url)
            return self.open_engineering(home, self.registry)

        # 无法识别现有页面时才打开首页，不在每次启动时强制重置现场。
        set_runtime(current_stage="login.open_home", current_step="现场无法识别，打开首页检查登录", current_url=page.url)
        if _is_public_home(page.url):
            event_log("信息", "登录保护", "login.navigation.skip", "当前已在网站首页/登录页，只读取当前页面，不重复导航或刷新", URL=page.url)
        else:
            event_log("信息", "状态路由", "state.fallback_home", "现有页面无法明确识别，仅打开一次首页进行安全检查", URL=page.url)
            page.goto(self.registry.site["home_url"], wait_until="domcontentloaded")
            page.wait_for_timeout(1500)
        if self.verify_login(page, self.registry, navigate_home=False):
            event_log("信息", "登录", "login.verify", "登录状态有效", URL=page.url)
            return self.open_engineering(page, self.registry)
        username = page.get_by_placeholder("请输入用户名", exact=True)
        if username.count() != 1:
            event_log("警告", "登录", "login.verify", "登录状态过期，需要人工处理", URL=page.url)
            raise HumanActionRequired("登录状态已过期，请在 Edge 中人工登录")
        if self.settings.keyscoops_username:
            username.fill(self.settings.keyscoops_username)
        password = page.get_by_placeholder("请输入密码", exact=True)
        if password.count() == 1 and self.settings.keyscoops_password:
            password.fill(self.settings.keyscoops_password)
        if interactive:
            input("请在 Edge 中完成人工验证码和登录，成功进入工程信息页后按 Enter：")
            if self.verify_login(page, self.registry, navigate_home=False):
                return self.open_engineering(page, self.registry)
        event_log("警告", "登录", "login.verify", "需要人工完成图形验证码/手机号验证", URL=self.page.url)
        raise HumanActionRequired("登录状态已过期，请人工完成图形验证码/手机号验证")

    @staticmethod
    def verify_login(page: Page, registry: SelectorRegistry, *, navigate_home: bool = False) -> bool:
        """只读判断登录态；调用方必须显式授权才允许导航首页。"""
        if navigate_home:
            if _is_public_home(page.url):
                event_log("信息", "登录保护", "login.navigation.skip", "登录检查已位于首页/登录页，取消重复导航", URL=page.url)
            else:
                event_log("信息", "登录保护", "login.navigation.once", "登录检查获显式授权，仅导航首页一次", 原URL=page.url)
                page.goto(registry.site["home_url"], wait_until="domcontentloaded")
                page.wait_for_timeout(1500)
        body_text = page.locator("body").inner_text()
        if any(text in body_text for text in ("请输入图形验证码", "请输入密码", "登录已过期", "用户未登录", "当前账号已在其他设备登录", "异常登录提示")):
            return False
        return "/centerIndex/" in page.url or "会员中心" in body_text

    @staticmethod
    def open_engineering(page: Page, registry: SelectorRegistry) -> Page:
        """从同一登录域的顶部 Tab 进入工程信息，避免直接 URL 跳转造成会话异常。"""
        if "engineeringInfo" in page.url and page.locator("text=高级筛选").count() > 0:
            return page
        set_runtime(current_stage="engineering.open", current_step="点击顶部工程信息 Tab", current_url=page.url)
        event_log("信息", "页面", "engineering.open", "准备从会员首页点击工程信息 Tab", URL=page.url)
        tab = registry.resolve(page, "engineering", "top_engineering_tab", require_unique=False).locator
        target = None
        for index in range(tab.count()):
            candidate = tab.nth(index)
            if candidate.is_visible():
                target = candidate
                break
        if target is None:
            raise HumanActionRequired("未找到可见的顶部工程信息 Tab，请人工确认当前登录页面")
        target.click()
        page.wait_for_timeout(1800)
        body_text = page.locator("body").inner_text()
        if any(text in body_text for text in ("登录已过期", "用户未登录", "当前账号已在其他设备登录", "异常登录提示")):
            raise HumanActionRequired("点击工程信息后网站报告登录异常/会话过期，请人工处理")
        if "engineeringInfo" not in page.url and page.locator("text=高级筛选").count() == 0:
            raise HumanActionRequired(f"点击工程信息后未进入工程页，当前 URL={page.url}")
        event_log("信息", "页面", "engineering.open", "已通过顶部 Tab 进入工程信息", URL=page.url)
        return page
