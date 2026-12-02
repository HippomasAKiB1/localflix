"""Tests for opaque ID determinism, path traversal protection, ADS, and symlink/junction escapes."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.ids import PathSecurityError, compute_opaque_id, normalize_rel_path, resolve_safe_path


def test_opaque_id_deterministic() -> None:
    secret = b"0" * 32
    id1 = compute_opaque_id(secret, "Movies/Action/Clip.mp4", case_insensitive=True)
    id2 = compute_opaque_id(secret, "movies\\action\\clip.mp4", case_insensitive=True)
    id3 = compute_opaque_id(secret, "Movies/Action/Other.mp4", case_insensitive=True)
    assert id1 == id2
    assert id1 != id3
    assert len(id1) == 24


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "../secret.mp4",
        "movies/../../etc/passwd",
        "movies\\..\\..\\secret.mp4",
        "%2e%2e/secret.mp4",
        "movies/%2E%2E/secret.mp4",
        "/etc/passwd",
        "\\Windows\\System32\\cmd.exe",
        "C:\\Videos\\movie.mp4",
        "movie.mp4:Zone.Identifier",
        "folder:stream/movie.mp4",
        "CON.mp4",
        "sub/nul.srt",
        "LPT1.mkv",
        "movie.mp4 ",
        "movie.mp4.",
        "a\x00b.mp4",
    ],
)
def test_bad_paths_rejected(tmp_path: Path, bad_path: str) -> None:
    with pytest.raises(PathSecurityError):
        normalize_rel_path(bad_path)
    with pytest.raises(PathSecurityError):
        resolve_safe_path(tmp_path, bad_path)


def test_valid_unicode_and_space_path(tmp_path: Path) -> None:
    sub = tmp_path / "Séries 日本語"
    sub.mkdir()
    vid = sub / "Episode 01 — Pilot.mp4"
    vid.write_bytes(b"ftypmp42")

    resolved = resolve_safe_path(tmp_path, "Séries 日本語/Episode 01 — Pilot.mp4")
    assert resolved == Path(os.path.realpath(vid))


def test_symlink_or_junction_escape_rejected(tmp_path: Path) -> None:
    root = tmp_path / "media"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    secret_file = outside / "secret.mp4"
    secret_file.write_bytes(b"secret")

    link_dir = root / "escape_link"
    created = False
    try:
        os.symlink(outside, link_dir, target_is_directory=True)
        created = True
    except OSError:
        if sys.platform == "win32":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_dir), str(outside)],
                capture_output=True,
                text=True,
                check=False,
            )
            created = proc.returncode == 0 and link_dir.exists()

    if not created:
        pytest.skip("OS lacks privilege to create symlink or directory junction")

    with pytest.raises(PathSecurityError):
        resolve_safe_path(root, "escape_link/secret.mp4")
