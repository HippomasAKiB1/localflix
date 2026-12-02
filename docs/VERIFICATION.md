# LocalFlix Verification Matrix

This report records every verification item honestly, distinguishing between **Automated** checks run in this repository, **Manual-by-agent** live local checks, and **Requires human** checks (physical Wi-Fi/phone/GUI verification).

## Verification Table

| Item | Method | Category | Result |
| --- | --- | --- | --- |
| Config persistence & HMAC install secret | `tests/test_config.py` | Automated | **PASS** (4/4) |
| Opaque HMAC IDs, traversal, ADS, reserved names, symlink/junction escapes | `tests/test_ids_security.py` | Automated | **PASS** (20/20) |
| Token & cookie redaction in logs | `tests/test_logging.py` | Automated | **PASS** (2/2) |
| LAN adapter detection, virtual/APIPA filtering, IP range guard, port scan | `tests/test_network.py`, `tests/test_api_and_scale.py` | Automated | **PASS** (5/5) |
| Recursive scanner, Unicode paths, non-video filtering, escape skipping | `tests/test_scanner.py` | Automated | **PASS** (3/3) |
| HTTP Range (`0-1023`, seek, open-ended, suffix, clamp, `416`, `HEAD`, `If-Range`, `304`, `Content-Type`) | `tests/test_streaming.py` | Automated | **PASS** (3/3) |
| 64 MiB sparse-file chunked streaming with bounded RAM (`tracemalloc`) & 6 concurrent clients (SHA-256) | `tests/test_streaming.py` | Automated | **PASS** (1/1) |
| Token/cookie exchange, browser HTML handoff, regeneration invalidation, rate limit (`429`), public IP block, `Host` header check, admin-vs-viewer isolation | `tests/test_security.py`, `tests/test_server_and_admin.py` | Automated | **PASS** (7/7) |
| Server start/stop lifecycle, double-start prevention, upward port scan, QR SVG payload, admin routes | `tests/test_server_and_admin.py`, `tests/test_api_and_scale.py` | Automated | **PASS** (3/3) |
| SRT/VTT decoding (UTF-8 BOM, UTF-16 LE, CP1252), XSS sanitization, 10,500-item pagination/search, series & downloads toggle | `tests/test_subtitles_and_player_api.py`, `tests/test_api_and_scale.py` | Automated | **PASS** (4/4) |
| Pure-Python MKV EBML embedded subtitle extraction (`S_TEXT/UTF8`, `S_TEXT/ASS`) & AC-3 audio probing | `tests/test_embedded_subtitles.py` | Automated | **PASS** (2/2) |
| CLI flags, firewall `netsh` command scoping, compatibility classifier, transcode off-by-default | `tests/test_extras_and_cli.py` | Automated | **PASS** (5/5) |
| Ruff static lint & security rules across `app/`, `tests/`, `run.py`, `scripts/` | `ruff check app tests run.py scripts` | Automated | **PASS** (0 errors) |
| Live `python run.py` launch, `.venv` auto-reexec, live Admin/QR/Viewer HTTP exchange | `python run.py --help` & `httpx` against live `:8079`/`:18080` | Manual-by-agent | **PASS** |
| Browser automation screenshots (desktop & mobile viewports) | Chrome DevTools / Playwright | Requires human | **NOT VERIFIED** (Playwright not installed; Chrome remote debugging port not active on host) |
| Native `tkinter` folder picker dialog interaction | Windows GUI dialog | Requires human | **NOT VERIFIED** (GUI dialog requires interactive desktop confirmation) |
| Real phone playback on same Wi-Fi (Android Chrome / iOS Safari), QR camera scan, Windows Firewall UAC prompt | Physical phone + Windows laptop on Wi-Fi | Requires human | **NOT VERIFIED** (no physical phone/LAN device attached to agent) |

---

## Human Maintainer Manual Checklist

Before tagging a public release, verify the following on a real Windows 11 laptop + phone on the same Wi-Fi:

1. **Launcher & Folder Picker:** Double-click `start_localflix.bat` -> confirm Host Dashboard opens at `http://127.0.0.1:8079/admin`, click **Browse…**, select a real video folder, and confirm video count updates.
2. **Phone QR & Clean Cookie Redirect:** Scan the QR code with Android Chrome and/or iOS Safari -> confirm the phone loads the library without `?t=` remaining in the URL.
3. **Real Video Playback & Subtitles:** Play an `.mp4` (H.264/AAC) video with a matching `.srt` file; test timeline scrubbing, double-tap `±10s`, fullscreen (and iOS native fullscreen behavior), lock-screen Media Session controls, and resume after closing/reopening the tab.
4. **Role Isolation:** From the phone, browse to `http://<laptop-ip>:<port>/admin` or `/api/admin/status` -> confirm HTTP `403` is returned.
5. **Windows Firewall Helper (if needed):** If the phone times out on Private Wi-Fi, click **Allow Private Wi-Fi (UAC Prompt)**, approve the UAC prompt, and verify the phone connects immediately afterward.
