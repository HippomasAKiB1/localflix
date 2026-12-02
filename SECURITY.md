# Security Model & Policy

## Honest Threat Model

LocalFlix is designed for **private, trusted local Wi-Fi networks** (e.g., your home router). Please understand these important boundaries:

1. **Plain HTTP on the LAN:** LocalFlix serves LAN traffic over unencrypted HTTP (browsers reject self-signed HTTPS certificates on raw LAN IPs with scary warnings or broken video playback). Anyone who can sniff traffic on your Wi-Fi network could observe media requests or capture the session token/cookie.
2. **Token Is Access Control, Not Network Encryption:** The 256-bit session token prevents casual unauthorized LAN devices from browsing your library. It is **not** a substitute for a trusted Wi-Fi network (avoid using LocalFlix on public/coffee-shop Wi-Fi). If someone on your Wi-Fi obtains the QR URL or token, they can watch until you click **Regenerate Token** or stop the server.
3. **`0.0.0.0` Binding Explained:** LocalFlix binds the viewer server to `0.0.0.0:<port>` so it listens on all **local** network interfaces (Wi-Fi, Ethernet, hotspot). It is **not** exposed to the public internet unless your router forwards ports to your laptop (LocalFlix never creates UPnP or router port-forwarding rules), and LocalFlix explicitly rejects any request whose source IP is outside loopback/RFC1918/link-local/IPv6-ULA ranges.

---

## Implemented Controls

- **Admin vs. Viewer Isolation:**
  - The Host Dashboard and all `/api/admin/*` endpoints run on a loopback-only control server (`127.0.0.1`) and additionally enforce source-IP loopback verification (`403 Forbidden` for any LAN IP).
  - Phones can never stop the server, change the shared folder, trigger the native folder picker, or alter settings.
- **Session Token & Cookie Flow:**
  - Fresh 256-bit random token per session (`secrets.token_urlsafe(32)`), compared in constant time (`hmac.compare_digest`).
  - `?t=<token>` exchanges for an `HttpOnly; SameSite=Strict; Path=/` cookie and redirects (`303`) to a clean URL with no token in the address bar or `Referer`.
  - Regenerating the token immediately invalidates all active cookies.
  - Per-IP sliding-window rate limiter blocks brute-force token attempts (`429 Too Many Requests`).
- **Path Safety & Opaque IDs:**
  - Media and subtitle files are addressed strictly by `HMAC-SHA256(install_secret, normalized_relative_path)[:24]`. Absolute host paths are never returned in viewer APIs.
  - Path resolution rejects `..`, encoded traversal sequences, absolute/drive paths, Windows Alternate Data Streams (`:`), reserved device names (`CON`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), and symlinks or directory junctions pointing outside the root folder.
- **DNS-Rebinding Defense & Headers:**
  - Validates the `Host` header against `localhost`, `127.0.0.1`, `::1`, detected LAN IPs, and optional `<mdns_name>.local`.
  - Sends `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, strict `Content-Security-Policy` (`script-src 'self'; style-src 'self'`), and no CORS headers.
- **Log Redaction:** Custom logging filters strip `?t=...`, `Cookie:`, `Set-Cookie:`, `Authorization:`, and active literal token values from all application and Uvicorn logs.
- **No Shell Execution with User Input:** Optional `ffprobe`/`ffmpeg`, `netsh`, and `tkinter` picker calls use explicit argument lists (`shell=False`).

---

## Reporting a Vulnerability

If you discover a security vulnerability in LocalFlix:

1. **Do not** open a public GitHub issue with exploit details.
2. Report it privately via GitHub Security Advisories (**Security -> Advisories -> Report a vulnerability**) on this repository, or contact the maintainer directly.
3. Include steps to reproduce, affected version, and potential impact. We aim to acknowledge reports within 72 hours and ship a fix promptly.
