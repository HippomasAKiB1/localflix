"""Optional FFmpeg/FFprobe helpers for lazy codec probing, thumbnails, and remux/transcode."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio

logger = logging.getLogger("localflix.ffmpeg")

_TEXT_FFMPEG_SUB_CODECS: frozenset[str] = frozenset(
    {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
)


def _find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        exe = f"{name}.exe"
        local_app = Path(os.environ.get("LOCALAPPDATA", ""))
        candidates = [
            local_app / "Microsoft" / "WindowsApps" / exe,
            local_app / "Microsoft" / "WinGet" / "Links" / exe,
            Path("C:/ffmpeg/bin") / exe,
            Path("C:/Program Files/ffmpeg/bin") / exe,
        ]
        for cand in candidates:
            if cand.is_file():
                return str(cand)
        winget_pkgs = local_app / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.is_dir():
            for match in winget_pkgs.glob(f"Gyan.FFmpeg*/**/bin/{exe}"):
                if match.is_file():
                    return str(match)
    return None


def ffprobe_path() -> str | None:
    """Return path to ffprobe executable if installed."""
    return _find_binary("ffprobe")


def ffmpeg_path() -> str | None:
    """Return path to ffmpeg executable if installed."""
    return _find_binary("ffmpeg")


def _probe_sync(probe_bin: str, file_path: Path) -> tuple[float | None, dict[str, Any] | None]:
    cmd = [
        probe_bin,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(file_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False)
    except (OSError, subprocess.SubprocessError):
        return None, None
    if proc.returncode != 0 or not proc.stdout:
        return None, None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None, None

    duration: float | None = None
    fmt = data.get("format") or {}
    if fmt.get("duration") is not None:
        with contextlib.suppress(TypeError, ValueError):
            duration = round(float(fmt["duration"]), 2)

    video_codec: str | None = None
    audio_codec: str | None = None
    width: int | None = None
    height: int | None = None
    subtitle_tracks: list[dict[str, Any]] = []
    sub_idx = 0
    for stream in data.get("streams") or []:
        ctype = stream.get("codec_type")
        if ctype == "video" and video_codec is None:
            video_codec = stream.get("codec_name")
            width = stream.get("width")
            height = stream.get("height")
        elif ctype == "audio" and audio_codec is None:
            audio_codec = stream.get("codec_name")
        elif ctype == "subtitle":
            tags = stream.get("tags") or {}
            cname = str(stream.get("codec_name") or "").lower()
            lang = tags.get("language")
            title = tags.get("title")
            supported = cname in _TEXT_FFMPEG_SUB_CODECS
            parts = [p for p in (title, lang.upper() if lang else None) if p]
            label = " · ".join(parts) if parts else f"Track {sub_idx + 1}"
            subtitle_tracks.append(
                {
                    "index": sub_idx,
                    "language": lang,
                    "title": title,
                    "codec": cname,
                    "supported": supported,
                    "label": f"{label} (Embedded)" if supported else f"{label} (Bitmap)",
                }
            )
            sub_idx += 1

    codec_info = {
        "video_codec": video_codec,
        "audio_codec": audio_codec,
        "width": width,
        "height": height,
        "format_name": fmt.get("format_name"),
        "subtitle_tracks": subtitle_tracks,
    }
    return duration, codec_info


async def probe_media_async(file_path: Path) -> tuple[float | None, dict[str, Any] | None]:
    """Lazily inspect media duration and codecs via ffprobe if available."""
    probe_bin = ffprobe_path()
    if not probe_bin:
        return None, None
    return await anyio.to_thread.run_sync(_probe_sync, probe_bin, file_path)


def _generate_thumb_sync(ffmpeg_bin: str, file_path: Path, dest_path: Path) -> bool:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".tmp.jpg")
    cmd = [
        ffmpeg_bin,
        "-y",
        "-ss",
        "00:00:05",
        "-i",
        str(file_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=480:-2",
        "-q:v",
        "5",
        str(tmp_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=12, check=False)
    except (OSError, subprocess.SubprocessError):
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        return False
    if proc.returncode != 0 or not tmp_path.exists() or tmp_path.stat().st_size == 0:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        return False
    tmp_path.replace(dest_path)
    return True


async def get_or_create_thumbnail(
    file_path: Path,
    cache_dir: Path,
    cache_key: str,
) -> Path | None:
    """Return cached thumbnail path or lazily generate one via ffmpeg if installed."""
    dest = cache_dir / f"{cache_key}.jpg"
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    ffmpeg_bin = ffmpeg_path()
    if not ffmpeg_bin:
        return None
    ok = await anyio.to_thread.run_sync(_generate_thumb_sync, ffmpeg_bin, file_path, dest)
    return dest if ok else None


def _extract_sub_sync(ffmpeg_bin: str, file_path: Path, sub_index: int) -> str | None:
    cmd = [
        ffmpeg_bin,
        "-v",
        "error",
        "-i",
        str(file_path),
        "-map",
        f"0:s:{sub_index}",
        "-f",
        "webvtt",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


async def extract_embedded_subtitle_ffmpeg(file_path: Path, sub_index: int) -> str | None:
    """Extract an embedded subtitle stream to WebVTT using ffmpeg if installed."""
    ffmpeg_bin = ffmpeg_path()
    if not ffmpeg_bin:
        return None
    return await anyio.to_thread.run_sync(_extract_sub_sync, ffmpeg_bin, file_path, sub_index)


async def stream_ffmpeg_mp4(
    file_path: Path,
    *,
    remux_only: bool = False,
    start_seconds: float = 0.0,
) -> AsyncIterator[bytes]:
    """Stream on-demand FFmpeg fragmented MP4 output in chunks (never buffered in RAM)."""
    ffmpeg_bin = ffmpeg_path()
    if not ffmpeg_bin:
        raise RuntimeError("FFmpeg is not installed on this machine.")

    cmd: list[str] = [ffmpeg_bin, "-v", "error"]
    if start_seconds > 0:
        cmd.extend(["-ss", f"{start_seconds:.2f}"])
    cmd.extend(["-i", str(file_path), "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"])
    if remux_only:
        cmd.extend(["-c:v", "copy", "-c:a", "aac", "-ac", "2", "-b:a", "192k"])
    else:
        cmd.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-ac",
                "2",
                "-b:a",
                "192k",
            ]
        )
    cmd.extend(["-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"])

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        if proc.stdout is None:
            return
        while True:
            chunk = await proc.stdout.read(256 * 1024)
            if not chunk:
                break
            yield chunk
    finally:
        if proc.returncode is None:
            proc.terminate()
            with contextlib.suppress(ProcessLookupError, TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
