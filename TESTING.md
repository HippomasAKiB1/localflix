# Testing Guide

## Running the Automated Suite

Using the local `.venv` (created automatically by `python run.py` or manually):

```powershell
# Windows
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest --cov=app --cov-report=term-missing -v
.\.venv\Scripts\python.exe -m ruff check app tests run.py scripts
```

```bash
# Linux / macOS
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest --cov=app --cov-report=term-missing -v
ruff check app tests run.py scripts
```

## Test Coverage Overview

| Test File | What It Verifies |
| --- | --- |
| `tests/test_config.py` | Config persistence, corrupt JSON fallback, extension normalization, install secret creation. |
| `tests/test_ids_security.py` | Deterministic HMAC opaque IDs, Unicode/space paths, traversal/ADS/reserved-name rejection, symlink/junction escape rejection. |
| `tests/test_logging.py` | Query token, cookie, and active-secret redaction in logs. |
| `tests/test_network.py` | IPv4/IPv6 private/public/loopback classification, Windows `ipconfig` adapter ranking, fallback probe, port conflict scanning. |
| `tests/test_scanner.py` | Recursive `os.scandir`, non-video filtering, sidecar subtitle matching, escaping link skipping, invalid folder error. |
| `tests/test_streaming.py` | Single-range parsing (`a-b`, `a-`, `-n`, clamping, 416, multi-range), `HEAD`, `ETag`, `If-Range`, `If-None-Match`, `Content-Type`, real HTTP server streaming a 64 MiB sparse file with `tracemalloc` bounded RAM, 6 concurrent clients verified by SHA-256. |
| `tests/test_security.py` | 256-bit token exchange -> `HttpOnly; SameSite=Strict` cookie + 303 redirect, token regeneration invalidation, admin-vs-viewer loopback enforcement, public IP rejection, Host header DNS-rebinding check, rate limiting (`429`). |
| `tests/test_server_and_admin.py` | `ServerService` start/stop/double-start guard, upward port scan, QR SVG payload verification (LAN URL + token, never localhost), unified app LAN admin block. |
| `tests/test_subtitles_and_player_api.py` | SRT->VTT conversion (UTF-8 BOM, UTF-16 LE, CP1252, malformed, oversized), script/HTML sanitization, library folders/sort/series/adjacent episodes, download toggle. |
| `tests/test_extras_and_cli.py` | CLI flags (`--folder`, `--port`, `--no-browser`, `--host-check`), firewall `netsh` command scoping, codec compatibility classifier, disabled-by-default transcode (`403`), tray fallback. |
| `tests/test_api_and_scale.py` | Linux `ip -j addr` parser, admin routes, VTT sanitization, 10,500-item library pagination and search. |
