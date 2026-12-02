"""Tests for ServerService lifecycle, port conflict, double-start guard, and QR/admin API."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import ConfigStore
from app.main import create_admin_app, create_app, create_media_app
from app.network import NetworkCandidate, find_available_port
from app.services.server_service import (
    LocalFlixState,
    ServerAlreadyRunningError,
    ServerService,
    ServerStartError,
)


def _make_state(tmp_path: Path) -> tuple[LocalFlixState, ServerService]:
    store = ConfigStore(tmp_path / "data")
    state = LocalFlixState(config_store=store)
    admin_port = find_available_port(18200, host="127.0.0.1")
    svc = ServerService(state, create_media_app, admin_port=admin_port)
    state.server_service = svc
    return state, svc


def test_server_start_stop_double_start_and_port_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media_dir = tmp_path / "movies"
    media_dir.mkdir()
    (media_dir / "demo.mp4").write_bytes(b"ftypmp42" + b"\x00" * 1024)

    monkeypatch.setattr(
        "app.services.server_service.select_best_lan_ip",
        lambda preferred=None: (
            "192.168.1.55",
            [NetworkCandidate(ip="192.168.1.55", interface_name="Wi-Fi", kind="wifi", score=120)],
        ),
    )

    state, svc = _make_state(tmp_path)

    # Cannot start without a folder
    with pytest.raises(ServerStartError, match="No folder selected"):
        svc.start()

    svc.set_folder(str(media_dir))
    busy_port = find_available_port(18300, host="0.0.0.0")
    svc.update_settings({"preferred_port": busy_port})

    # Occupy busy_port to force upward port scan
    import socket

    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("0.0.0.0", busy_port))
    blocker.listen(1)
    try:
        status = svc.start()
        assert status["running"] is True
        assert status["media_port"] > busy_port
        assert status["lan_url"] == f"http://192.168.1.55:{status['media_port']}"
        assert status["lan_url_with_token"].startswith(status["lan_url"])
        assert "127.0.0.1" not in status["lan_url_with_token"]

        # Double start prevented
        with pytest.raises(ServerAlreadyRunningError, match="already running"):
            svc.start()

        # Real HTTP viewer request against running LAN server requires token, then sets cookie
        with httpx.Client(
            base_url=f"http://127.0.0.1:{status['media_port']}",
            timeout=5.0,
        ) as client:
            assert client.get("/api/library").status_code == 401
            token = state.session_manager.token
            r_redir = client.get(f"/api/library?t={token}", follow_redirects=False)
            assert r_redir.status_code == 303
            r_lib = client.get("/api/library")
            assert r_lib.status_code == 200
            lib_data = r_lib.json()
            assert lib_data["total_items"] == 1
            item_id = lib_data["items"][0]["id"]
            assert str(media_dir) not in str(lib_data)

            r_stream = client.get(f"/stream/{item_id}", headers={"Range": "bytes=0-7"})
            assert r_stream.status_code == 206
            assert r_stream.content == b"ftypmp42"

            # Admin routes must never work on the Media Viewer server
            assert client.get("/api/admin/status").status_code == 403
            assert client.post("/api/admin/stop").status_code == 403
    finally:
        blocker.close()
        stopped = svc.stop()
        assert stopped["running"] is False


def test_qr_endpoint_contains_lan_url_and_token_never_localhost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    (media_dir / "clip.mp4").write_bytes(b"1234")

    monkeypatch.setattr(
        "app.services.server_service.select_best_lan_ip",
        lambda preferred=None: (
            "192.168.50.10",
            [NetworkCandidate(ip="192.168.50.10", interface_name="Wi-Fi", kind="wifi", score=120)],
        ),
    )

    state, svc = _make_state(tmp_path)
    svc.set_folder(str(media_dir))
    svc.update_settings({"preferred_port": find_available_port(18400, host="0.0.0.0")})

    admin_app = create_admin_app(state)
    client = TestClient(admin_app, base_url="http://127.0.0.1:8079", client=("127.0.0.1", 50000))

    # Before start -> 409
    assert client.get("/api/admin/qr").status_code == 409

    try:
        r_start = client.post("/api/admin/start")
        assert r_start.status_code == 200
        status = r_start.json()
        assert status["lan_url_with_token"].startswith("http://192.168.50.10:")

        r_qr = client.get("/api/admin/qr")
        assert r_qr.status_code == 200
        assert "image/svg+xml" in r_qr.headers["content-type"]
        assert "<svg" in r_qr.text

        # Decode-free verification: verify QR payload in ServerService matches segno output
        import io

        import segno

        expected_buf = io.BytesIO()
        segno.make(status["lan_url_with_token"], error="m").save(
            expected_buf,
            kind="svg",
            scale=6,
            dark="#e5e7eb",
            light="#14161a",
            xmldecl=False,
        )
        assert r_qr.text == expected_buf.getvalue().decode("utf-8")
    finally:
        svc.stop()


def test_unified_app_blocks_admin_from_lan_client(tmp_path: Path) -> None:
    state, svc = _make_state(tmp_path)
    app = create_app(state)
    lan_client = TestClient(app, base_url="http://127.0.0.1:8080", client=("192.168.1.99", 51000))
    assert lan_client.get("/admin").status_code == 403
    assert lan_client.get("/api/admin/status").status_code == 403
    assert lan_client.post("/api/admin/pick-folder").status_code == 403
    svc.stop()
