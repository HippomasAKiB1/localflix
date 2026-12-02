"""Tests for pure-Python MKV EBML embedded subtitle discovery and extraction."""

from __future__ import annotations

import struct
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import ConfigStore
from app.main import create_app
from app.mkv_subtitles import extract_mkv_subtitle_vtt, probe_mkv_info, probe_mkv_subtitles
from app.services.server_service import LocalFlixState


def _encode_vint_size(n: int) -> bytes:
    if n < 0x7F:
        return bytes([0x80 | n])
    if n < 0x3FFF:
        return struct.pack(">H", 0x4000 | n)
    return struct.pack(">I", 0x20000000 | n)


def _ebml_elem(elem_id: int, payload: bytes) -> bytes:
    if elem_id <= 0xFF:
        id_bytes = bytes([elem_id])
    elif elem_id <= 0xFFFF:
        id_bytes = struct.pack(">H", elem_id)
    elif elem_id <= 0xFFFFFF:
        id_bytes = struct.pack(">I", elem_id)[1:]
    else:
        id_bytes = struct.pack(">I", elem_id)
    return id_bytes + _encode_vint_size(len(payload)) + payload


def _build_minimal_mkv(
    sub_codec: str,
    cue_payload: bytes,
    audio_codec: str = "A_AAC",
) -> bytes:
    ebml_header = _ebml_elem(0x1A45DFA3, _ebml_elem(0x4282, b"matroska"))
    info = _ebml_elem(0x1549A966, _ebml_elem(0x2AD7B1, struct.pack(">I", 1_000_000)))

    video_track = _ebml_elem(
        0xAE,
        _ebml_elem(0xD7, b"\x01")
        + _ebml_elem(0x83, b"\x01")
        + _ebml_elem(0x86, b"V_MPEG4/ISO/AVC"),
    )
    audio_track = _ebml_elem(
        0xAE,
        _ebml_elem(0xD7, b"\x03")
        + _ebml_elem(0x83, b"\x02")
        + _ebml_elem(0x86, audio_codec.encode("utf-8")),
    )
    sub_track = _ebml_elem(
        0xAE,
        _ebml_elem(0xD7, b"\x02")
        + _ebml_elem(0x83, b"\x11")
        + _ebml_elem(0x86, sub_codec.encode("utf-8"))
        + _ebml_elem(0x22B59C, b"eng")
        + _ebml_elem(0x536E, b"English"),
    )
    tracks = _ebml_elem(0x1654AE6B, video_track + audio_track + sub_track)

    # Video block (track 1, timecode 0) + Subtitle BlockGroup (track 2, timecode 500ms, dur 2000ms)
    video_simple_block = _ebml_elem(0xA3, b"\x81\x00\x00\x80" + b"\xde\xad\xbe\xef" * 10)
    sub_block_bytes = b"\x82" + struct.pack(">h", 500) + b"\x00" + cue_payload
    sub_block_group = _ebml_elem(
        0xA0,
        _ebml_elem(0xA1, sub_block_bytes) + _ebml_elem(0x9B, struct.pack(">H", 2000)),
    )
    cluster = _ebml_elem(
        0x1F43B675,
        _ebml_elem(0xE7, struct.pack(">H", 1000)) + video_simple_block + sub_block_group,
    )

    segment = _ebml_elem(0x18538067, info + tracks + cluster)
    return ebml_header + segment


def test_probe_and_extract_mkv_utf8_and_ass(tmp_path: Path) -> None:
    mkv_utf8 = tmp_path / "movie_utf8.mkv"
    mkv_utf8.write_bytes(_build_minimal_mkv("S_TEXT/UTF8", b"Hello <b>World</b>!"))

    tracks = probe_mkv_subtitles(mkv_utf8)
    assert len(tracks) == 1
    assert tracks[0].language == "eng"
    assert tracks[0].title == "English"
    assert tracks[0].supported is True

    vtt = extract_mkv_subtitle_vtt(mkv_utf8, 0)
    assert vtt is not None
    assert "WEBVTT" in vtt
    assert "00:00:01.500 --> 00:00:03.500" in vtt
    assert "Hello <b>World</b>!" in vtt

    # ASS formatted embedded track
    mkv_ass = tmp_path / "movie_ass.mkv"
    ass_line = b"1,0,Default,,0,0,0,,{\\i1}Line 1\\NLine 2"
    mkv_ass.write_bytes(_build_minimal_mkv("S_TEXT/ASS", ass_line))

    vtt_ass = extract_mkv_subtitle_vtt(mkv_ass, 0)
    assert vtt_ass is not None
    assert "Line 1\nLine 2" in vtt_ass
    assert "{\\i1}" not in vtt_ass


def test_api_exposes_and_serves_embedded_mkv_subtitles(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    (media / "Show.S01E01.mkv").write_bytes(
        _build_minimal_mkv("S_TEXT/UTF8", b"Embedded line!", audio_codec="A_AC3")
    )

    info = probe_mkv_info(media / "Show.S01E01.mkv")
    assert info.video_codec == "h264"
    assert info.audio_codec == "ac3"

    state = LocalFlixState(config_store=ConfigStore(tmp_path / "data"))
    state.config = state.config.model_copy(update={"media_root": str(media)})
    state.media_service.update_config(state.config)
    scan_res = state.media_service.rescan_sync()
    state.host_validator.update(lan_ips={"192.168.1.50"})
    item_id = scan_res.items[0].id

    client = TestClient(
        create_app(state),
        base_url="http://192.168.1.50:8080",
        client=("192.168.1.25", 51000),
    )
    r_auth = client.get(f"/?t={state.session_manager.token}", follow_redirects=False)
    assert r_auth.status_code == 303

    r_detail = client.get(f"/api/media/{item_id}")
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["codec_info"]["audio_codec"] == "ac3"
    assert detail["compatibility"]["status"] == "needs_conversion"
    assert len(detail["embedded_subtitles"]) == 1
    emb = detail["embedded_subtitles"][0]
    assert emb["supported"] is True
    assert "English" in emb["label"]

    r_vtt = client.get(emb["url"])
    assert r_vtt.status_code == 200
    assert "text/vtt" in r_vtt.headers["content-type"]
    assert "Embedded line!" in r_vtt.text
