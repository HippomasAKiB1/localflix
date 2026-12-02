# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-03

### Added
- Dual-server architecture: loopback-only Host Dashboard (`127.0.0.1`) and LAN Media Viewer (`0.0.0.0`) with strict server-side role isolation.
- Chunked async HTTP Range streaming engine (`200`, `206`, `304`, `416`, `HEAD`, `ETag`, `If-Range`, `If-None-Match`).
- Security layer: 256-bit session token -> `HttpOnly; SameSite=Strict` cookie exchange, per-IP rate limiting, private-IP enforcement, `Host` header DNS-rebinding defense, strict CSP (`script-src 'self'`), and log token redaction.
- Deterministic HMAC-SHA256 opaque IDs and strict path traversal / ADS / reserved-name / symlink-junction containment checks.
- Mobile-first library and custom HTML5 video player with resume (`localStorage`), SRT-to-WebVTT subtitle conversion, series grouping, auto-play next episode, Media Session API, Wake Lock, and keyboard shortcuts.
- Windows LAN adapter detection, upward port scanning, isolated `tkinter` folder picker subprocess, QR code SVG generation, SSE live dashboard updates, opt-in UAC firewall helper, optional mDNS/watchdog/tray/FFmpeg helpers, `run.py` auto-`.venv` launcher, `start_localflix.bat`, PyInstaller script, and GitHub Actions CI/Release workflows.
