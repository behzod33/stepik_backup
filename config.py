"""Application configuration loaded from environment / .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"Переменная {name} должна быть целым числом, получено: {raw!r}") from exc


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"Переменная {name} должна быть числом, получено: {raw!r}") from exc


def _path_env(name: str, default: Path, *aliases: str) -> Path:
    raw = os.getenv(name) or next((os.getenv(a) for a in aliases if os.getenv(a)), None)
    if not raw:
        return default
    path = Path(raw).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def parse_video_quality(value: str) -> int | str:
    """Parse ``720``, ``720p``, ``best`` or ``worst``."""
    raw = str(value).strip().lower().removesuffix("p")
    if raw in ("best", "worst"):
        return raw
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    raise ConfigError(f"Качество видео должно быть числом (например 720), 'best' или 'worst', получено: {value!r}")


def _redirect_uri() -> str:
    """STEPIK_REDIRECT_URI, or the first of space-separated STEPIK_REDIRECT_URIS."""
    single = (os.getenv("STEPIK_REDIRECT_URI") or "").strip()
    if single:
        return single
    many = (os.getenv("STEPIK_REDIRECT_URIS") or "").split()
    return many[0] if many else "http://127.0.0.1:8765/callback"


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the backup manager and the local site."""

    client_id: str = ""
    client_secret: str = field(default="", repr=False)
    redirect_uri: str = "http://127.0.0.1:8765/callback"
    base_url: str = "https://stepik.org"
    backup_dir: Path = PROJECT_ROOT / "courses"
    token_file: Path = PROJECT_ROOT / ".secrets" / "token.json"
    log_dir: Path = PROJECT_ROOT / "logs"
    data_dir: Path = PROJECT_ROOT / "data"
    backups_dir: Path = PROJECT_ROOT / "backups"
    catalog_dir: Path = PROJECT_ROOT
    log_level: str = "INFO"
    request_timeout: int = 30
    max_retries: int = 5
    requests_per_second: float = 5.0  # 0 = no limit (API requests only)
    download_workers: int = 3
    max_media_mb: int = 50
    max_video_mb: int = 0  # 0 = no limit
    min_free_space_mb: int = 1024  # reserve kept free on disk when downloading video
    video_quality: int | str = 720  # number, "best" or "worst"
    auth_timeout: int = 300

    @property
    def api_url(self) -> str:
        """Base URL of the REST API."""
        return f"{self.base_url.rstrip('/')}/api"

    @property
    def authorize_url(self) -> str:
        """OAuth2 authorization endpoint."""
        return f"{self.base_url.rstrip('/')}/oauth2/authorize/"

    @property
    def token_url(self) -> str:
        """OAuth2 token endpoint."""
        return f"{self.base_url.rstrip('/')}/oauth2/token/"

    def require_oauth(self) -> None:
        """Ensure OAuth client credentials are configured."""
        missing = [
            name
            for name, value in (
                ("STEPIK_CLIENT_ID", self.client_id),
                ("STEPIK_CLIENT_SECRET", self.client_secret),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                "Не заданы переменные: " + ", ".join(missing) + ". Заполните файл .env (см. .env.example)."
            )


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from ``.env`` (if present) and the process environment."""
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)
    return Settings(
        client_id=os.getenv("STEPIK_CLIENT_ID", "").strip(),
        client_secret=os.getenv("STEPIK_CLIENT_SECRET", "").strip(),
        redirect_uri=_redirect_uri(),
        base_url=os.getenv("STEPIK_BASE_URL", "https://stepik.org").strip(),
        backup_dir=_path_env("COURSES_DIR", PROJECT_ROOT / "courses", "BACKUP_DIR"),
        token_file=_path_env("TOKEN_FILE", PROJECT_ROOT / ".secrets" / "token.json"),
        log_dir=_path_env("LOGS_DIR", PROJECT_ROOT / "logs", "LOG_DIR"),
        data_dir=_path_env("DATA_DIR", PROJECT_ROOT / "data"),
        backups_dir=_path_env("BACKUPS_DIR", PROJECT_ROOT / "backups"),
        catalog_dir=_path_env("CATALOG_DIR", PROJECT_ROOT),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        request_timeout=_int_env("REQUEST_TIMEOUT", 30),
        max_retries=_int_env("MAX_RETRIES", 5),
        requests_per_second=_float_env("REQUESTS_PER_SECOND", 5.0),
        download_workers=max(1, _int_env("DOWNLOAD_WORKERS", 3)),
        max_media_mb=_int_env("MAX_MEDIA_MB", 50),
        max_video_mb=_int_env("MAX_VIDEO_MB", 0),
        min_free_space_mb=_int_env("MIN_FREE_SPACE_MB", 1024),
        video_quality=parse_video_quality(os.getenv("VIDEO_QUALITY") or "720"),
        auth_timeout=_int_env("AUTH_TIMEOUT", 300),
    )
