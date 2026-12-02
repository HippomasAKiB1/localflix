# LocalFlix Architecture

## Overview

LocalFlix turns a Windows laptop (and Linux/macOS hosts) into a lightweight, self-hosted local-network video server for mobile phones and browsers on the same Wi-Fi network. It requires **no FFmpeg**, **no database**, and **no internet connection** after installation.

```
+-------------------------------------------------------------------+
|                        LocalFlix Process                          |
|                                                                   |
|  +-----------------------------+   +---------------------------+  |
|  |  Admin Control Server       |   |  LAN Media Viewer Server  |  |
|  |  127.0.0.1:<admin_port>     |   |  0.0.0.0:<media_port>     |  |
|  |  (Loopback ONLY)            |   |  (Private/Link-local/LAN) |  |
|  |                             |   |                           |  |
|  |  - Host Dashboard UI        |   |  - Token->Cookie exchange |  |
|  |  - Start/Stop LAN Server    |   |  - Mobile Library UI      |  |
|  |  - Folder Picker (tkinter)  |   |  - HTML5 Video Player     |  |
|  |  - QR Code & URLs           |   |  - Range Streaming Engine |  |
|  |  - Network Interface Picker |   |  - SRT->VTT Subtitles     |  |
|  |  - SSE Live Status Stream   |   |  - Lazy ffprobe/ffmpeg    |  |
|  +--------------+--------------+   +-------------+-------------+  |
|                 |                                |                |
|                 +---------------+----------------+                |
|                                 |                                 |
|                 +---------------v----------------+                |
|                 |       Shared AppState &        |                |
|                 |   MediaService / ServerService |                |
|                 +---------------+----------------+                |
|                                 |                                 |
|         +-----------------------+-----------------------+         |
|         |                       |                       |         |
|  +------v------+         +------v------+         +------v------+  |
|  |   Scanner   |         |  Streaming  |         |  Security   |  |
|  |  (os.scandir|         |  (Async     |         |  (HMAC IDs, |  |
|  |  off loop)  |         |  chunks)    |         |  IP/Host/   |  |
|  +-------------+         +-------------+         |  Token)     |  |
|                                                  +-------------+  |
+-------------------------------------------------------------------+
```

## Core Architectural Decisions

### 1. Dual-Server Role Separation (`Admin` vs `Viewer`)
- **Admin Control Server (`127.0.0.1:<admin_port>`)**: Always bound strictly to loopback (`127.0.0.1`, default preferred port `8079` scanning upward). Hosts the management dashboard, folder picker trigger, server start/stop controls, token regeneration, network interface selector, firewall check/helper, and Server-Sent Events (`/api/admin/events`). Because it binds only to loopback **and** enforces a loopback source-IP check in middleware, LAN clients can never reach admin controls.
- **Media Viewer Server (`0.0.0.0:<media_port>`)**: Managed dynamically by `ServerService` (default preferred port `8080`, scanning upward on conflict). Binds `0.0.0.0` (meaning all local network interfaces, **not** public internet) and rejects any non-private/non-link-local/non-loopback source IP. Exposes only viewer endpoints (`/`, `/library`, `/watch`, `/api/media/*`, `/api/subtitles/*`, `/stream/*`). Any attempt to access `/api/admin/*` from the viewer app or a non-loopback IP returns `403 Forbidden`.
- **Single-app testability**: `create_app()` can also mount both routers behind strict loopback/viewer guards so automated tests (`httpx`/`TestClient`) can verify role enforcement across simulated client IPs in one ASGI app.

### 2. Security & Identity Model
- **Session Token**: 256-bit random token (`secrets.token_urlsafe(32)`) generated per session/start, verified with `hmac.compare_digest`.
- **Cookie Exchange Flow**: Scanning the QR code opens `http://<lan_ip>:<port>/?t=<token>`. The server validates the token (with per-IP rate limiting on failures), sets an `HttpOnly; SameSite=Strict; Path=/` session cookie, and responds with `303 See Other` redirecting to `/` (no token in the URL or `Referer`). Regenerating the token updates the active session salt/token, invalidating all prior cookies immediately.
- **Stable Opaque IDs**: Every file and folder is addressed by `HMAC-SHA256(install_secret, normalized_relative_posix_path)[:24]` (URL-safe base64/hex). Absolute filesystem paths are never exposed in viewer API payloads or URLs.
- **Path Containment**: All paths are validated against `..`, absolute paths, Windows Alternate Data Streams (`:`), reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`), long path prefixes, and symlinks/junctions/reparse points escaping the root (`os.path.realpath` containment check).
- **Log Redaction**: Custom `logging` filter + sanitized Uvicorn access logging strip `?t=...` / `token=` / `Authorization` / `Cookie` values from all log records.

### 3. Chunked Range Streaming Engine
- Uses async file reading via `anyio.to_thread.run_sync` (bounded chunk reads, default `512 KiB`, never reading a full video into memory).
- Explicit HTTP `200`, `206`, `304`, and `416` handling:
  - Supports `bytes=a-b`, `bytes=a-`, and `bytes=-n` (suffix), clamping `b` to `file_size - 1`.
  - Unsatisfiable or malformed `Range` headers return `416 Range Not Satisfiable` with `Content-Range: bytes */<size>`.
  - Multi-range requests (`bytes=0-10,20-30`) are explicitly treated as unsupported/416 (standard video players only request single byte ranges; documented in API/README).
  - Supports `HEAD`, `ETag` (weak/strong derived from size + mtime_ns + opaque ID), `Last-Modified`, `If-Range`, and `If-None-Match`.
  - Handles mid-stream file deletion, permission errors, and client disconnects quietly without crashing the worker.

### 4. Network Detection & Windows Limitations
- **Interface Detection**: Uses `ipaddress`, PowerShell/WMIC or `netifaces`/socket/routing inspection (pure stdlib + OS utilities) to rank active IPv4 interfaces:
  - Prefers physical Wi-Fi / Ethernet adapters with a default gateway.
  - Penalizes/filters loopback (`127.0.0.0/8`), APIPA (`169.254.0.0/16`), and known virtual adapters (`WSL`, `Hyper-V`, `vEthernet`, `Docker`, `VMware`, `VirtualBox`, `Tailscale`, `WireGuard`, `VPN`, `Loopback`).
  - Supports mobile hotspot interfaces and multi-candidate selection in the Admin UI.
  - Falls back to UDP connect probe (`8.8.8.8:80`, no packet sent) or hostname resolution when adapter enumeration fails.
- **Windows / Network Limitations**:
  - **Windows Defender Firewall**: Unprivileged apps cannot silently open firewall ports. LocalFlix detects private-profile listening status and offers an explicit opt-in helper that displays the exact `netsh` / PowerShell command and requests UAC elevation only when the user clicks "Allow in Firewall".
  - **Unencrypted HTTP**: Traffic on the Wi-Fi LAN uses plain HTTP (self-signed HTTPS causes browser/mobile trust warnings for raw LAN IPs). Documented clearly in `SECURITY.md`.
  - **Browser Codec Support**: Mobile browsers (especially iOS Safari and Android Chrome) do not natively decode all MKV/AVI/AC3/DTS/HEVC streams. Without FFmpeg, LocalFlix warns users clearly; with optional FFmpeg enabled, it can remux/transcode on demand.
  - **tkinter Threading**: On Windows, `tkinter` folder dialogs must not block the Uvicorn asyncio event loop. LocalFlix runs the native picker in an isolated short-lived subprocess (`python -m app.picker`) with a clean timeout and a manual path-entry fallback for headless environments.
