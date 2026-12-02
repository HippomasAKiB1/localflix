"""Subtitle decoding, encoding fallback, sanitization, and SRT-to-WebVTT conversion."""

from __future__ import annotations

import codecs
import html
import os
import re
from pathlib import Path

_SRT_TIME_RE = re.compile(
    r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})\s*-->\s*"
    r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})(.*)$"
)
_SCRIPT_BLOCK_RE = re.compile(r"<\s*script\b[^>]*>.*?<\s*/\s*script\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<(/?)([a-zA-Z0-9]+)(?:\s+[^>]*)?>")
_ALLOWED_VTT_TAGS: frozenset[str] = frozenset({"b", "i", "u", "c", "ruby", "rt", "v"})


class SubtitleError(ValueError):
    """Raised when a subtitle file is unreadable, oversized, or malformed."""


def decode_subtitle_bytes(raw: bytes) -> str:
    """Decode subtitle bytes trying BOMs, UTF-8, and common legacy encodings."""
    if not raw:
        return ""
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig", errors="replace")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")

    for encoding in ("utf-8", "cp1252", "cp1251", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def sanitize_cue_text(text: str) -> str:
    """Strip scripts and unsafe HTML while keeping harmless WebVTT inline formatting."""
    cleaned = _SCRIPT_BLOCK_RE.sub("", text)
    cleaned = cleaned.replace("\x00", "")

    def _replace_tag(match: re.Match[str]) -> str:
        slash, tag = match.groups()
        tag_lower = tag.lower()
        if tag_lower in _ALLOWED_VTT_TAGS:
            return f"<{slash}{tag_lower}>"
        return ""

    cleaned = _TAG_RE.sub(_replace_tag, cleaned)
    # Escape stray angle brackets not part of allowed tags
    parts = re.split(r"(</?(?:b|i|u|c|ruby|rt|v)>)", cleaned)
    out: list[str] = []
    for part in parts:
        if re.fullmatch(r"</?(?:b|i|u|c|ruby|rt|v)>", part):
            out.append(part)
        else:
            out.append(html.escape(part, quote=False))
    return "".join(out)


def _format_vtt_ts(h: str | None, m: str, s: str, ms: str) -> str:
    hours = int(h) if h is not None else 0
    mins = int(m)
    secs = int(s)
    millis = int(ms.ljust(3, "0")[:3])
    return f"{hours:02d}:{mins:02d}:{secs:02d}.{millis:03d}"


def srt_to_webvtt(srt_text: str) -> str:
    """Convert SRT subtitle text to sanitized WebVTT."""
    normalized = srt_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n", normalized.strip())
    vtt_cues: list[str] = []

    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip() != ""]
        if not lines:
            continue

        time_idx = -1
        for idx, line in enumerate(lines[:2]):
            if _SRT_TIME_RE.match(line):
                time_idx = idx
                break
        if time_idx == -1:
            continue

        match = _SRT_TIME_RE.match(lines[time_idx])
        if not match:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2, rest = match.groups()
        start_ts = _format_vtt_ts(h1, m1, s1, ms1)
        end_ts = _format_vtt_ts(h2, m2, s2, ms2)
        # Strip any unsafe cue settings except standard WebVTT positioning tokens
        settings = re.sub(r"[^a-zA-Z0-9:%.\-\s]", "", rest or "").strip()
        timing_line = f"{start_ts} --> {end_ts}" + (f" {settings}" if settings else "")

        cue_lines = [sanitize_cue_text(ln) for ln in lines[time_idx + 1 :]]
        cue_body = "\n".join(ln for ln in cue_lines if ln != "")
        if cue_body:
            vtt_cues.append(f"{timing_line}\n{cue_body}")

    if not vtt_cues:
        return "WEBVTT\n\n"
    return "WEBVTT\n\n" + "\n\n".join(vtt_cues) + "\n"


def sanitize_webvtt(vtt_text: str) -> str:
    """Sanitize an existing WebVTT file while preserving cue timings."""
    normalized = vtt_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    lines = normalized.split("\n")
    out_lines: list[str] = []
    started = False
    for idx, line in enumerate(lines):
        if idx == 0 and line.strip().upper().startswith("WEBVTT"):
            out_lines.append("WEBVTT")
            started = True
            continue
        if "-->" in line:
            out_lines.append(line.strip())
        else:
            out_lines.append(sanitize_cue_text(line))
    if not started:
        out_lines.insert(0, "WEBVTT")
        out_lines.insert(1, "")
    return "\n".join(out_lines).rstrip() + "\n"


def load_subtitle_as_vtt(path: Path, *, max_bytes: int = 5 * 1024 * 1024) -> str:
    """Load a .srt or .vtt file safely within max_bytes and return WebVTT text."""
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise SubtitleError("Subtitle file could not be accessed.") from exc

    if size > max_bytes:
        raise SubtitleError("Subtitle file exceeds the maximum allowed size.")

    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SubtitleError("Permission denied or error reading subtitle file.") from exc

    if len(raw) > max_bytes:
        raise SubtitleError("Subtitle file exceeds the maximum allowed size.")

    text = decode_subtitle_bytes(raw)
    if path.suffix.lower() == ".vtt":
        return sanitize_webvtt(text)
    return srt_to_webvtt(text)
