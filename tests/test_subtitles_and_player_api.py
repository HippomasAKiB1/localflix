"""Tests for SRT->VTT subtitle conversion, sanitization, viewer library API, and series."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import ConfigStore
from app.main import create_app
from app.services.server_service import LocalFlixState
from app.subtitles import SubtitleError, load_subtitle_as_vtt, srt_to_webvtt


def test_srt_to_vtt_encodings_and_sanitization(tmp_path: Path) -> None:
    raw_srt = (
        "1\r\n"
        "00:00:01,500 --> 00:00:04,250\r\n"
        "<b>Hello</b> <script>alert(1)</script>café\r\n\r\n"
        "2\r\n"
        "00:00:05,000 --> 00:00:07,000\r\n"
        "<i>Line two</i> <img src=x onerror=alert(2)>\r\n"
    )

    # UTF-8 BOM
    p_utf8 = tmp_path / "bom.srt"
    p_utf8.write_bytes(b"\xef\xbb\xbf" + raw_srt.encode("utf-8"))
    vtt1 = load_subtitle_as_vtt(p_utf8)
    assert vtt1.startswith("WEBVTT\n\n")
    assert "00:00:01.500 --> 00:00:04.250" in vtt1
    assert "<b>Hello</b>" in vtt1
    assert "<script>" not in vtt1
    assert "<img" not in vtt1
    assert "café" in vtt1

    # UTF-16 LE with BOM
    p_u16 = tmp_path / "u16.srt"
    p_u16.write_bytes(raw_srt.encode("utf-16"))
    vtt2 = load_subtitle_as_vtt(p_u16)
    assert "00:00:01.500 --> 00:00:04.250" in vtt2

    # CP1252 legacy encoding (curly apostrophe / café)
    p_cp = tmp_path / "legacy.srt"
    legacy_srt = "1\n00:00:00,100 --> 00:00:02,000\nCafé — it\u2019s working\n"
    p_cp.write_bytes(legacy_srt.encode("cp1252"))
    vtt3 = load_subtitle_as_vtt(p_cp)
    assert "Café" in vtt3
    assert "it\u2019s working" in vtt3

    # Malformed SRT returns safe empty WebVTT without crashing
    assert srt_to_webvtt("not a valid subtitle file at all") == "WEBVTT\n\n"

    # Oversized subtitle rejected
    p_big = tmp_path / "big.srt"
    p_big.write_bytes(b"a" * 2048)
    try:
        load_subtitle_as_vtt(p_big, max_bytes=1024)
        raise AssertionError("Expected SubtitleError for oversized file")
    except SubtitleError:
        pass


def test_viewer_library_series_subtitles_and_downloads(tmp_path: Path) -> None:
    media = tmp_path / "videos"
    show_dir = media / "Cosmos"
    show_dir.mkdir(parents=True)
    (show_dir / "Cosmos.S01E01.mp4").write_bytes(b"ep1" * 100)
    (show_dir / "Cosmos.S01E02.mkv").write_bytes(b"ep2" * 200)
    (show_dir / "Cosmos.S01E01.en.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nWelcome\n",
        encoding="utf-8",
    )

    state = LocalFlixState(config_store=ConfigStore(tmp_path / "data"))
    state.config = state.config.model_copy(
        update={"media_root": str(media), "allow_downloads": False}
    )
    state.media_service.update_config(state.config)
    state.media_service.rescan_sync()
    state.host_validator.update(lan_ips={"192.168.1.50"})

    app = create_app(state)
    client = TestClient(
        app,
        base_url="http://192.168.1.50:8080",
        client=("192.168.1.120", 52000),
    )

    # Authenticate
    token = state.session_manager.token
    assert client.get(f"/?t={token}", follow_redirects=False).status_code == 303

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "LocalFlix" in r_home.text

    # Root listing shows Cosmos folder
    r_root = client.get("/api/library")
    assert r_root.status_code == 200
    root_data = r_root.json()
    assert len(root_data["folders"]) == 1
    cosmos_id = root_data["folders"][0]["id"]

    # Drill down + search + sort
    r_sub = client.get(f"/api/library?folder_id={cosmos_id}&sort=size&order=desc")
    items = r_sub.json()["items"]
    assert len(items) == 2
    assert items[0]["name"] == "Cosmos.S01E02.mkv"
    assert items[0]["compatibility"]["status"] == "may_not_play"

    ep1 = items[1]
    assert ep1["name"] == "Cosmos.S01E01.mp4"
    assert len(ep1["subtitles"]) == 1
    sub_id = ep1["subtitles"][0]["id"]

    # Series endpoint
    r_series = client.get("/api/series")
    assert r_series.status_code == 200
    assert len(r_series.json()["series"]) == 1
    assert r_series.json()["series"][0]["episode_count"] == 2

    # Detail includes next episode
    r_detail = client.get(f"/api/media/{ep1['id']}")
    assert r_detail.status_code == 200
    assert r_detail.json()["adjacent"]["next"]["id"] == items[0]["id"]

    # Subtitle endpoint serves text/vtt
    r_vtt = client.get(f"/api/subtitles/{sub_id}")
    assert r_vtt.status_code == 200
    assert "text/vtt" in r_vtt.headers["content-type"]
    assert "WEBVTT" in r_vtt.text
    assert "00:00:00.000 --> 00:00:02.000" in r_vtt.text

    # Download toggle off -> no Content-Disposition: attachment
    r_dl_off = client.head(f"/stream/{ep1['id']}?download=1")
    assert "content-disposition" not in r_dl_off.headers

    # Download toggle on -> Content-Disposition: attachment
    state.config = state.config.model_copy(update={"allow_downloads": True})
    r_dl_on = client.head(f"/stream/{ep1['id']}?download=1")
    assert "attachment" in r_dl_on.headers.get("content-disposition", "")
