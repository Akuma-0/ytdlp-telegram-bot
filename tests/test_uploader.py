"""Unit tests for uploader.py and downloader disk-space checks."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import downloader
import uploader


class FormatUploadProgressTests(unittest.TestCase):
    def test_formats_percentage_and_megabytes(self) -> None:
        msg = uploader.format_upload_progress(
            sent_bytes=84 * 1024 * 1024,
            total_bytes=200 * 1024 * 1024,
        )
        self.assertEqual(
            msg,
            "📤 Uploading large file to Telegram... 42% (84.0 / 200.0 MB)",
        )

    def test_handles_zero_total_bytes(self) -> None:
        msg = uploader.format_upload_progress(
            sent_bytes=5 * 1024 * 1024,
            total_bytes=0,
        )
        self.assertEqual(msg, "📤 Uploading large file to Telegram... (5.0 MB)")


class ResolveTargetEntityTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_direct_cached_entity(self) -> None:
        client = SimpleNamespace(
            get_input_entity=AsyncMock(return_value="input_peer"),
            get_messages=AsyncMock(),
        )
        entity = await uploader.resolve_target_entity(client, 12345, message_id=99)
        self.assertEqual(entity, "input_peer")
        client.get_messages.assert_not_awaited()

    async def test_warms_cache_via_get_messages_when_needed(self) -> None:
        client = SimpleNamespace(
            get_input_entity=AsyncMock(side_effect=[ValueError("not cached"), "warmed_peer"]),
            get_messages=AsyncMock(return_value=None),
        )
        entity = await uploader.resolve_target_entity(client, 12345, message_id=99)
        self.assertEqual(entity, "warmed_peer")
        client.get_messages.assert_awaited_once_with(None, ids=99)

    async def test_falls_back_to_username(self) -> None:
        client = SimpleNamespace(
            get_input_entity=AsyncMock(
                side_effect=[ValueError("id miss"), ValueError("still miss"), "user_peer"]
            ),
            get_messages=AsyncMock(return_value=None),
        )
        entity = await uploader.resolve_target_entity(
            client, 12345, message_id=99, username="alice"
        )
        self.assertEqual(entity, "user_peer")
        self.assertEqual(client.get_input_entity.await_args_list[-1].args, ("alice",))

    async def test_raises_clear_error_when_all_resolution_paths_fail(self) -> None:
        client = SimpleNamespace(
            get_input_entity=AsyncMock(side_effect=ValueError("unknown")),
            get_messages=AsyncMock(return_value=None),
        )
        with self.assertRaises(RuntimeError) as ctx:
            await uploader.resolve_target_entity(client, 12345, message_id=99, username="alice")
        self.assertIn("Could not resolve Telegram chat entity", str(ctx.exception))


class CheckDiskSpaceTests(unittest.TestCase):
    def test_passes_with_sufficient_free_space_and_raises_when_low(self) -> None:
        Usage = namedtuple("Usage", ["total", "used", "free"])
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            with patch(
                "downloader.shutil.disk_usage",
                return_value=Usage(10_000_000_000, 1_000_000_000, 5_000 * 1024 * 1024),
            ):
                downloader.check_disk_space(500.0, download_dir=tmp_path)

            with patch(
                "downloader.shutil.disk_usage",
                return_value=Usage(10_000_000_000, 9_800_000_000, 200 * 1024 * 1024),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    downloader.check_disk_space(500.0, download_dir=tmp_path)
                self.assertIn("Not enough disk space", str(ctx.exception))


class SubprocessCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelling_simple_subprocess_terminates_process(self) -> None:
        real_create = asyncio.create_subprocess_exec
        started_procs: list[asyncio.subprocess.Process] = []

        async def _spawn_sleeper(*args, **kwargs):
            if args and args[0] == "taskkill":
                return await real_create(*args, **kwargs)
            forwarded = {
                k: v
                for k, v in kwargs.items()
                if k in ("stdout", "stderr", "start_new_session")
            }
            proc = await real_create(
                sys.executable,
                "-c",
                "import time; time.sleep(30)",
                **forwarded,
            )
            started_procs.append(proc)
            return proc

        with patch.object(
            uploader.asyncio, "create_subprocess_exec", side_effect=_spawn_sleeper
        ):
            task = asyncio.create_task(
                uploader._run_simple_subprocess(["ffprobe", "-version"], timeout=30)
            )
            while not started_procs:
                await asyncio.sleep(0.02)

            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(len(started_procs), 1)
        self.assertIsNotNone(started_procs[0].returncode)


if __name__ == "__main__":
    unittest.main()
