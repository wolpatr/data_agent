"""Dashboard settings, private-config loading and loopback bind guard."""
from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    """Raised when dashboard configuration is missing or unsafe."""


def _resolve(repo_root: Path, value: str | Path | None, default: str) -> Path:
    raw = Path(value if value is not None else default)
    return raw if raw.is_absolute() else (repo_root / raw)


def is_loopback_host(host: str) -> bool:
    text = (host or "").strip().lower()
    if text == "localhost":
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def validate_bind_host(host: str, *, allow_non_loopback: bool = False) -> None:
    if not host or not host.strip():
        raise ConfigError("bind host must not be empty")
    if not is_loopback_host(host) and not allow_non_loopback:
        raise ConfigError(
            f"refusing to bind dashboard to non-loopback host {host!r}; "
            "use 127.0.0.1 and expose it only through Tailscale Serve "
            "(or pass --allow-non-loopback deliberately)"
        )


@dataclass
class Settings:
    repo_root: Path
    host: str = "127.0.0.1"
    port: int = 8081
    bot_api_url: str = "http://127.0.0.1:8080"
    private_config: Path | None = None
    bot_log: Path | None = None
    interventions: Path | None = None
    decisions_dir: Path | None = None
    experiments_dir: Path | None = None
    experiments_db: Path | None = None
    stale_after_seconds: int = 300
    cookie_secure: bool | None = None
    allow_non_loopback: bool = False
    username: str = ""
    password: str = ""
    session_secret: str = ""

    def __post_init__(self) -> None:
        self.repo_root = Path(self.repo_root)
        self.private_config = _resolve(self.repo_root, self.private_config, "bot/config-private.json")
        self.bot_log = _resolve(self.repo_root, self.bot_log, "bot/bot.log")
        self.interventions = _resolve(self.repo_root, self.interventions, "docs/interventions.md")
        self.decisions_dir = _resolve(
            self.repo_root, self.decisions_dir, "bot/user_data/audit"
        )
        self.experiments_dir = _resolve(self.repo_root, self.experiments_dir, "docs/experiments")
        if self.experiments_db is not None:
            self.experiments_db = _resolve(self.repo_root, self.experiments_db, "")

    @property
    def bot_api_timeout(self) -> float:
        return 3.0

    @property
    def safe_repr(self) -> str:
        """Non-secret summary safe for logs."""
        return (
            f"Settings(host={self.host!r}, port={self.port!r}, "
            f"bot_api_url={self.bot_api_url!r}, repo_root={str(self.repo_root)!r})"
        )


def _is_placeholder(value: str) -> bool:
    return not value or value.startswith("CHANGE_ME")


def load_settings(
    *,
    repo_root: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8081,
    bot_api_url: str = "http://127.0.0.1:8080",
    private_config: str | Path | None = None,
    bot_log: str | Path | None = None,
    interventions: str | Path | None = None,
    decisions_dir: str | Path | None = None,
    experiments_dir: str | Path | None = None,
    experiments_db: str | Path | None = None,
    stale_after_seconds: int = 300,
    cookie_secure: bool | None = None,
    allow_non_loopback: bool = False,
) -> Settings:
    root = Path(repo_root or Path.cwd()).resolve()
    validate_bind_host(host, allow_non_loopback=allow_non_loopback)
    settings = Settings(
        repo_root=root,
        host=host,
        port=port,
        bot_api_url=bot_api_url.rstrip("/"),
        private_config=private_config,
        bot_log=bot_log,
        interventions=interventions,
        decisions_dir=decisions_dir,
        experiments_dir=experiments_dir,
        experiments_db=experiments_db,
        stale_after_seconds=stale_after_seconds,
        cookie_secure=cookie_secure,
        allow_non_loopback=allow_non_loopback,
    )
    _load_credentials(settings)
    return settings


def _read_private_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"could not read private config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"private config {path} must contain a JSON object")
    return data


def _load_credentials(settings: Settings) -> None:
    data = _read_private_config(settings.private_config) if settings.private_config else {}
    api = data.get("api_server") if isinstance(data.get("api_server"), dict) else {}
    dashboard = data.get("dashboard") if isinstance(data.get("dashboard"), dict) else {}

    username = os.environ.get("DASHBOARD_USERNAME") or api.get("username") or ""
    password = os.environ.get("DASHBOARD_PASSWORD") or api.get("password") or ""
    secret = (
        os.environ.get("DASHBOARD_SESSION_SECRET")
        or dashboard.get("session_secret")
        or api.get("jwt_secret_key")
        or ""
    )
    username = str(username).strip()
    password = str(password)
    secret = str(secret)
    if _is_placeholder(username) or _is_placeholder(password):
        raise ConfigError(
            "dashboard credentials are missing or still placeholders; "
            f"set api_server.username/password in {settings.private_config} "
            "or DASHBOARD_USERNAME/DASHBOARD_PASSWORD"
        )
    if len(secret) < 16 or _is_placeholder(secret):
        raise ConfigError(
            "dashboard session secret is missing or too short; "
            "set api_server.jwt_secret_key in the private config or DASHBOARD_SESSION_SECRET"
        )
    settings.username = username
    settings.password = password
    settings.session_secret = secret
