"""Unit tests for downloader.py."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import downloader


class EstimateStreamBytesTests(unittest.TestCase):
    def test_prefers_exact_filesize_then_approx_then_bitrate(self) -> None:
        self.assertEqual(
            downloader.estimate_stream_bytes(
                {"filesize": 2_000_000, "filesize_approx": 1_500_000, "tbr": 500},
                duration=10,
            ),
            2_000_000,
        )
        self.assertEqual(
            downloader.estimate_stream_bytes(
                {"filesize": None, "filesize_approx": 1_500_000, "tbr": 500},
                duration=10,
            ),
            1_500_000,
        )
        # 800 kbps * 10 s = 1,000,000 bytes
        self.assertEqual(
            downloader.estimate_stream_bytes({"tbr": 800}, duration=10),
            1_000_000,
        )
        self.assertEqual(
            downloader.estimate_stream_bytes({"vbr": 400}, duration=10),
            500_000,
        )
        self.assertEqual(
            downloader.estimate_stream_bytes({}, duration=10),
            0,
        )
        self.assertEqual(
            downloader.estimate_stream_bytes({"tbr": 800}, duration=None),
            0,
        )


class ParseFormatsInfoTests(unittest.TestCase):
    def test_video_only_plus_audio_mb_calculation_and_h264_preference(self) -> None:
        info = {
            "title": "Sample Video",
            "duration": 60,
            "formats": [
                # Audio streams
                {
                    "format_id": "251",
                    "ext": "webm",
                    "vcodec": "none",
                    "acodec": "opus",
                    "abr": 160,
                    "filesize": 1 * 1024 * 1024,
                },
                {
                    "format_id": "140",
                    "ext": "m4a",
                    "vcodec": "none",
                    "acodec": "mp4a.40.2",
                    "abr": 128,
                    "filesize": 2 * 1024 * 1024,  # 2.0 MB
                },
                # 1080p vp9 webm (large, > 49.5 MB) and 1080p avc1 mp4 (50.0 MB total)
                {
                    "format_id": "248",
                    "ext": "webm",
                    "height": 1080,
                    "vcodec": "vp9",
                    "acodec": "none",
                    "filesize": 60 * 1024 * 1024,
                },
                {
                    "format_id": "137",
                    "ext": "mp4",
                    "height": 1080,
                    "vcodec": "avc1.640028",
                    "acodec": "none",
                    "filesize": 48 * 1024 * 1024,  # + 2 MB audio = 50.0 MB > 49.5
                },
                # 720p mp4 H.264 (10 MB + 2 MB audio = 12.0 MB)
                {
                    "format_id": "136",
                    "ext": "mp4",
                    "height": 720,
                    "vcodec": "avc1.4d401f",
                    "acodec": "none",
                    "filesize": 10 * 1024 * 1024,
                },
            ],
        }

        result = downloader.parse_formats_info(info, max_upload_mb=49.5)
        self.assertEqual(result["title"], "Sample Video")
        self.assertEqual(result["duration"], 60.0)

        by_id = {opt["id"]: opt for opt in result["options"]}
        self.assertEqual(list(by_id.keys()), ["1080p", "720p", "mp3"])

        self.assertEqual(by_id["1080p"]["size_mb"], 50.0)
        self.assertTrue(by_id["1080p"]["over_limit"])
        self.assertFalse(by_id["1080p"]["is_audio"])

        self.assertEqual(by_id["720p"]["size_mb"], 12.0)
        self.assertFalse(by_id["720p"]["over_limit"])

        self.assertEqual(by_id["mp3"]["size_mb"], 2.0)
        self.assertFalse(by_id["mp3"]["over_limit"])
        self.assertTrue(by_id["mp3"]["is_audio"])

    def test_muxed_streams_do_not_double_count_audio(self) -> None:
        info = {
            "title": "TikTok Clip",
            "duration": 15,
            "formats": [
                {
                    "format_id": "audio",
                    "ext": "m4a",
                    "vcodec": "none",
                    "acodec": "mp4a.40.2",
                    "filesize": 1 * 1024 * 1024,
                },
                {
                    "format_id": "muxed-720",
                    "ext": "mp4",
                    "height": 720,
                    "vcodec": "avc1.4d401f",
                    "acodec": "mp4a.40.2",
                    "filesize": 8 * 1024 * 1024,
                },
            ],
        }

        result = downloader.parse_formats_info(info)
        by_id = {opt["id"]: opt for opt in result["options"]}
        self.assertEqual(list(by_id.keys()), ["720p", "mp3"])
        self.assertEqual(by_id["720p"]["size_mb"], 8.0)

    def test_vertical_video_falls_back_to_best_preset(self) -> None:
        info = {
            "title": "Vertical Short",
            "duration": 20,
            "formats": [
                {
                    "format_id": "v1",
                    "ext": "mp4",
                    "width": 1080,
                    "height": 1920,
                    "vcodec": "avc1.640028",
                    "acodec": "mp4a.40.2",
                    "filesize": 5 * 1024 * 1024,
                }
            ],
        }

        result = downloader.parse_formats_info(info)
        by_id = {opt["id"]: opt for opt in result["options"]}
        self.assertIn("best", by_id)
        self.assertEqual(by_id["best"]["size_mb"], 5.0)
        self.assertIn("mp3", by_id)

    def test_missing_size_and_bitrate_yields_none(self) -> None:
        info = {
            "title": "Unknown Size Video",
            "duration": None,
            "formats": [
                {
                    "format_id": "720",
                    "ext": "mp4",
                    "height": 720,
                    "vcodec": "avc1.4d401f",
                    "acodec": "mp4a.40.2",
                }
            ],
        }

        result = downloader.parse_formats_info(info)
        by_id = {opt["id"]: opt for opt in result["options"]}
        self.assertIsNone(by_id["720p"]["size_mb"])
        self.assertFalse(by_id["720p"]["over_limit"])
        self.assertIsNone(by_id["mp3"]["size_mb"])


class CleanupJobFilesTests(unittest.TestCase):
    def test_cleanup_removes_only_matching_job_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            download_dir = Path(tmpdir)
            target_files = [
                download_dir / "abc12345.mp4",
                download_dir / "abc12345.mp4.part",
                download_dir / "abc12345.temp.mkv",
            ]
            other_file = download_dir / "zzz99999.mp4"
            for path in [*target_files, other_file]:
                path.write_bytes(b"data")

            with patch.object(downloader, "DOWNLOAD_DIR", download_dir):
                downloader.cleanup_job_files("abc12345")

            for path in target_files:
                self.assertFalse(path.exists())
            self.assertTrue(other_file.exists())


class ImpersonateAndProxyTests(unittest.IsolatedAsyncioTestCase):
    def test_should_retry_with_impersonate_matches_expected_errors(self) -> None:
        self.assertTrue(
            downloader._should_retry_with_impersonate(
                "yt-dlp failed: ERROR: Unable to download webpage: HTTP Error 410: Gone"
            )
        )
        self.assertTrue(
            downloader._should_retry_with_impersonate(
                "yt-dlp failed: ERROR: HTTP Error 403: Forbidden"
            )
        )
        self.assertTrue(
            downloader._should_retry_with_impersonate(
                "yt-dlp failed: Cloudflare anti-bot challenge"
            )
        )
        self.assertFalse(
            downloader._should_retry_with_impersonate("yt-dlp failed: Video unavailable")
        )
        self.assertFalse(downloader._should_retry_with_impersonate("yt-dlp timed out"))

    def test_common_ytdlp_args_includes_proxy_and_impersonate(self) -> None:
        with (
            patch.object(downloader, "YTDLP_PROXY", "socks5://127.0.0.1:1080"),
            patch.object(downloader, "_cookie_args", return_value=[]),
        ):
            args = downloader._common_ytdlp_args(use_impersonate=True)
        self.assertEqual(
            args, ["--proxy", "socks5://127.0.0.1:1080", "--impersonate", "chrome"]
        )

    async def test_inspect_formats_retries_with_impersonate_on_410(self) -> None:
        sample_json = json.dumps(
            {
                "title": "Protected Clip",
                "duration": 10,
                "formats": [
                    {
                        "format_id": "1",
                        "ext": "mp4",
                        "height": 720,
                        "vcodec": "avc1.4d401f",
                        "acodec": "mp4a.40.2",
                        "filesize": 2 * 1024 * 1024,
                    }
                ],
            }
        )
        mock_run = AsyncMock(
            side_effect=[
                RuntimeError("yt-dlp failed: ERROR: HTTP Error 410: Gone"),
                (sample_json, ""),
            ]
        )

        with patch.object(downloader, "_run_ytdlp", mock_run):
            result = await downloader.inspect_formats("https://example.com/v")

        self.assertEqual(mock_run.await_count, 2)
        first_args = mock_run.await_args_list[0].args[0]
        second_args = mock_run.await_args_list[1].args[0]
        self.assertNotIn("--impersonate", first_args)
        self.assertIn("--impersonate", second_args)
        self.assertIn("chrome", second_args)
        self.assertTrue(all(opt.get("use_impersonate") for opt in result["options"]))


class SubprocessCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelling_run_ytdlp_terminates_live_subprocess(self) -> None:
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
            downloader.asyncio, "create_subprocess_exec", side_effect=_spawn_sleeper
        ):
            task = asyncio.create_task(
                downloader._run_ytdlp(["--version"], timeout=30)
            )
            while not started_procs:
                await asyncio.sleep(0.02)

            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(len(started_procs), 1)
        self.assertIsNotNone(started_procs[0].returncode)
        self.assertFalse(downloader.DOWNLOAD_SEMAPHORE.locked())


if __name__ == "__main__":
    unittest.main()
