"""Telethon MTProto uploader for large media files (>50 MB, up to ~2 GB)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo

from config import (
    DOWNLOAD_DIR,
    TELETHON_SESSION_PATH,
    TG_API_HASH,
    TG_API_ID,
    load_bot_credentials,
)
from downloader import _terminate_process_tree

logger = logging.getLogger(__name__)

_client: TelegramClient | None = None
_client_lock = asyncio.Lock()

PROGRESS_INTERVAL_SECONDS = 4.0
PROBE_TIMEOUT_SECONDS = 15


async def _get_client() -> TelegramClient:
    """Lazily initialize and start the singleton MTProto bot client."""
    global _client
    async with _client_lock:
        if _client is not None:
            if not _client.is_connected():
                await _client.connect()
            return _client

        if not TG_API_ID or not TG_API_HASH:
            raise RuntimeError(
                "TG_API_ID and TG_API_HASH must be configured for large-file uploads."
            )

        bot_token, _ = load_bot_credentials()
        client = TelegramClient(
            str(TELETHON_SESSION_PATH),
            TG_API_ID,
            TG_API_HASH,
            receive_updates=False,
        )
        await client.start(bot_token=bot_token)
        _client = client
        return _client


async def close_uploader() -> None:
    """Disconnect the singleton Telethon client cleanly on shutdown."""
    global _client
    async with _client_lock:
        if _client is not None:
            await _client.disconnect()
            _client = None


async def resolve_target_entity(
    client: Any,
    chat_id: int,
    *,
    message_id: int | None = None,
    username: str | None = None,
) -> Any:
    """Resolve Telegram input entity even when Telethon's cache starts empty."""
    try:
        return await client.get_input_entity(chat_id)
    except ValueError:
        pass

    if message_id is not None:
        try:
            await client.get_messages(None, ids=message_id)
            return await client.get_input_entity(chat_id)
        except ValueError:
            pass
        except Exception as exc:  # pragma: no cover - network/API defensive path
            logger.debug("get_messages entity warmup failed: %s", exc)

    if username:
        try:
            return await client.get_input_entity(username)
        except ValueError:
            pass

    raise RuntimeError(
        "Could not resolve Telegram chat entity. Please try again or set a "
        "Telegram @username in your profile."
    )


async def _run_simple_subprocess(cmd: list[str], timeout: int) -> tuple[int, bytes, bytes]:
    popen_kwargs: dict[str, Any] = {}
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **popen_kwargs,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        await _terminate_process_tree(proc)
        return -1, b"", b"timed out"
    except asyncio.CancelledError:
        await _terminate_process_tree(proc)
        raise
    return proc.returncode or 0, stdout, stderr


async def probe_video_metadata(file_path: str) -> tuple[int, int, int]:
    """Probe (width, height, duration_seconds) via ffprobe; return (0, 0, 0) on failure."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,duration",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        file_path,
    ]
    try:
        code, stdout, _ = await _run_simple_subprocess(cmd, timeout=PROBE_TIMEOUT_SECONDS)
    except FileNotFoundError:
        return 0, 0, 0

    if code != 0 or not stdout:
        return 0, 0, 0

    try:
        payload = json.loads(stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return 0, 0, 0

    streams = payload.get("streams") or []
    stream = streams[0] if streams and isinstance(streams[0], dict) else {}
    fmt = payload.get("format") or {}

    def _to_int(val: Any) -> int:
        try:
            return max(0, int(float(val)))
        except (TypeError, ValueError):
            return 0

    width = _to_int(stream.get("width"))
    height = _to_int(stream.get("height"))
    duration = _to_int(stream.get("duration") or fmt.get("duration"))
    return width, height, duration


async def extract_thumbnail(file_path: str, thumb_path: Path) -> str | None:
    """Extract a 320px-wide JPEG thumbnail for video streaming previews."""
    for seek_time in ("00:00:01", "00:00:00"):
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            seek_time,
            "-i",
            file_path,
            "-vframes",
            "1",
            "-vf",
            "scale=320:-1",
            "-q:v",
            "5",
            str(thumb_path),
        ]
        try:
            code, _, _ = await _run_simple_subprocess(cmd, timeout=PROBE_TIMEOUT_SECONDS)
        except FileNotFoundError:
            return None

        if code == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0:
            return str(thumb_path)

    return None


def format_upload_progress(sent_bytes: int, total_bytes: int) -> str:
    """Format a human-readable Telegram MTProto upload progress message."""
    sent_mb = max(0, sent_bytes) / (1024 * 1024)
    if total_bytes <= 0:
        return f"📤 Uploading large file to Telegram... ({sent_mb:.1f} MB)"

    pct = min(100, max(0, int(sent_bytes * 100 / total_bytes)))
    total_mb = total_bytes / (1024 * 1024)
    return f"📤 Uploading large file to Telegram... {pct}% ({sent_mb:.1f} / {total_mb:.1f} MB)"


async def upload_large_media(
    chat_id: int,
    file_path: str,
    *,
    job_id: str,
    is_audio: bool,
    title: str,
    duration: int | None = None,
    message_id: int | None = None,
    username: str | None = None,
    on_progress: Callable[[str], Awaitable[None]] | None = None,
) -> None:
    """Upload a video or audio file (>50 MB, up to ~2 GB) via Telethon MTProto."""
    client = await _get_client()
    entity = await resolve_target_entity(
        client,
        chat_id,
        message_id=message_id,
        username=username,
    )

    last_update = 0.0

    async def _progress_cb(sent: int, total: int) -> None:
        nonlocal last_update
        if on_progress is None:
            return
        now = time.monotonic()
        if sent < total and (now - last_update) < PROGRESS_INTERVAL_SECONDS:
            return
        last_update = now
        try:
            await on_progress(format_upload_progress(sent, total))
        except Exception:
            pass

    if is_audio:
        attrs = [DocumentAttributeAudio(duration=duration or 0, title=title[:64])]
        await client.send_file(
            entity,
            file_path,
            caption=title[:1024],
            attributes=attrs,
            part_size_kb=512,
            progress_callback=_progress_cb,
        )
        return

    width, height, probed_duration = await probe_video_metadata(file_path)
    final_duration = duration or probed_duration
    thumb_path = await extract_thumbnail(
        file_path, DOWNLOAD_DIR / f"{job_id}_thumb.jpg"
    )
    attrs = (
        [
            DocumentAttributeVideo(
                duration=final_duration,
                w=width,
                h=height,
                supports_streaming=True,
            )
        ]
        if width > 0 and height > 0
        else []
    )

    await client.send_file(
        entity,
        file_path,
        caption=title[:1024],
        supports_streaming=True,
        thumb=thumb_path,
        attributes=attrs,
        part_size_kb=512,
        progress_callback=_progress_cb,
    )
