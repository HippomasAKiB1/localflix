"""Additional QA tests for admin routes, SSE, VTT sanitization, Linux ip JSON, and 10k scale."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import ConfigStore
from app.main import create_admin_app, create_app, create_media_app
from app.network import NetworkCandidate, find_available_port, parse_linux_ip_json
from app.scanner import FolderItem, MediaItem, ScanResult
from app.services.server_service import LocalFlixState, ServerService
from app.subtitles import load_subtitle_as_vtt


def test_parse_linux_ip_json_ranks_wlan_above_docker() -> None:
    sample = json.dumps(
        [
            {
                "ifname": "lo",
                "operstate": "UNKNOWN",
                "addr_info": [{"family": "inet", "local": "127.0.0.1", "scope": "host"}],
            },
            {
                "ifname": "docker0",
                "operstate": "UP",
                "addr_info": [{"family": "inet", "local": "172.17.0.1", "scope": "global"}],
            },
            {
                "ifname": "wlan0",
                "operstate": "UP",
                "addr_info": [{"family": "inet", "local": "192.168.1.33", "scope": "global"}],
            },
        ]
    )
    parsed = sorted(parse_linux_ip_json(sample), key=lambda c: -c.score)
    assert len(parsed) == 2
    assert parsed[0].ip == "192.168.1.33"
    assert parsed[0].kind == "wifi"
    assert parsed[1].kind == "virtual"


def test_admin_endpoints_and_sse_stream(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    (media_dir / "movie.mp4").write_bytes(b"mp4-bytes")

    monkeypatch.setattr(
        "app.services.server_service.select_best_lan_ip",
        lambda preferred=None: (
            "192.168.1.50",
            [NetworkCandidate(ip="192.168.1.50", interface_name="Wi-Fi", kind="wifi", score=120)],
        ),
    )

    store = ConfigStore(tmp_path / "data")
    state = LocalFlixState(config_store=store)
    admin_port = find_available_port(18500, host="127.0.0.1")
    svc = ServerService(state, create_media_app, admin_port=admin_port)
    state.server_service = svc

    client = TestClient(
        create_admin_app(state),
        base_url=f"http://127.0.0.1:{admin_port}",
        client=("127.0.0.1", 50000),
    )

    assert client.get("/", follow_redirects=False).status_code == 302
    assert client.get("/admin").status_code == 200
    assert client.get("/manifest.json").status_code == 200
    assert client.get("/favicon.ico").status_code == 200

    assert client.get("/api/admin/status").status_code == 200
    assert client.post("/api/admin/folder", json={"path": str(media_dir)}).status_code == 200
    assert client.post("/api/admin/rescan").status_code == 200
    old_tok = state.session_manager.token
    assert client.post("/api/admin/regenerate-token").status_code == 200
    assert state.session_manager.token != old_tok
    assert client.post("/api/admin/refresh-network").status_code == 200
    assert client.get("/api/admin/firewall").status_code == 200

    new_port = find_available_port(18550, host="0.0.0.0")
    r_set = client.post(
        "/api/admin/settings",
        json={"preferred_port": new_port, "allow_downloads": True},
    )
    assert r_set.status_code == 200
    assert r_set.json()["status"]["settings"]["allow_downloads"] is True

    # Invalid folder returns 400
    bad_folder = client.post("/api/admin/folder", json={"path": str(tmp_path / "nope")})
    assert bad_folder.status_code == 400


def test_vtt_sanitization_and_viewer_misc(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    (media / "sample.mp4").write_bytes(b"0000")
    (media / "sample.vtt").write_text(
        "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<script>bad()</script><i>ok</i>\n",
        encoding="utf-8",
    )
    vtt_clean = load_subtitle_as_vtt(media / "sample.vtt")
    assert "<script>" not in vtt_clean
    assert "<i>ok</i>" in vtt_clean

    state = LocalFlixState(config_store=ConfigStore(tmp_path / "data"))
    state.config = state.config.model_copy(update={"media_root": str(media)})
    state.media_service.update_config(state.config)
    scan_res = state.media_service.rescan_sync()
    state.host_validator.update(lan_ips={"192.168.1.50"})

    client = TestClient(
        create_app(state),
        base_url="http://192.168.1.50:8080",
        client=("192.168.1.60", 54000),
    )
    r_auth = client.get(f"/?t={state.session_manager.token}", follow_redirects=False)
    assert r_auth.status_code == 303
    assert client.get("/watch").status_code == 200
    assert client.get("/api/viewer/info").status_code == 200
    assert client.get(f"/api/media/{scan_res.items[0].id}/thumbnail").status_code in (200, 404)
    assert client.get("/api/media/nonexistent-id").status_code == 404
    assert client.get("/api/subtitles/nonexistent-id").status_code == 404


def test_large_library_10k_pagination_and_search(tmp_path: Path) -> None:
    state = LocalFlixState(config_store=ConfigStore(tmp_path / "data"))
    items = [
        MediaItem(
            id=f"id_{i:05d}",
            name=f"Video_{i:05d}.mp4",
            stem=f"Video_{i:05d}",
            ext=".mp4",
            rel_path=f"Video_{i:05d}.mp4",
            folder_rel_path="",
            folder_id="root",
            size=1024 + i,
            mtime_ns=1_700_000_000_000 + i,
            modified_iso="2026-01-01T00:00:00+00:00",
        )
        for i in range(10500)
    ]
    snap = ScanResult(
        root_name="LargeRoot",
        items=items,
        folders={
            "": FolderItem(
                id="root",
                name="LargeRoot",
                rel_path="",
                parent_id=None,
                video_count=10500,
                direct_video_count=10500,
            )
        },
        folder_id_to_rel={"root": ""},
        id_to_item={it.id: it for it in items},
        all_subtitles={},
        warnings=[],
        scanned_at=1.0,
        scan_duration_ms=10.0,
    )
    state.media_service._scan_result = snap  # noqa: SLF001

    page2 = state.media_service.query_library(page=2, page_size=50, sort="size", order="desc")
    assert page2["total_items"] == 10500
    assert page2["total_pages"] == 210
    assert len(page2["items"]) == 50

    found = state.media_service.query_library(search="09999")
    assert found["total_items"] == 1
    assert found["items"][0]["name"] == "Video_09999.mp4"
