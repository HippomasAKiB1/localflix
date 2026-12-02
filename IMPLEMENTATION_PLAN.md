# LocalFlix Implementation Plan

## Phase 0: Workspace Inspection & Planning
- Verify Python, OS, git, ruff, and FFmpeg availability.
- Write `ARCHITECTURE.md`, `IMPLEMENTATION_PLAN.md`, `.gitignore`, `LICENSE`, `pyproject.toml`, and `requirements.txt`.
- Commit Phase 0.

## Phase 1: Core Modules & Tests
- `app/config.py`: Pydantic settings model, persistent config in `.localflix/config.json`, per-install HMAC secret in `.localflix/secret.key`, configurable media/subtitle extension allowlists.
- `app/logging_setup.py`: Structured logging with token/cookie redaction filter (`?t=...`, `token=...`, headers).
- `app/ids.py`: Deterministic HMAC-SHA256 opaque IDs and secure path resolution/containment (blocking traversal, ADS, reserved Windows device names, symlink/junction escapes).
- `app/scanner.py`: Non-blocking directory scanner (`os.scandir` off event loop), recursive walk with junction/symlink loop & escape protection, folder tree/breadcrumbs, search, sort, pagination, stats.
- `app/network.py`: LAN IPv4 interface detection (Windows PowerShell/ipconfig + cross-platform fallback), virtual-adapter filtering, candidate ranking, private/loopback/link-local IP classification, upward port conflict scanner.
- Phase 1 pytest suite + Ruff check + commit.

## Phase 2: Streaming Engine & Tests
- `app/streaming.py`: Explicit HTTP Range parser (`a-b`, `a-`, `-n`), 200/206/304/416 responses, `HEAD`, `ETag`, `Last-Modified`, `If-Range`, `If-None-Match`, MIME map, async chunked generator (`512 KiB` chunks), graceful disconnect/removal handling.
- Phase 2 pytest suite (byte-exact ranges, seeks, suffix, clamping, 416, HEAD, If-Range, large sparse file bounded-RAM streaming, concurrent clients) + commit.

## Phase 3: Security Layer & Tests
- `app/security.py`: 256-bit session token generation, constant-time validation, `HttpOnly; SameSite=Strict` cookie issuance & clean-URL redirect, per-IP token failure rate limiting, loopback-only admin enforcement, private-LAN IP filter, `Host` header DNS-rebinding defense, strict CSP/nosniff/no-referrer headers, Uvicorn access log redaction.
- Phase 3 pytest suite (token/cookie lifecycle, regeneration invalidation, admin-vs-viewer isolation, public IP rejection, Host header validation, log redaction) + commit.

## Phase 4: API, Lifecycle, Folder Picker, QR & Dashboard
- `app/services/media_service.py`: In-memory media index, lazy metadata/ffprobe cache, optional thumbnail cache, series grouping helper.
- `app/services/server_service.py`: Lifecycle manager for the LAN Uvicorn server (start/stop, prevent double-start, port scan, IP refresh, SSE broadcaster, approximate active viewer tracker).
- `app/picker.py`: Isolated tkinter folder-picker subprocess with manual fallback.
- `app/api/routes_admin.py` & `app/api/routes_public.py` & `app/main.py`: FastAPI routers, QR code SVG/PNG endpoint (`segno`), SSE live dashboard updates, error mapping.
- `app/static/admin.html`, `css/admin.css`, `js/admin.js`: Host dashboard UI.
- Phase 4 pytest suite + commit.

## Phase 5: Mobile-First Library, Player UI & Subtitles
- `app/subtitles.py`: Sidecar `.srt`/`.vtt` discovery, encoding detection (UTF-8 BOM, UTF-8, UTF-16, CP1252/Latin-1), size limit, sanitization, SRT-to-WebVTT converter.
- `app/static/index.html`, `css/app.css`, `js/app.js`, `js/player.js`: Mobile-first dark UI, Continue Watching row, breadcrumbs, search/sort, pagination, codec compatibility badges, custom accessible video player (double-tap +/-10s, playback speed, volume/mute, fullscreen + iOS fallback, PiP, Media Session API, Wake Lock, keyboard shortcuts, localStorage resume, SRT/VTT subtitle selector).
- Phase 5 pytest suite + commit.

## Phase 6: Optional Features, Packaging & CI
- Series grouping & auto-play next episode (UI + API).
- `app/mdns.py`: Optional `zeroconf` `localflix.local` publisher with IP fallback.
- `app/ffmpeg_helper.py`: Optional `ffprobe` codec detection, lazy thumbnail generation, and opt-in remux/transcode endpoint with warnings.
- `app/watcher.py`: Optional `watchdog` auto-rescan.
- `app/tray.py`: Optional system tray integration.
- `app/firewall.py`: Opt-in Windows Defender Firewall diagnostic & UAC-prompted `netsh`/PowerShell helper.
- Allow-downloads toggle, PWA `manifest.json` + icon, minimal i18n dictionary scaffolding.
- `run.py` (auto-`.venv` safe launcher + CLI flags) and `start_localflix.bat`.
- `scripts/build_exe.py` (PyInstaller build script) and `.github/` workflows (CI + release + templates).
- Phase 6 pytest suite + commit.

## Phase 7: Full QA, Documentation & Final Report
- Full pytest + coverage run across all suites.
- Ruff lint & format check.
- Playwright browser verification (desktop & mobile viewports + screenshot capture if available).
- Write `README.md`, `SECURITY.md`, `TESTING.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `CHANGELOG.md`, `docs/VERIFICATION.md`.
- Final git status/diff check and commit.
