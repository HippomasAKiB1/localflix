# LocalFlix

[![CI](https://img.shields.io/badge/CI-Windows%20%7C%20Ubuntu-blue)](#testing)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Version](https://img.shields.io/badge/SemVer-0.1.0-informational)](CHANGELOG.md)

**LocalFlix** is a lightweight, self-hosted local-network video streaming server that turns a Windows laptop (or Linux/macOS machine) into a private streaming library for phones and tablets on the same Wi-Fi network — with **no FFmpeg required**, **no database**, **no cloud account**, and **no internet needed after installation**.

> [!IMPORTANT]
> **Disclaimer:** Use LocalFlix only with media you own or have the legal right to access and view. This project provides no media content, no DRM circumvention, and no piracy features.

> [!NOTE]
> **Project Name Check:** Several smaller/personal GitHub repositories also use variations of the name `localflix` (for example `iKevinShah/localflix`, `09satishgs/local-flix`, and `krshrimali/localflix`), though there is no single dominant flagship product or registered project under this name.

---

## Key Features

- **Chunked HTTP Range Streaming (`200` / `206` / `416` / `HEAD`)**: Streams videos in bounded 512 KiB chunks off the event loop — never reads a full video into RAM, supports instant timeline seeking, `ETag` / `If-Range` / `If-None-Match`, and handles multiple simultaneous viewers.
- **Strict Role Separation (`Admin` vs `Viewer`)**:
  - **Host Dashboard** (`127.0.0.1:8079/admin`) is bound strictly to loopback and enforced server-side (`403` from any LAN IP). Phones can never stop the server, change folders, or open the native folder picker.
  - **Viewer UI** (`0.0.0.0:8080`) accepts only private/link-local/loopback IPs, validates the `Host` header against DNS rebinding, and uses a 256-bit session token exchanged once via QR scan for an `HttpOnly; SameSite=Strict` cookie (clean URL redirect, token redacted from all logs).
- **Mobile-First Player & Library**:
  - Recursive scanning with symlink/junction escape protection, breadcrumbs, search, sort (name, size, date), pagination, series grouping, and "Continue Watching" resume (`localStorage`).
  - Custom accessible controls: play/pause, buffered timeline, double-tap `±10s`, playback speed (`0.75x–2x`), fullscreen (with iOS Safari fallback notice), Picture-in-Picture, Media Session lock-screen controls, Screen Wake Lock, and desktop keyboard shortcuts.
  - Auto-matched and manual `.srt` / `.vtt` subtitles (UTF-8 BOM, UTF-16, CP1252/Latin-1 decoding, sanitized WebVTT output).
- **Zero-FFmpeg Core + Optional Extras**: Works out of the box without FFmpeg; detects optional `ffprobe`/`ffmpeg` (lazy metadata, thumbnails, opt-in transcoding with CPU/battery warning), optional `zeroconf` (`localflix.local`), optional `watchdog` auto-rescan, optional `pystray` tray icon, PWA manifest, and an opt-in UAC-prompted Windows Firewall helper.

---

## Supported Formats & Mobile Codec Limits

LocalFlix streams original files directly by default without transcoding. Whether a file plays in your phone's browser depends on your phone's built-in media decoders:

| Extension | Typical Codecs | Android Chrome | iOS Safari | Notes |
| --- | --- | --- | --- | --- |
| `.mp4`, `.m4v` | H.264 + AAC | Plays natively | Plays natively | **Best compatibility** across all devices. |
| `.webm` | VP8/VP9 + Opus/Vorbis | Plays natively | Partial (VP9 in newer iOS) | Good on Android and desktop browsers. |
| `.mov` | H.264 + AAC | Usually plays | Plays natively | HEVC `.mov` may fail on older Android devices. |
| `.mkv` | H.264/HEVC + AAC/AC3/DTS | Inconsistent | Usually fails | Container often rejected on iOS; AC3/DTS audio usually silent or fails. |
| `.avi`, `.mpg`, `.mpeg`, `.ts`, `.3gp` | MPEG-4/MPEG-2/H.264 | Often fails | Usually fails | Legacy containers/codecs; LocalFlix warns "May not play" unless FFmpeg mode is enabled. |

> **Note on Subtitles:** External `.srt` and `.vtt` files inside your shared folder are converted and served as WebVTT. Embedded text subtitle tracks inside `.mkv`/`.webm` (`S_TEXT/UTF8`, `S_TEXT/ASS`, `S_TEXT/SSA`, `S_TEXT/WEBVTT`) are also extracted automatically without FFmpeg; other embedded text tracks (such as `.mp4` `mov_text`) are extracted when optional `ffmpeg`/`ffprobe` is installed. Bitmap subtitles (PGS/VobSub) cannot be rendered in browser `<track>` elements.

---

## Installation & Quick Start

### Prerequisites
- **Python 3.11 or newer** ([python.org](https://www.python.org/downloads/) — on Windows, check **"Add Python to PATH"**).
- No administrator privileges required.

### Launch (Recommended)
1. Clone or download this repository.
2. On Windows, double-click **`start_localflix.bat`**, or run from a terminal:

```powershell
python run.py
```

`run.py` automatically creates a local `.venv` inside the project folder, installs the pinned dependencies from `requirements.txt` inside `.venv` (never globally), and opens the Host Dashboard in your browser (`http://127.0.0.1:8079/admin`).

### CLI Flags
```text
python run.py --folder "D:\Movies" --port 8080 --no-browser
```
- `--folder PATH`: Pre-select and scan a media folder on startup.
- `--port PORT`: Preferred LAN streaming port (default `8080`; scans upward if occupied).
- `--no-browser`: Do not open the Host Dashboard automatically.
- `--host-check {on,off}`: Disable Host-header DNS-rebinding check for local dev only (prints a security warning).

---

## Selecting a Folder & Connecting Your Phone

1. In the **Host Dashboard** (`http://127.0.0.1:8079/admin`), click **Browse…** to open the native folder picker (or paste a folder path and click **Apply Path**).
2. Click **Start Server** (if not already running).
3. On your phone (connected to the **same Wi-Fi**), scan the **QR code** shown on the dashboard.
   - The QR code encodes your LAN URL and one-time session token (`http://<laptop-lan-ip>:<port>/?t=<token>`).
   - Opening it sets an `HttpOnly; SameSite=Strict` cookie and redirects immediately to `/` without the token in the URL.

---

## Troubleshooting (Phone Can't Connect / Firewall / Ports)

If your phone cannot open the address:
1. Confirm both devices are on the same Wi-Fi network.
2. Confirm LocalFlix is running.
3. Check the displayed IP belongs to the laptop's active LAN connection.
4. Check Windows Firewall permissions for Python/LocalFlix on Private networks.
5. Check client/AP isolation is not enabled on the router.
6. Disable VPN on either device.
7. Make sure the phone isn't using mobile data/Private DNS settings that interfere.

### Windows Firewall Helper
LocalFlix never modifies your firewall silently. If Windows Defender Firewall is blocking incoming LAN traffic on your Private Wi-Fi profile, the **Network & Firewall** card on the Host Dashboard displays the exact `netsh` command scoped to `profile=private` and your Python executable, and offers an **Allow Private Wi-Fi (UAC Prompt)** button that triggers a standard Windows UAC confirmation dialog.

### Port Conflicts
If port `8080` is already in use, LocalFlix automatically scans upward (`8081`, `8082`, ...) and shows the active port in the Host Dashboard and QR code.

---

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — Dual-server design, streaming, security, and Windows limitations
- [SECURITY.md](SECURITY.md) — Honest threat model, HTTP-on-LAN caveats, and vulnerability reporting
- [TESTING.md](TESTING.md) — Automated test suite, coverage, and manual verification guide
- [docs/VERIFICATION.md](docs/VERIFICATION.md) — Verification matrix (Automated vs. Manual vs. Requires human)
- [CONTRIBUTING.md](CONTRIBUTING.md) — Development setup and pull request guidelines
- [CHANGELOG.md](CHANGELOG.md) — Release history (Keep a Changelog / SemVer)
