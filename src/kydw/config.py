from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[2]


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class Settings:
    root_dir: Path
    data_dir: Path
    log_dir: Path
    database_url: str
    web_host: str
    web_port: int
    secret_key: str
    admin_username: str
    admin_password: str
    operator_username: str
    operator_password: str
    keyscoops_username: str
    keyscoops_password: str
    edge_path: Path
    edge_cdp_port: int
    headless: bool
    allow_reveal: bool
    reveal_limit_per_run: int
    legacy_xlsx: Path | None
    action_delay_min_ms: int = 400
    action_delay_max_ms: int = 900
    reveal_delay_min_ms: int = 800
    reveal_delay_max_ms: int = 1500
    project_delay_min_ms: int = 800
    project_delay_max_ms: int = 1500

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "browser_profiles" / "default"

    @property
    def screenshot_dir(self) -> Path:
        return self.data_dir / "screenshots"

    @property
    def snapshot_dir(self) -> Path:
        return self.data_dir / "snapshots"

    def ensure_directories(self) -> None:
        for path in (
            self.data_dir,
            self.log_dir,
            self.browser_profile_dir,
            self.screenshot_dir,
            self.snapshot_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    _load_env_file(ROOT_DIR / ".env")
    data_dir = ROOT_DIR / "data"
    raw_db_url = os.getenv("KYDW_DATABASE_URL", "sqlite:///data/kydw.db")
    if raw_db_url.startswith("sqlite:///data/"):
        raw_db_url = f"sqlite:///{(ROOT_DIR / raw_db_url.removeprefix('sqlite:///')).as_posix()}"
    legacy = os.getenv("KYDW_LEGACY_XLSX", "").strip()
    settings = Settings(
        root_dir=ROOT_DIR,
        data_dir=data_dir,
        log_dir=ROOT_DIR / "logs",
        database_url=raw_db_url,
        web_host=os.getenv("KYDW_WEB_HOST", "0.0.0.0"),
        web_port=int(os.getenv("KYDW_WEB_PORT", "8787")),
        secret_key=os.getenv("KYDW_SECRET_KEY", "change-this-before-lan-use"),
        admin_username=os.getenv("KYDW_ADMIN_USERNAME", "admin"),
        admin_password=os.getenv("KYDW_ADMIN_PASSWORD", "admin"),
        operator_username=os.getenv("KYDW_OPERATOR_USERNAME", "dzh"),
        operator_password=os.getenv("KYDW_OPERATOR_PASSWORD", "000000"),
        keyscoops_username=os.getenv("KEYSCOOPS_USERNAME", ""),
        keyscoops_password=os.getenv("KEYSCOOPS_PASSWORD", ""),
        edge_path=Path(os.getenv("KYDW_EDGE_PATH", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")),
        edge_cdp_port=int(os.getenv("KYDW_EDGE_CDP_PORT", "9222")),
        headless=_as_bool(os.getenv("KYDW_HEADLESS")),
        allow_reveal=_as_bool(os.getenv("KYDW_ALLOW_REVEAL")),
        # 兼容旧字段名；该值现在表示“单个项目”的本地解锁保护线，不再限制整次任务。
        reveal_limit_per_run=int(os.getenv("KYDW_REVEAL_LIMIT_PER_PROJECT", os.getenv("KYDW_REVEAL_LIMIT_PER_RUN", "20"))),
        action_delay_min_ms=int(os.getenv("KYDW_ACTION_DELAY_MIN_MS", "400")),
        action_delay_max_ms=int(os.getenv("KYDW_ACTION_DELAY_MAX_MS", "900")),
        reveal_delay_min_ms=int(os.getenv("KYDW_REVEAL_DELAY_MIN_MS", "800")),
        reveal_delay_max_ms=int(os.getenv("KYDW_REVEAL_DELAY_MAX_MS", "1500")),
        project_delay_min_ms=int(os.getenv("KYDW_PROJECT_DELAY_MIN_MS", "800")),
        project_delay_max_ms=int(os.getenv("KYDW_PROJECT_DELAY_MAX_MS", "1500")),
        legacy_xlsx=Path(legacy) if legacy else None,
    )
    settings.ensure_directories()
    return settings
