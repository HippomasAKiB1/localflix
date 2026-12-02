"""Tests for configuration persistence, secret creation, and extension normalization."""

from __future__ import annotations

from pathlib import Path

from app.config import AppConfig, ConfigStore, normalize_ext_list


def test_normalize_ext_list() -> None:
    assert normalize_ext_list(["MP4", ".mkv", "  webm ", "mp4", ""]) == [".mp4", ".mkv", ".webm"]


def test_config_store_roundtrip(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    cfg = AppConfig(media_root=str(tmp_path), preferred_port=9090, allow_downloads=True)
    store.save(cfg)

    loaded = store.load()
    assert loaded.media_root == str(tmp_path)
    assert loaded.preferred_port == 9090
    assert loaded.allow_downloads is True


def test_config_store_corrupt_fallback(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    store.ensure_dir()
    store.config_path.write_text("{not valid json", encoding="utf-8")
    loaded = store.load()
    assert loaded.preferred_port == 8080


def test_install_secret_persists(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    s1 = store.get_or_create_install_secret()
    s2 = store.get_or_create_install_secret()
    assert len(s1) == 32
    assert s1 == s2
