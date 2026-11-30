"""Unit tests for handlers.py."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import downloader
import handlers


class UrlAndKeyboardTests(unittest.TestCase):
    def test_extract_url_handles_plain_embedded_and_trailing_punctuation(self) -> None:
        self.assertEqual(
            handlers.extract_url("https://youtu.be/dQw4w9WgXcQ"),
            "https://youtu.be/dQw4w9WgXcQ",
        )
        self.assertEqual(
            handlers.extract_url("Check this (https://example.com/watch?v=1)."),
            "https://example.com/watch?v=1",
        )
        self.assertIsNone(handlers.extract_url("hello world without links"))
        self.assertIsNone(handlers.extract_url(None))

    def test_build_quality_keyboard_layout_labels_and_64_byte_limit(self) -> None:
        options = [
            {"id": "1080p", "label": "🎬 1080p", "size_mb": 82.4, "over_limit": True},
            {"id": "720p", "label": "🎬 720p", "size_mb": 18.5, "over_limit": False},
            {"id": "480p", "label": "🎬 480p", "size_mb": None, "over_limit": False},
            {"id": "mp3", "label": "🎵 Audio MP3", "size_mb": 3.8, "over_limit": False},
        ]

        markup = handlers.build_quality_keyboard("a1b2c3d4", options)
        # 4 options -> 2 rows of 2, plus 1 Cancel row = 3 rows
        self.assertEqual(len(markup.inline_keyboard), 3)
        self.assertEqual(len(markup.inline_keyboard[0]), 2)
        self.assertEqual(len(markup.inline_keyboard[1]), 2)
        self.assertEqual(len(markup.inline_keyboard[2]), 1)

        self.assertEqual(
            markup.inline_keyboard[0][0].text,
            "🎬 1080p • ⚠️ 82.4 MB (>50MB)",
        )
        self.assertEqual(markup.inline_keyboard[0][1].text, "🎬 720p • 18.5 MB")
        self.assertEqual(markup.inline_keyboard[1][0].text, "🎬 480p • ~? MB")
        self.assertEqual(markup.inline_keyboard[1][1].text, "🎵 Audio MP3 • 3.8 MB")
        self.assertEqual(markup.inline_keyboard[2][0].text, "❌ Cancel")

        for row in markup.inline_keyboard:
            for button in row:
                self.assertIsNotNone(button.callback_data)
                self.assertLessEqual(len(button.callback_data.encode("utf-8")), 64)

    def test_purge_expired_jobs(self) -> None:
        handlers.PENDING_JOBS.clear()
        now = time.monotonic()
        handlers.PENDING_JOBS["expired1"] = {
            "created_at": now - 2000,
            "in_progress": False,
        }
        handlers.PENDING_JOBS["active_old"] = {
            "created_at": now - 2000,
            "in_progress": True,
        }
        handlers.PENDING_JOBS["fresh1"] = {
            "created_at": now - 60,
            "in_progress": False,
        }

        removed = handlers.purge_expired_jobs(now=now, ttl_seconds=1800)
        self.assertEqual(removed, 1)
        self.assertNotIn("expired1", handlers.PENDING_JOBS)
        self.assertIn("active_old", handlers.PENDING_JOBS)
        self.assertIn("fresh1", handlers.PENDING_JOBS)
        handlers.PENDING_JOBS.clear()


class CallbackHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        handlers.PENDING_JOBS.clear()

    def tearDown(self) -> None:
        handlers.PENDING_JOBS.clear()

    def _make_callback(self, data: str) -> SimpleNamespace:
        message = SimpleNamespace(
            edit_text=AsyncMock(),
            reply_video=AsyncMock(),
            reply_audio=AsyncMock(),
            delete=AsyncMock(),
        )
        return SimpleNamespace(
            data=data,
            message=message,
            answer=AsyncMock(),
        )

    async def test_cancel_clears_job_and_edits_message(self) -> None:
        handlers.PENDING_JOBS["job12345"] = {
            "url": "https://example.com",
            "title": "Test",
            "options_by_id": {},
            "created_at": time.monotonic(),
            "in_progress": False,
        }
        cb = self._make_callback("dl:job12345:cancel")

        await handlers.handle_quality_selection(cb)

        self.assertNotIn("job12345", handlers.PENDING_JOBS)
        cb.message.edit_text.assert_awaited_once_with("❌ Cancelled.", reply_markup=None)
        cb.answer.assert_awaited_once()

    async def test_expired_job_shows_alert(self) -> None:
        cb = self._make_callback("dl:missing1:720p")

        await handlers.handle_quality_selection(cb)

        cb.answer.assert_awaited_once_with(
            "Session expired. Send the link again.", show_alert=True
        )

    async def test_over_limit_option_shows_alert_and_keeps_job(self) -> None:
        handlers.PENDING_JOBS["job12345"] = {
            "url": "https://example.com",
            "title": "Test",
            "options_by_id": {
                "1080p": {
                    "id": "1080p",
                    "label": "🎬 1080p",
                    "size_mb": 82.4,
                    "over_limit": True,
                    "is_audio": False,
                }
            },
            "created_at": time.monotonic(),
            "in_progress": False,
        }
        cb = self._make_callback("dl:job12345:1080p")

        await handlers.handle_quality_selection(cb)

        cb.answer.assert_awaited_once_with(
            "⚠️ File exceeds Telegram's 50 MB limit. Choose a lower quality.",
            show_alert=True,
        )
        self.assertIn("job12345", handlers.PENDING_JOBS)

    def test_format_limit_label_variants(self) -> None:
        self.assertEqual(handlers.format_limit_label(49.5), "50 MB")
        self.assertEqual(handlers.format_limit_label(1950.0), "2 GB")
        self.assertEqual(handlers.format_limit_label(500.0), "500 MB")

    async def test_in_progress_guard_prevents_duplicate_download(self) -> None:
        handlers.PENDING_JOBS["job12345"] = {
            "url": "https://example.com",
            "title": "Test",
            "options_by_id": {
                "720p": {
                    "id": "720p",
                    "label": "🎬 720p",
                    "size_mb": 12.0,
                    "over_limit": False,
                    "is_audio": False,
                }
            },
            "created_at": time.monotonic(),
            "in_progress": True,
        }
        cb = self._make_callback("dl:job12345:720p")

        await handlers.handle_quality_selection(cb)

        cb.answer.assert_awaited_once_with(
            "⏳ Already downloading this video...", show_alert=False
        )
        cb.message.edit_text.assert_not_awaited()

    async def test_routes_large_file_to_mtproto_and_small_to_bot_api(self) -> None:
        # 1) Large file (> 49.5 MB) with MTPROTO_ENABLED=True -> upload_large_media
        handlers.PENDING_JOBS["large123"] = {
            "url": "https://example.com/big",
            "title": "Big Video",
            "duration": 120,
            "options_by_id": {
                "1080p": {
                    "id": "1080p",
                    "label": "🎬 1080p",
                    "size_mb": 120.0,
                    "over_limit": False,
                    "is_audio": False,
                    "format_selector": "bv*+ba/b",
                }
            },
            "created_at": time.monotonic(),
            "in_progress": False,
        }
        cb_large = self._make_callback("dl:large123:1080p")
        cb_large.message.chat = SimpleNamespace(id=123456789)
        cb_large.message.message_id = 55
        cb_large.from_user = SimpleNamespace(username="testuser")

        with (
            patch.object(handlers, "MAX_UPLOAD_MB", 1950.0),
            patch.object(handlers, "MTPROTO_ENABLED", True),
            patch.object(handlers, "check_disk_space"),
            patch.object(handlers, "download_media", AsyncMock(return_value="/tmp/large123.mp4")),
            patch("handlers.os.path.getsize", return_value=120 * 1024 * 1024),
            patch.object(handlers, "upload_large_media", AsyncMock()) as mock_mtproto,
            patch.object(handlers, "cleanup_job_files") as mock_cleanup,
        ):
            await handlers.handle_quality_selection(cb_large)
            mock_mtproto.assert_awaited_once()
            cb_large.message.reply_video.assert_not_awaited()
            mock_cleanup.assert_called_once_with("large123")

        # 2) Small file (<= 49.5 MB) -> standard aiogram reply_video
        handlers.PENDING_JOBS["small123"] = {
            "url": "https://example.com/small",
            "title": "Small Video",
            "duration": 15,
            "options_by_id": {
                "720p": {
                    "id": "720p",
                    "label": "🎬 720p",
                    "size_mb": 10.0,
                    "over_limit": False,
                    "is_audio": False,
                    "format_selector": "bv*+ba/b",
                }
            },
            "created_at": time.monotonic(),
            "in_progress": False,
        }
        cb_small = self._make_callback("dl:small123:720p")
        cb_small.message.chat = SimpleNamespace(id=123456789)
        cb_small.message.message_id = 56
        cb_small.from_user = SimpleNamespace(username="testuser")

        with (
            patch.object(handlers, "MAX_UPLOAD_MB", 1950.0),
            patch.object(handlers, "MTPROTO_ENABLED", True),
            patch.object(handlers, "check_disk_space"),
            patch.object(handlers, "download_media", AsyncMock(return_value="/tmp/small123.mp4")),
            patch("handlers.os.path.getsize", return_value=10 * 1024 * 1024),
            patch.object(handlers, "upload_large_media", AsyncMock()) as mock_mtproto,
            patch.object(handlers, "cleanup_job_files") as mock_cleanup,
        ):
            await handlers.handle_quality_selection(cb_small)
            mock_mtproto.assert_not_awaited()
            cb_small.message.reply_video.assert_awaited_once()
            mock_cleanup.assert_called_once_with("small123")

    def test_build_cancel_keyboard_layout_and_limit(self) -> None:
        markup = handlers.build_cancel_keyboard("job12345")
        self.assertEqual(len(markup.inline_keyboard), 1)
        self.assertEqual(len(markup.inline_keyboard[0]), 1)
        button = markup.inline_keyboard[0][0]
        self.assertEqual(button.text, "❌ Cancel")
        self.assertEqual(button.callback_data, "dl:job12345:cancel")
        self.assertLessEqual(len(button.callback_data.encode("utf-8")), 64)

    async def test_cancel_button_stops_active_download_and_deletes_partial_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            download_dir = Path(tmpdir)
            handlers.PENDING_JOBS["dljob123"] = {
                "url": "https://example.com/video",
                "title": "Sample Video",
                "duration": 60,
                "options_by_id": {
                    "720p": {
                        "id": "720p",
                        "label": "🎬 720p",
                        "size_mb": 20.0,
                        "over_limit": False,
                        "is_audio": False,
                        "format_selector": "bv*+ba/b",
                    }
                },
                "created_at": time.monotonic(),
                "in_progress": False,
            }

            cb_select = self._make_callback("dl:dljob123:720p")
            cb_select.message.chat = SimpleNamespace(id=123456789)
            cb_select.message.message_id = 77
            cb_select.from_user = SimpleNamespace(username="testuser")

            started = asyncio.Event()
            part_file = download_dir / "dljob123.mp4.part"

            async def _fake_download(url: str, option: dict, job_id: str) -> str:
                part_file.write_bytes(b"partial-bytes")
                started.set()
                await asyncio.sleep(30)
                return str(download_dir / f"{job_id}.mp4")

            with (
                patch.object(downloader, "DOWNLOAD_DIR", download_dir),
                patch.object(handlers, "check_disk_space"),
                patch.object(handlers, "download_media", side_effect=_fake_download),
            ):
                select_task = asyncio.create_task(
                    handlers.handle_quality_selection(cb_select)
                )
                await asyncio.wait_for(started.wait(), timeout=2)
                self.assertTrue(part_file.exists())

                cb_cancel = self._make_callback("dl:dljob123:cancel")
                await handlers.handle_quality_selection(cb_cancel)
                await asyncio.wait_for(select_task, timeout=2)

            cb_cancel.answer.assert_awaited_once_with(
                "🛑 Cancelling...", show_alert=False
            )
            self.assertFalse(part_file.exists())
            self.assertNotIn("dljob123", handlers.PENDING_JOBS)
            cb_select.message.edit_text.assert_any_await(
                "❌ Download cancelled and temporary files deleted.",
                reply_markup=None,
            )

    async def test_cancel_command_stops_active_upload_and_deletes_downloaded_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            download_dir = Path(tmpdir)
            media_file = download_dir / "upjob123.mp4"
            thumb_file = download_dir / "upjob123_thumb.jpg"

            handlers.PENDING_JOBS["upjob123"] = {
                "url": "https://example.com/big",
                "title": "Large Video",
                "duration": 180,
                "options_by_id": {
                    "1080p": {
                        "id": "1080p",
                        "label": "🎬 1080p",
                        "size_mb": 120.0,
                        "over_limit": False,
                        "is_audio": False,
                        "format_selector": "bv*+ba/b",
                    }
                },
                "created_at": time.monotonic(),
                "in_progress": False,
            }

            cb_select = self._make_callback("dl:upjob123:1080p")
            cb_select.message.chat = SimpleNamespace(id=123456789)
            cb_select.message.message_id = 88
            cb_select.from_user = SimpleNamespace(username="testuser")

            upload_started = asyncio.Event()

            async def _fake_download(url: str, option: dict, job_id: str) -> str:
                media_file.write_bytes(b"video-bytes")
                thumb_file.write_bytes(b"thumb-bytes")
                return str(media_file)

            async def _fake_upload(**kwargs) -> None:
                upload_started.set()
                await asyncio.sleep(30)

            cancel_msg = SimpleNamespace(reply=AsyncMock())

            with (
                patch.object(downloader, "DOWNLOAD_DIR", download_dir),
                patch.object(handlers, "MAX_UPLOAD_MB", 1950.0),
                patch.object(handlers, "MTPROTO_ENABLED", True),
                patch.object(handlers, "check_disk_space"),
                patch.object(handlers, "download_media", side_effect=_fake_download),
                patch("handlers.os.path.getsize", return_value=120 * 1024 * 1024),
                patch.object(handlers, "upload_large_media", side_effect=_fake_upload),
            ):
                select_task = asyncio.create_task(
                    handlers.handle_quality_selection(cb_select)
                )
                await asyncio.wait_for(upload_started.wait(), timeout=2)
                self.assertTrue(media_file.exists())
                self.assertTrue(thumb_file.exists())

                await handlers.handle_cancel_command(cancel_msg)
                await asyncio.wait_for(select_task, timeout=2)

            cancel_msg.reply.assert_awaited_once_with("🛑 Cancelling current download...")
            self.assertFalse(media_file.exists())
            self.assertFalse(thumb_file.exists())
            self.assertNotIn("upjob123", handlers.PENDING_JOBS)
            cb_select.message.edit_text.assert_any_await(
                "❌ Download cancelled and temporary files deleted.",
                reply_markup=None,
            )

    async def test_cancel_command_when_no_active_download(self) -> None:
        msg = SimpleNamespace(reply=AsyncMock())
        await handlers.handle_cancel_command(msg)
        msg.reply.assert_awaited_once_with("ℹ️ No active download to cancel.")


if __name__ == "__main__":
    unittest.main()
