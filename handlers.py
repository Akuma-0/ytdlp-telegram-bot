"""Telegram message and inline-keyboard callback handlers."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
import uuid
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import (
    BOT_API_MAX_UPLOAD_MB,
    CLEANUP_INTERVAL_SECONDS,
    JOB_TTL_SECONDS,
    MAX_UPLOAD_MB,
    MTPROTO_ENABLED,
)
from downloader import (
    check_disk_space,
    cleanup_job_files,
    download_media,
    inspect_formats,
)
from uploader import upload_large_media

logger = logging.getLogger(__name__)

router = Router()

URL_REGEX = re.compile(r"https?://\S+")

# In-memory job store: job_id -> {url, title, duration, options_by_id, created_at, in_progress}
PENDING_JOBS: dict[str, dict[str, Any]] = {}


def extract_url(text: str | None) -> str | None:
    """Extract the first HTTP(S) URL from message text, trimming trailing punctuation."""
    if not text:
        return None
    match = URL_REGEX.search(text)
    if not match:
        return None
    return match.group(0).rstrip(").,;!?>]\"'")


def purge_expired_jobs(
    now: float | None = None, ttl_seconds: int = JOB_TTL_SECONDS
) -> int:
    """Remove pending jobs older than ttl_seconds (unless actively downloading)."""
    current = time.monotonic() if now is None else now
    expired_ids = [
        job_id
        for job_id, job in PENDING_JOBS.items()
        if not job.get("in_progress") and (current - job["created_at"]) > ttl_seconds
    ]
    for job_id in expired_ids:
        PENDING_JOBS.pop(job_id, None)
    return len(expired_ids)


async def job_cleanup_loop() -> None:
    """Periodically purge stale entries from PENDING_JOBS."""
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        removed = purge_expired_jobs()
        if removed:
            logger.info("Purged %d expired job(s) from PENDING_JOBS", removed)


def format_limit_label(max_upload_mb: float | None = None) -> str:
    """Format the configured max upload threshold cleanly (e.g. '50 MB' or '2 GB')."""
    limit = MAX_UPLOAD_MB if max_upload_mb is None else max_upload_mb
    if limit >= 1900:
        return "2 GB"
    if limit <= 50:
        return "50 MB"
    return f"{limit:g} MB"


def _format_button_text(option: dict[str, Any]) -> str:
    size_mb = option.get("size_mb")
    if size_mb is None:
        return f"{option['label']} • ~? MB"
    if option.get("over_limit"):
        compact_limit = format_limit_label().replace(" ", "")
        return f"{option['label']} • ⚠️ {size_mb} MB (>{compact_limit})"
    return f"{option['label']} • {size_mb} MB"


def build_quality_keyboard(
    job_id: str, options: list[dict[str, Any]]
) -> InlineKeyboardMarkup:
    """Build a 2-column inline keyboard of quality options plus a Cancel button."""
    rows: list[list[InlineKeyboardButton]] = []
    current_row: list[InlineKeyboardButton] = []

    for option in options:
        callback_data = f"dl:{job_id}:{option['id']}"
        if len(callback_data.encode("utf-8")) > 64:
            raise ValueError(f"callback_data exceeds 64 bytes: {callback_data!r}")

        current_row.append(
            InlineKeyboardButton(
                text=_format_button_text(option),
                callback_data=callback_data,
            )
        )
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []

    if current_row:
        rows.append(current_row)

    cancel_data = f"dl:{job_id}:cancel"
    if len(cancel_data.encode("utf-8")) > 64:
        raise ValueError(f"cancel callback_data exceeds 64 bytes: {cancel_data!r}")

    rows.append(
        [InlineKeyboardButton(text="❌ Cancel", callback_data=cancel_data)]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_cancel_keyboard(job_id: str) -> InlineKeyboardMarkup:
    """Build a single-button inline keyboard to cancel an active job."""
    cancel_data = f"dl:{job_id}:cancel"
    if len(cancel_data.encode("utf-8")) > 64:
        raise ValueError(f"cancel callback_data exceeds 64 bytes: {cancel_data!r}")

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Cancel", callback_data=cancel_data)]
        ]
    )


def cancel_job(job_id: str) -> bool:
    """Signal cancellation for an active job and cancel its running asyncio task."""
    job = PENDING_JOBS.get(job_id)
    if job is None or not job.get("in_progress"):
        return False

    job["cancelled"] = True
    task = job.get("task")
    if isinstance(task, asyncio.Task) and not task.done():
        task.cancel()
    return True


async def cancel_all_active_jobs() -> int:
    """Cancel all in-progress jobs and wait for subprocess/file cleanup."""
    active_ids = [
        job_id
        for job_id, job in list(PENDING_JOBS.items())
        if job.get("in_progress")
    ]
    tasks: list[asyncio.Task[Any]] = []
    for job_id in active_ids:
        job = PENDING_JOBS.get(job_id)
        if job is None:
            continue
        task = job.get("task")
        cancel_job(job_id)
        if isinstance(task, asyncio.Task) and not task.done():
            tasks.append(task)

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return len(active_ids)


def _format_duration(duration: float | None) -> str:
    if not duration or duration <= 0:
        return ""
    total_seconds = int(duration)
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


@router.message(Command("start", "help"))
async def handle_start_help(message: Message) -> None:
    """Send basic usage instructions to the authorized user."""
    await message.reply(
        "Send me any video link (YouTube, TikTok, Instagram, X/Twitter, etc.) "
        "and I will calculate file sizes in MB and let you pick the quality to download.\n\n"
        "You can stop an active download or upload anytime using the ❌ Cancel button or /cancel."
    )


@router.message(Command("cancel"))
async def handle_cancel_command(message: Message) -> None:
    """Cancel any active download/upload jobs and trigger file cleanup."""
    active_ids = [
        job_id
        for job_id, job in list(PENDING_JOBS.items())
        if job.get("in_progress")
    ]
    if not active_ids:
        await message.reply("ℹ️ No active download to cancel.")
        return

    for job_id in active_ids:
        cancel_job(job_id)

    if len(active_ids) == 1:
        await message.reply("🛑 Cancelling current download...")
    else:
        await message.reply(f"🛑 Cancelling {len(active_ids)} active downloads...")


@router.message(F.text.regexp(URL_REGEX))
async def handle_url(message: Message) -> None:
    """Inspect a submitted media URL and present quality selection buttons."""
    url = extract_url(message.text)
    if not url:
        return

    status_msg = await message.reply("🔍 Inspecting video & calculating sizes...")

    try:
        info = await inspect_formats(url)
    except Exception as exc:
        logger.exception("Failed to inspect URL %s", url)
        await status_msg.edit_text(f"❌ Failed to inspect link:\n{exc}")
        return

    job_id = uuid.uuid4().hex[:8]
    options: list[dict[str, Any]] = info["options"]
    PENDING_JOBS[job_id] = {
        "url": url,
        "title": info["title"],
        "duration": info.get("duration"),
        "options_by_id": {opt["id"]: opt for opt in options},
        "created_at": time.monotonic(),
        "in_progress": False,
    }

    keyboard = build_quality_keyboard(job_id, options)
    duration_text = _format_duration(info.get("duration"))
    header = f"🎬 {info['title']}"
    if duration_text:
        header = f"{header} ({duration_text})"

    await status_msg.edit_text(
        f"{header}\n\nSelect a quality to download:",
        reply_markup=keyboard,
    )


async def _execute_download_job(
    callback: CallbackQuery,
    job: dict[str, Any],
    job_id: str,
    option: dict[str, Any],
) -> None:
    """Download, upload, and clean up a selected media job with cancellation support."""
    size_label = (
        f"{option['size_mb']} MB" if option.get("size_mb") is not None else "~? MB"
    )
    cancel_markup = build_cancel_keyboard(job_id)
    if callback.message:
        await callback.message.edit_text(
            f"⬇️ Downloading {option['label']} ({size_label})...",
            reply_markup=cancel_markup,
        )

    cancelled = False
    try:
        if job.get("cancelled"):
            raise asyncio.CancelledError

        check_disk_space(option.get("size_mb"))
        file_path = await download_media(job["url"], option, job_id)

        if job.get("cancelled"):
            raise asyncio.CancelledError

        actual_mb = os.path.getsize(file_path) / (1024 * 1024)
        if actual_mb > MAX_UPLOAD_MB:
            if callback.message:
                await callback.message.edit_text(
                    f"⚠️ Downloaded file is {actual_mb:.1f} MB, which exceeds "
                    f"the configured {format_limit_label()} limit. Please try a lower quality."
                )
            return

        if callback.message:
            duration = int(job["duration"]) if job.get("duration") else None
            if actual_mb > BOT_API_MAX_UPLOAD_MB:
                if not MTPROTO_ENABLED:
                    await callback.message.edit_text(
                        f"⚠️ Downloaded file is {actual_mb:.1f} MB, which exceeds "
                        "Telegram's standard 50 MB Bot API limit. Choose a lower quality "
                        "or set TG_API_ID and TG_API_HASH in .env for up to 2 GB uploads."
                    )
                    return

                await callback.message.edit_text(
                    f"📤 Uploading large file ({actual_mb:.1f} MB) via MTProto...",
                    reply_markup=cancel_markup,
                )

                async def _on_progress(text: str) -> None:
                    with contextlib.suppress(TelegramBadRequest):
                        await callback.message.edit_text(
                            text, reply_markup=cancel_markup
                        )

                username = (
                    callback.from_user.username if callback.from_user else None
                )
                await upload_large_media(
                    chat_id=callback.message.chat.id,
                    file_path=file_path,
                    job_id=job_id,
                    is_audio=bool(option.get("is_audio")),
                    title=job["title"],
                    duration=duration,
                    message_id=callback.message.message_id,
                    username=username,
                    on_progress=_on_progress,
                )
            else:
                await callback.message.edit_text(
                    "📤 Uploading to Telegram...",
                    reply_markup=cancel_markup,
                )

                media_file = FSInputFile(file_path)
                if option.get("is_audio"):
                    await callback.message.reply_audio(
                        audio=media_file,
                        title=job["title"][:64],
                        duration=duration,
                    )
                else:
                    await callback.message.reply_video(
                        video=media_file,
                        caption=job["title"][:1024],
                        supports_streaming=True,
                        duration=duration,
                    )

            with contextlib.suppress(TelegramBadRequest):
                await callback.message.delete()
    except asyncio.CancelledError:
        cancelled = True
        logger.info("Cancelled download/upload job %s", job_id)
    except Exception as exc:
        logger.exception("Download/upload failed for job %s", job_id)
        if callback.message:
            with contextlib.suppress(TelegramBadRequest):
                await callback.message.edit_text(
                    f"❌ Download/upload failed:\n{exc}"
                )
    finally:
        cleanup_job_files(job_id)
        PENDING_JOBS.pop(job_id, None)

    if cancelled and callback.message:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(
                "❌ Download cancelled and temporary files deleted.",
                reply_markup=None,
            )


@router.callback_query(F.data.startswith("dl:"))
async def handle_quality_selection(callback: CallbackQuery) -> None:
    """Handle inline keyboard taps for quality selection or cancellation."""
    if not callback.data:
        await callback.answer("Invalid selection.", show_alert=True)
        return

    parts = callback.data.split(":", 2)
    if len(parts) != 3:
        await callback.answer("Invalid selection.", show_alert=True)
        return

    _, job_id, preset_id = parts
    job = PENDING_JOBS.get(job_id)

    if preset_id == "cancel":
        if job is not None and job.get("in_progress"):
            if job.get("cancelled"):
                await callback.answer("🛑 Already cancelling...", show_alert=False)
                return
            cancel_job(job_id)
            await callback.answer("🛑 Cancelling...", show_alert=False)
            return

        PENDING_JOBS.pop(job_id, None)
        if callback.message:
            with contextlib.suppress(TelegramBadRequest):
                await callback.message.edit_text("❌ Cancelled.", reply_markup=None)
        await callback.answer()
        return

    if job is None:
        await callback.answer(
            "Session expired. Send the link again.", show_alert=True
        )
        return

    if job.get("in_progress"):
        await callback.answer("⏳ Already downloading this video...", show_alert=False)
        return

    option = job["options_by_id"].get(preset_id)
    if option is None:
        await callback.answer("Invalid quality option.", show_alert=True)
        return

    if option.get("over_limit"):
        await callback.answer(
            f"⚠️ File exceeds Telegram's {format_limit_label()} limit. Choose a lower quality.",
            show_alert=True,
        )
        return

    job["in_progress"] = True
    job["cancelled"] = False
    await callback.answer()

    download_task = asyncio.create_task(
        _execute_download_job(callback, job, job_id, option)
    )
    job["task"] = download_task
    try:
        await download_task
    except asyncio.CancelledError:
        if not job.get("cancelled"):
            cancel_job(job_id)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await download_task
        raise
