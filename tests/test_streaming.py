"""Tests for HTTP Range streaming engine, real HTTP transport, sparse files, and concurrency."""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
import tracemalloc
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request

from app.network import find_available_port
from app.streaming import (
    RangeParseError,
    build_media_response,
    content_type_for_extension,
    parse_single_byte_range,
)


def _make_streaming_app(media_dir: Path, chunk_size: int = 64 * 1024) -> FastAPI:
    app = FastAPI()

    @app.api_route("/stream/{filename}", methods=["GET", "HEAD"])
    async def stream_ep(request: Request, filename: str):  # type: ignore[no-untyped-def]
        return build_media_response(
            request=request,
            file_path=media_dir / filename,
            opaque_id=f"id-{filename}",
            display_name=filename,
            chunk_size=chunk_size,
        )

    return app


def test_parse_single_byte_range_cases() -> None:
    r = parse_single_byte_range("bytes=0-1023", 5000)
    assert r is not None and (r.start, r.end, r.length) == (0, 1023, 1024)

    r_open = parse_single_byte_range("bytes=100-", 5000)
    assert r_open is not None and (r_open.start, r_open.end, r_open.length) == (100, 4999, 4900)

    r_suffix = parse_single_byte_range("bytes=-250", 5000)
    assert r_suffix is not None and (r_suffix.start, r_suffix.end, r_suffix.length) == (
        4750,
        4999,
        250,
    )

    r_clamp = parse_single_byte_range("bytes=4900-999999", 5000)
    assert r_clamp is not None and (r_clamp.start, r_clamp.end, r_clamp.length) == (4900, 4999, 100)

    assert parse_single_byte_range("items=0-10", 5000) is None

    for bad in ("bytes=5000-5010", "bytes=200-100", "bytes=0-10,20-30", "bytes=-0", "bytes=abc"):
        with pytest.raises(RangeParseError):
            parse_single_byte_range(bad, 5000)


def test_content_types() -> None:
    assert content_type_for_extension(".mp4") == "video/mp4"
    assert content_type_for_extension(".webm") == "video/webm"
    assert content_type_for_extension(".mkv") == "video/x-matroska"
    assert content_type_for_extension(".ts") == "video/mp2t"


def test_real_http_streaming_ranges_head_and_if_range(tmp_path: Path) -> None:
    payload = bytes((i * 31) % 256 for i in range(4096))
    (tmp_path / "sample.mp4").write_bytes(payload)
    (tmp_path / "clip.mkv").write_bytes(b"matroska-test")

    app = _make_streaming_app(tmp_path, chunk_size=512)
    port = find_available_port(18080, host="127.0.0.1")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    try:
        # Wait for server ready
        for _ in range(50):
            try:
                r = httpx.head(f"{base}/stream/sample.mp4", timeout=1.0)
                if r.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)

        with httpx.Client(base_url=base, timeout=5.0) as client:
            # HEAD
            h = client.head("/stream/sample.mp4")
            assert h.status_code == 200
            assert h.headers["accept-ranges"] == "bytes"
            assert h.headers["content-length"] == "4096"
            assert h.headers["content-type"] == "video/mp4"
            assert h.content == b""
            etag = h.headers["etag"]

            # 0-1023
            r1 = client.get("/stream/sample.mp4", headers={"Range": "bytes=0-1023"})
            assert r1.status_code == 206
            assert r1.headers["content-range"] == "bytes 0-1023/4096"
            assert r1.headers["content-length"] == "1024"
            assert r1.content == payload[:1024]

            # Nonzero seek
            r2 = client.get("/stream/sample.mp4", headers={"Range": "bytes=1500-2499"})
            assert r2.status_code == 206
            assert r2.headers["content-range"] == "bytes 1500-2499/4096"
            assert r2.content == payload[1500:2500]

            # Open-ended
            r3 = client.get("/stream/sample.mp4", headers={"Range": "bytes=3500-"})
            assert r3.status_code == 206
            assert r3.content == payload[3500:]

            # Suffix
            r4 = client.get("/stream/sample.mp4", headers={"Range": "bytes=-500"})
            assert r4.status_code == 206
            assert r4.content == payload[-500:]

            # Beyond-EOF clamp
            r5 = client.get("/stream/sample.mp4", headers={"Range": "bytes=4000-99999"})
            assert r5.status_code == 206
            assert r5.headers["content-range"] == "bytes 4000-4095/4096"
            assert r5.content == payload[4000:]

            # 416 cases
            r416 = client.get("/stream/sample.mp4", headers={"Range": "bytes=9999-10050"})
            assert r416.status_code == 416
            assert r416.headers["content-range"] == "bytes */4096"

            r_multi = client.get("/stream/sample.mp4", headers={"Range": "bytes=0-10,20-30"})
            assert r_multi.status_code == 416

            # If-Range matching -> 206; mismatching -> 200 full
            r_ifr_ok = client.get(
                "/stream/sample.mp4",
                headers={"Range": "bytes=0-99", "If-Range": etag},
            )
            assert r_ifr_ok.status_code == 206
            assert len(r_ifr_ok.content) == 100

            r_ifr_miss = client.get(
                "/stream/sample.mp4",
                headers={"Range": "bytes=0-99", "If-Range": '"stale-etag"'},
            )
            assert r_ifr_miss.status_code == 200
            assert len(r_ifr_miss.content) == 4096

            # If-None-Match -> 304
            r_304 = client.get("/stream/sample.mp4", headers={"If-None-Match": etag})
            assert r_304.status_code == 304

            # MKV Content-Type
            r_mkv = client.head("/stream/clip.mkv")
            assert r_mkv.headers["content-type"] == "video/x-matroska"

            # Missing file -> 404
            r_404 = client.get("/stream/missing.mp4")
            assert r_404.status_code == 404
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.mark.slow
def test_large_sparse_file_bounded_memory_and_concurrent_clients(tmp_path: Path) -> None:
    # Create a 64 MiB sparse-like file quickly without holding it in RAM
    large_path = tmp_path / "large.mp4"
    total_size = 64 * 1024 * 1024
    with open(large_path, "wb") as fh:
        fh.seek(total_size - 16)
        fh.write(b"END_OF_SPARSE_OK")

    # Also create a 1 MiB deterministic file for concurrent byte-for-byte checks
    multi_data = bytes((i * 17 + 3) % 256 for i in range(1024 * 1024))
    (tmp_path / "concurrent.mp4").write_bytes(multi_data)
    expected_sha = hashlib.sha256(multi_data).hexdigest()

    app = _make_streaming_app(tmp_path, chunk_size=256 * 1024)
    port = find_available_port(18180, host="127.0.0.1")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    try:
        for _ in range(50):
            try:
                if httpx.head(f"{base}/stream/large.mp4", timeout=1.0).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)

        tracemalloc.start()
        try:
            with httpx.Client(base_url=base, timeout=15.0) as client, client.stream(
                "GET", "/stream/large.mp4"
            ) as resp:
                assert resp.status_code == 200
                received = 0
                tail = b""
                for chunk in resp.iter_bytes(chunk_size=256 * 1024):
                    received += len(chunk)
                    tail = (tail + chunk)[-16:]
                assert received == total_size
                assert tail == b"END_OF_SPARSE_OK"
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        # Peak traced allocation on client+server should remain well below the 64 MiB file size
        assert peak < 24 * 1024 * 1024

        async def fetch_and_verify(client: httpx.AsyncClient, idx: int) -> None:
            resp = await client.get("/stream/concurrent.mp4")
            assert resp.status_code == 200
            assert hashlib.sha256(resp.content).hexdigest() == expected_sha
            # Also verify a random range per client
            start = idx * 4096
            end = start + 8191
            r_part = await client.get(
                "/stream/concurrent.mp4",
                headers={"Range": f"bytes={start}-{end}"},
            )
            assert r_part.status_code == 206
            assert r_part.content == multi_data[start : end + 1]

        async def run_concurrent() -> None:
            async with httpx.AsyncClient(base_url=base, timeout=15.0) as aclient:
                await asyncio.gather(*(fetch_and_verify(aclient, i) for i in range(6)))

        asyncio.run(run_concurrent())
    finally:
        server.should_exit = True
        thread.join(timeout=5)
