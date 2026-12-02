"""Tests for recursive media scanning, filtering, Unicode paths, and escape skipping."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from app.config import DEFAULT_SUBTITLE_EXTENSIONS, DEFAULT_VIDEO_EXTENSIONS
from app.scanner import InvalidFolderError, scan_directory


def test_scan_nested_unicode_and_filtering(tmp_path: Path) -> None:
    (tmp_path / "readme.txt").write_text("ignore", encoding="utf-8")
    (tmp_path / "image.jpg").write_bytes(b"\xff\xd8\xff")
    (tmp_path / "clip.mp4").write_bytes(b"video-bytes")
    (tmp_path / "clip.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")

    nested = tmp_path / "Shows 2026" / "Season 1 (日本語)"
    nested.mkdir(parents=True)
    (nested / "Ep 01.mkv").write_bytes(b"mkv-data")
    (nested / "Ep 01.en.vtt").write_text(
        "WEBVTT\n\n00:00.000 --> 00:01.000\nHi\n",
        encoding="utf-8",
    )

    result = scan_directory(
        tmp_path,
        b"k" * 32,
        set(DEFAULT_VIDEO_EXTENSIONS),
        set(DEFAULT_SUBTITLE_EXTENSIONS),
    )

    assert len(result.items) == 2
    names = {item.name for item in result.items}
    assert names == {"clip.mp4", "Ep 01.mkv"}

    clip = next(i for i in result.items if i.name == "clip.mp4")
    assert len(clip.subtitles) == 1
    assert clip.subtitles[0].name == "clip.srt"

    ep = next(i for i in result.items if i.name == "Ep 01.mkv")
    assert len(ep.subtitles) == 1
    assert ep.subtitles[0].language_hint == "en"
    assert result.folders[""].video_count == 2
    assert result.folders["Shows 2026"].video_count == 1


def test_scan_skips_escaping_symlink_or_junction(tmp_path: Path) -> None:
    root = tmp_path / "library"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "safe.mp4").write_bytes(b"123")
    (outside / "private.mp4").write_bytes(b"456")

    escape = root / "bad_link"
    created = False
    try:
        os.symlink(outside, escape, target_is_directory=True)
        created = True
    except OSError:
        if sys.platform == "win32":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(escape), str(outside)],
                capture_output=True,
                text=True,
                check=False,
            )
            created = proc.returncode == 0 and escape.exists()

    result = scan_directory(
        root,
        b"k" * 32,
        set(DEFAULT_VIDEO_EXTENSIONS),
        set(DEFAULT_SUBTITLE_EXTENSIONS),
    )
    assert [i.name for i in result.items] == ["safe.mp4"]
    if created:
        assert any("outside" in w.lower() for w in result.warnings)


def test_scan_invalid_folder_raises(tmp_path: Path) -> None:
    try:
        scan_directory(
            tmp_path / "does_not_exist",
            b"k" * 32,
            set(DEFAULT_VIDEO_EXTENSIONS),
            set(DEFAULT_SUBTITLE_EXTENSIONS),
        )
        raise AssertionError("Expected InvalidFolderError")
    except InvalidFolderError:
        pass
