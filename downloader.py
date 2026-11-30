"""Async yt-dlp metadata inspection, size estimation, download, and cleanup."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import sys
from pathlib import Path
from typing import Any

from config import (
    COOKIES_FILE,
    DOWNLOAD_DIR,
    DOWNLOAD_TIMEOUT_SECONDS,
    INSPECT_TIMEOUT_SECONDS,
    MAX_UPLOAD_MB,
    MIN_FREE_DISK_MB,
    YTDLP_PROXY,
)

logger = logging.getLogger(__name__)

# Serialize downloads/FFmpeg muxing to prevent OOM on low-RAM VMs (e.g. e2-micro).
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(1)

QUALITY_PRESETS: tuple[tuple[str, int, int], ...] = (
    ("1080p", 1080, 720),
    ("720p", 720, 480),
    ("480p", 480, 360),
    ("360p", 360, 0),
)

TEMP_SUFFIXES: frozenset[str] = frozenset({".part", ".ytdl", ".temp", ".tmp"})


IMPERSONATE_ERROR_MARKERS: tuple[str, ...] = (
    "http error 403",
    "http error 410",
    "http error 429",
    "cloudflare",
    "impersonat",
    "unable to download webpage",
    "forbidden",
    "403:",
    "410:",
)


def _cookie_args() -> list[str]:
    """Return yt-dlp --cookies args when a non-empty cookies file exists."""
    if COOKIES_FILE.is_file() and COOKIES_FILE.stat().st_size > 0:
        return ["--cookies", str(COOKIES_FILE)]
    return []


def _common_ytdlp_args(*, use_impersonate: bool = False) -> list[str]:
    """Build shared yt-dlp args for cookies, optional proxy, and TLS impersonation."""
    args = [*_cookie_args()]
    if YTDLP_PROXY:
        args.extend(["--proxy", YTDLP_PROXY])
    if use_impersonate:
        args.extend(["--impersonate", "chrome"])
    return args


def _should_retry_with_impersonate(error_message: str) -> bool:
    lowered = error_message.lower()
    return any(marker in lowered for marker in IMPERSONATE_ERROR_MARKERS)


async def _terminate_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Forcefully terminate a subprocess and any child processes (e.g. FFmpeg)."""
    if proc.returncode is not None:
        return

    if proc.pid is not None:
        if os.name == "nt":
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/F",
                    "/T",
                    "/PID",
                    str(proc.pid),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(killer.wait(), timeout=5)
            except Exception:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        else:
            try:
                pgid = os.getpgid(proc.pid)
                if pgid != os.getpgid(0):
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    proc.kill()
            except (ProcessLookupError, PermissionError, OSError):
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
    else:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()

    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(proc.wait(), timeout=5)


async def _run_ytdlp(args: list[str], timeout: int) -> tuple[str, str]:
    """Execute yt-dlp as an async subprocess and return (stdout, stderr)."""
    popen_kwargs: dict[str, Any] = {}
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "yt_dlp",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **popen_kwargs,
    )

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(), timeout=timeout
        )
    except asyncio.TimeoutError as exc:
        await _terminate_process_tree(proc)
        raise RuntimeError("yt-dlp timed out") from exc
    except asyncio.CancelledError:
        await _terminate_process_tree(proc)
        raise

    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")

    if proc.returncode != 0:
        lines = [line.strip() for line in (stderr or stdout).splitlines() if line.strip()]
        last_line = lines[-1] if lines else f"exit code {proc.returncode}"
        raise RuntimeError(f"yt-dlp failed: {last_line}")

    return stdout, stderr


def _positive_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


def estimate_stream_bytes(fmt: dict[str, Any], duration: float | None) -> int:
    """Estimate stream size in bytes from filesize, filesize_approx, or bitrate."""
    for key in ("filesize", "filesize_approx"):
        size = _positive_number(fmt.get(key))
        if size is not None:
            return int(size)

    dur = _positive_number(duration)
    if dur is None:
        return 0

    for rate_key in ("tbr", "vbr", "abr"):
        bitrate_kbps = _positive_number(fmt.get(rate_key))
        if bitrate_kbps is not None:
            return int((bitrate_kbps * 1000.0 / 8.0) * dur)

    return 0


def _is_audio_only(fmt: dict[str, Any]) -> bool:
    return fmt.get("vcodec") == "none" and fmt.get("acodec") not in (None, "none")


def _is_video_stream(fmt: dict[str, Any]) -> bool:
    return fmt.get("vcodec") not in (None, "none")


def _audio_rank(fmt: dict[str, Any]) -> tuple[int, float, float, float]:
    ext = fmt.get("ext") or ""
    acodec = str(fmt.get("acodec") or "")
    prefer_m4a = int(ext == "m4a" or acodec.startswith(("mp4a", "aac")))
    return (
        prefer_m4a,
        _positive_number(fmt.get("abr")) or 0.0,
        _positive_number(fmt.get("tbr")) or 0.0,
        _positive_number(fmt.get("filesize")) or _positive_number(fmt.get("filesize_approx")) or 0.0,
    )


def _video_rank(fmt: dict[str, Any]) -> tuple[int, int, float, float, float]:
    ext = fmt.get("ext") or ""
    vcodec = str(fmt.get("vcodec") or "")
    is_mp4 = int(ext == "mp4")
    is_h264_mp4 = int(is_mp4 and vcodec.startswith("avc1"))
    return (
        is_h264_mp4,
        is_mp4,
        _positive_number(fmt.get("height")) or 0.0,
        _positive_number(fmt.get("tbr")) or 0.0,
        _positive_number(fmt.get("filesize")) or _positive_number(fmt.get("filesize_approx")) or 0.0,
    )


def _bytes_to_mb(total_bytes: int) -> float | None:
    if total_bytes <= 0:
        return None
    return round(total_bytes / (1024 * 1024), 1)


def _build_video_option(
    preset_id: str,
    label: str,
    best_video: dict[str, Any] | None,
    audio_bytes: int,
    duration: float | None,
    format_selector: str,
    max_upload_mb: float,
) -> dict[str, Any]:
    if best_video is None:
        total_bytes = 0
    else:
        video_bytes = estimate_stream_bytes(best_video, duration)
        if best_video.get("acodec") in (None, "none"):
            if video_bytes > 0 and audio_bytes > 0:
                total_bytes = video_bytes + audio_bytes
            elif video_bytes > 0:
                total_bytes = video_bytes
            else:
                total_bytes = 0
        else:
            total_bytes = video_bytes

    size_mb = _bytes_to_mb(total_bytes)
    return {
        "id": preset_id,
        "label": label,
        "size_mb": size_mb,
        "over_limit": bool(size_mb is not None and size_mb > max_upload_mb),
        "format_selector": format_selector,
        "is_audio": False,
    }


def parse_formats_info(info: dict[str, Any], max_upload_mb: float = MAX_UPLOAD_MB) -> dict[str, Any]:
    """Build normalized title, duration, and quality options from yt-dlp JSON info."""
    title = str(info.get("title") or "Untitled Video").strip() or "Untitled Video"
    duration = _positive_number(info.get("duration"))
    formats = [f for f in (info.get("formats") or []) if isinstance(f, dict)]

    audio_streams = [f for f in formats if _is_audio_only(f)]
    best_audio = max(audio_streams, key=_audio_rank) if audio_streams else None
    audio_bytes = estimate_stream_bytes(best_audio, duration) if best_audio else 0

    video_streams = [f for f in formats if _is_video_stream(f)]
    options: list[dict[str, Any]] = []

    for preset_id, target_height, lower_height in QUALITY_PRESETS:
        candidates = [
            f
            for f in video_streams
            if (h := _positive_number(f.get("height"))) is not None
            and lower_height < h <= target_height
        ]
        if not candidates:
            continue

        best_video = max(candidates, key=_video_rank)
        format_selector = (
            f"bv*[height<={target_height}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={target_height}]+ba/"
            f"b[height<={target_height}][ext=mp4]/"
            f"b[height<={target_height}]"
        )
        options.append(
            _build_video_option(
                preset_id=preset_id,
                label=f"🎬 {preset_id}",
                best_video=best_video,
                audio_bytes=audio_bytes,
                duration=duration,
                format_selector=format_selector,
                max_upload_mb=max_upload_mb,
            )
        )

    if not options:
        best_video = max(video_streams, key=_video_rank) if video_streams else None
        options.append(
            _build_video_option(
                preset_id="best",
                label="🎬 Best",
                best_video=best_video,
                audio_bytes=audio_bytes,
                duration=duration,
                format_selector="bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b[ext=mp4]/b",
                max_upload_mb=max_upload_mb,
            )
        )

    if audio_bytes > 0:
        mp3_bytes = audio_bytes
    elif duration is not None:
        mp3_bytes = int((192.0 * 1000.0 / 8.0) * duration)
    else:
        mp3_bytes = 0

    mp3_size_mb = _bytes_to_mb(mp3_bytes)
    options.append(
        {
            "id": "mp3",
            "label": "🎵 Audio MP3",
            "size_mb": mp3_size_mb,
            "over_limit": bool(mp3_size_mb is not None and mp3_size_mb > max_upload_mb),
            "format_selector": "ba/b",
            "is_audio": True,
        }
    )

    return {
        "title": title,
        "duration": duration,
        "options": options,
    }


async def inspect_formats(url: str) -> dict[str, Any]:
    """Inspect available streams and estimated MB sizes for a media URL."""
    base_args = [
        "--dump-single-json",
        "--no-playlist",
        "--no-warnings",
    ]
    used_impersonate = False
    try:
        stdout, _ = await _run_ytdlp(
            [*base_args, *_common_ytdlp_args(use_impersonate=False), url],
            timeout=INSPECT_TIMEOUT_SECONDS,
        )
    except RuntimeError as exc:
        if not _should_retry_with_impersonate(str(exc)):
            raise
        logger.info("Retrying inspect_formats with Chrome impersonation for %s", url)
        used_impersonate = True
        stdout, _ = await _run_ytdlp(
            [*base_args, *_common_ytdlp_args(use_impersonate=True), url],
            timeout=INSPECT_TIMEOUT_SECONDS,
        )

    try:
        info = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Failed to parse yt-dlp metadata JSON") from exc

    parsed = parse_formats_info(info)
    if used_impersonate:
        for opt in parsed["options"]:
            opt["use_impersonate"] = True
    return parsed


def _find_downloaded_file(job_id: str, is_audio: bool) -> Path:
    preferred_ext = ".mp3" if is_audio else ".mp4"
    candidates = [
        path
        for path in DOWNLOAD_DIR.glob(f"{job_id}.*")
        if path.is_file() and path.suffix.lower() not in TEMP_SUFFIXES
    ]
    if not candidates:
        raise RuntimeError("Download finished but no output file was produced")

    for candidate in candidates:
        if candidate.suffix.lower() == preferred_ext:
            return candidate
    return candidates[0]


async def download_media(url: str, option: dict[str, Any], job_id: str) -> str:
    """Download and mux/extract the requested media preset into DOWNLOAD_DIR."""
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    output_template = str(DOWNLOAD_DIR / f"{job_id}.%(ext)s")

    def _build_args(use_impersonate: bool) -> list[str]:
        args = [
            "--no-playlist",
            "--no-warnings",
            "-f",
            option["format_selector"],
            "-o",
            output_template,
            *_common_ytdlp_args(use_impersonate=use_impersonate),
        ]
        if option.get("is_audio"):
            args.extend(["-x", "--audio-format", "mp3", "--audio-quality", "192K"])
        else:
            args.extend(["--merge-output-format", "mp4"])
        args.append(url)
        return args

    initial_impersonate = bool(option.get("use_impersonate"))
    async with DOWNLOAD_SEMAPHORE:
        try:
            await _run_ytdlp(
                _build_args(initial_impersonate), timeout=DOWNLOAD_TIMEOUT_SECONDS
            )
        except RuntimeError as exc:
            if initial_impersonate or not _should_retry_with_impersonate(str(exc)):
                raise
            logger.info("Retrying download_media with Chrome impersonation for %s", url)
            await _run_ytdlp(_build_args(True), timeout=DOWNLOAD_TIMEOUT_SECONDS)

    output_file = _find_downloaded_file(job_id, bool(option.get("is_audio")))
    return str(output_file.resolve())


def check_disk_space(
    estimated_mb: float | None, download_dir: Path = DOWNLOAD_DIR
) -> None:
    """Verify sufficient free disk space before downloading and muxing media."""
    download_dir.mkdir(parents=True, exist_ok=True)
    free_mb = shutil.disk_usage(download_dir).free / (1024 * 1024)
    required_mb = max(MIN_FREE_DISK_MB, (estimated_mb or 0.0) * 2.2 + 300.0)
    if free_mb < required_mb:
        raise RuntimeError(
            f"Not enough disk space on server ({free_mb:.0f} MB free, "
            f"need ~{required_mb:.0f} MB). Choose a lower quality."
        )


def cleanup_job_files(job_id: str) -> None:
    """Delete all temporary or completed files in DOWNLOAD_DIR belonging to job_id."""
    if not DOWNLOAD_DIR.exists():
        return

    for path in DOWNLOAD_DIR.iterdir():
        if not path.name.startswith(job_id):
            continue
        try:
            if path.is_file() or path.is_symlink():
                path.unlink(missing_ok=True)
            elif path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
        except Exception as exc:  # pragma: no cover - defensive logging
            logger.warning("Failed to remove temporary file %s: %s", path, exc)
