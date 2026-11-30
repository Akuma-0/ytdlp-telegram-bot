"""Configuration loading and validation for the Telegram media downloader bot."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent


def _resolve_path(env_key: str, default: str) -> Path:
    raw = os.getenv(env_key, default).strip() or default
    path = Path(raw)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def _parse_optional_int(env_key: str) -> int | None:
    raw = os.getenv(env_key, "").strip()
    if not raw or raw.startswith("your-"):
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{env_key} must be an integer, got {raw!r}.") from exc
    return value if value > 0 else None


BOT_API_MAX_UPLOAD_MB: float = 49.5

TG_API_ID: int | None = _parse_optional_int("TG_API_ID")
TG_API_HASH: str | None = os.getenv("TG_API_HASH", "").strip() or None
MTPROTO_ENABLED: bool = bool(TG_API_ID and TG_API_HASH)

DOWNLOAD_DIR: Path = _resolve_path("DOWNLOAD_DIR", "downloads")
COOKIES_FILE: Path = _resolve_path("COOKIES_FILE", "cookies.txt")
YTDLP_PROXY: str | None = os.getenv("YTDLP_PROXY", "").strip() or None
TELETHON_SESSION_PATH: Path = BASE_DIR / "telethon_bot"

_raw_max_upload = os.getenv("MAX_UPLOAD_MB", "").strip()
MAX_UPLOAD_MB: float = (
    float(_raw_max_upload)
    if _raw_max_upload
    else (1950.0 if MTPROTO_ENABLED else BOT_API_MAX_UPLOAD_MB)
)

JOB_TTL_SECONDS: int = 30 * 60
CLEANUP_INTERVAL_SECONDS: int = 10 * 60
INSPECT_TIMEOUT_SECONDS: int = 60
DOWNLOAD_TIMEOUT_SECONDS: int = 1200
MIN_FREE_DISK_MB: float = 500.0


def load_bot_credentials() -> tuple[str, int]:
    """Load and validate Telegram bot token and authorized user ID from environment."""
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token or bot_token == "123456789:your-telegram-bot-token-here":
        raise RuntimeError(
            "BOT_TOKEN is missing or still set to the example placeholder. "
            "Configure BOT_TOKEN in your .env file."
        )

    raw_user_id = os.getenv("ALLOWED_USER_ID", "").strip()
    if not raw_user_id:
        raise RuntimeError(
            "ALLOWED_USER_ID is missing. Configure your numeric Telegram user ID in .env."
        )

    try:
        allowed_user_id = int(raw_user_id)
    except ValueError as exc:
        raise RuntimeError(
            f"ALLOWED_USER_ID must be a positive integer, got {raw_user_id!r}."
        ) from exc

    if allowed_user_id <= 0:
        raise RuntimeError(
            f"ALLOWED_USER_ID must be a positive integer, got {allowed_user_id}."
        )

    return bot_token, allowed_user_id
