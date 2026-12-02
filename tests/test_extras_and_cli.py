"""Tests for CLI launcher, firewall command formatting, compatibility classifier, and extras."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

import run as launcher
from app.config import ConfigStore
from app.firewall import FIREWALL_RULE_NAME, build_firewall_netsh_args, format_firewall_command
from app.main import create_app
from app.services.media_service import classify_compatibility
from app.services.server_service import LocalFlixState
from app.tray import TrayController


def test_cli_arg_parsing() -> None:
    args = launcher.parse_args(
        ["--folder", "D:\\Videos", "--port", "9000", "--no-browser", "--host-check", "off"]
    )
    assert args.folder == "D:\\Videos"
    assert args.port == 9000
    assert args.no_browser is True
    assert args.host_check == "off"


def test_firewall_netsh_command_scoped_to_private_and_program() -> None:
    exe = r"C:\LocalFlix\.venv\Scripts\python.exe"
    args = build_firewall_netsh_args(exe)
    assert "profile=private" in args
    assert "action=allow" in args
    assert "dir=in" in args
    assert f"name={FIREWALL_RULE_NAME}" in args
    cmd_str = format_firewall_command(exe)
    assert cmd_str.startswith("netsh advfirewall firewall add rule")
    assert "profile=private" in cmd_str


def test_codec_compatibility_classifier() -> None:
    h264_mp4 = classify_compatibility(
        ".mp4",
        {"video_codec": "h264", "audio_codec": "aac"},
        browser_class="ios_safari",
    )
    assert h264_mp4["status"] == "plays_natively"

    mkv_h264 = classify_compatibility(
        ".mkv",
        {"video_codec": "h264", "audio_codec": "aac"},
        browser_class="ios_safari",
    )
    assert mkv_h264["status"] == "may_not_play"

    avi_ac3 = classify_compatibility(
        ".avi",
        {"video_codec": "mpeg4", "audio_codec": "ac3"},
        browser_class="android_chrome",
    )
    assert avi_ac3["status"] == "needs_conversion"

    no_probe_mkv = classify_compatibility(".mkv", None)
    assert no_probe_mkv["status"] == "may_not_play"


def test_transcode_disabled_by_default(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    (media / "video.mkv").write_bytes(b"mkv")

    state = LocalFlixState(config_store=ConfigStore(tmp_path / "data"))
    state.config = state.config.model_copy(update={"media_root": str(media)})
    state.media_service.update_config(state.config)
    scan_res = state.media_service.rescan_sync()
    state.host_validator.update(lan_ips={"192.168.1.50"})
    vid_id = scan_res.items[0].id

    client = TestClient(
        create_app(state),
        base_url="http://192.168.1.50:8080",
        client=("192.168.1.10", 53000),
    )
    r_auth = client.get(f"/?t={state.session_manager.token}", follow_redirects=False)
    assert r_auth.status_code == 303
    r = client.get(f"/stream/{vid_id}/transcode")
    assert r.status_code == 403


def test_tray_controller_graceful_without_pystray() -> None:
    tray = TrayController("http://127.0.0.1:8079/admin", lambda: None)
    # pystray is optional and not installed in core dev env
    started = tray.start()
    assert isinstance(started, bool)
    tray.stop()
