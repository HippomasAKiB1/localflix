"""Pure-Python, bounded-memory Matroska (.mkv/.webm) embedded text subtitle extractor.

Inspects only the Matroska Tracks header to list embedded subtitle tracks instantly,
and extracts text subtitle tracks (S_TEXT/UTF8, S_TEXT/ASS, S_TEXT/SSA, S_TEXT/WEBVTT)
by streaming through Cluster elements while seeking past video/audio payloads.
"""

from __future__ import annotations

import logging
import os
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from app.subtitles import sanitize_cue_text, srt_to_webvtt

logger = logging.getLogger("localflix.mkv_subtitles")

# Matroska EBML Element IDs
_ID_EBML = 0x1A45DFA3
_ID_SEGMENT = 0x18538067
_ID_INFO = 0x1549A966
_ID_TIMECODE_SCALE = 0x2AD7B1
_ID_TRACKS = 0x1654AE6B
_ID_TRACK_ENTRY = 0xAE
_ID_TRACK_NUMBER = 0xD7
_ID_TRACK_TYPE = 0x83
_ID_NAME = 0x536E
_ID_LANGUAGE = 0x22B59C
_ID_LANGUAGE_IETF = 0x22B59D
_ID_CODEC_ID = 0x86
_ID_CODEC_PRIVATE = 0x63A2
_ID_CONTENT_ENCODINGS = 0x6D80
_ID_CONTENT_ENCODING = 0x6240
_ID_CONTENT_COMP_ALGO = 0x4254
_ID_CONTENT_COMP_SETTINGS = 0x4255
_ID_CLUSTER = 0x1F43B675
_ID_CLUSTER_TIMECODE = 0xE7
_ID_SIMPLE_BLOCK = 0xA3
_ID_BLOCK_GROUP = 0xA0
_ID_BLOCK = 0xA1
_ID_BLOCK_DURATION = 0x9B

_TRACK_TYPE_SUBTITLE = 0x11

_TEXT_SUBTITLE_CODECS: frozenset[str] = frozenset(
    {
        "S_TEXT/UTF8",
        "S_TEXT/ASS",
        "S_TEXT/SSA",
        "S_TEXT/WEBVTT",
        "S_TEXT/ASCII",
    }
)

_ASS_OVERRIDE_RE = re.compile(r"\{[^}]*\}")


@dataclass(slots=True)
class MkvSubtitleTrack:
    """Metadata for an embedded subtitle track inside a Matroska file."""

    index: int  # 0-based subtitle track index
    track_number: int
    codec_id: str
    language: str | None
    title: str | None
    supported: bool
    comp_algo: int | None = None
    comp_settings: bytes = b""


def _read_vint_id(fh) -> tuple[int, int] | None:  # type: ignore[no-untyped-def]
    first = fh.read(1)
    if not first:
        return None
    b0 = first[0]
    if b0 == 0:
        return None
    length = 1
    mask = 0x80
    while length <= 4 and not (b0 & mask):
        mask >>= 1
        length += 1
    if length > 4:
        return None
    rest = fh.read(length - 1)
    if len(rest) != length - 1:
        return None
    val = b0
    for byte in rest:
        val = (val << 8) | byte
    return val, length


def _read_vint_size(fh) -> tuple[int | None, int] | None:  # type: ignore[no-untyped-def]
    first = fh.read(1)
    if not first:
        return None
    b0 = first[0]
    if b0 == 0:
        return None
    length = 1
    mask = 0x80
    while length <= 8 and not (b0 & mask):
        mask >>= 1
        length += 1
    if length > 8:
        return None
    rest = fh.read(length - 1)
    if len(rest) != length - 1:
        return None
    raw = b0 & (mask - 1)
    all_ones_check = (1 << (7 * length)) - 1
    val = raw
    for byte in rest:
        val = (val << 8) | byte
    if val == all_ones_check:
        return None, length  # Unknown / streaming EBML size
    return val, length


def _parse_vint_from_bytes(buf: bytes, offset: int) -> tuple[int, int] | None:
    if offset >= len(buf):
        return None
    b0 = buf[offset]
    if b0 == 0:
        return None
    length = 1
    mask = 0x80
    while length <= 8 and not (b0 & mask):
        mask >>= 1
        length += 1
    if length > 8 or offset + length > len(buf):
        return None
    val = b0 & (mask - 1)
    for i in range(1, length):
        val = (val << 8) | buf[offset + i]
    return val, length


def _iter_ebml_children(data: bytes) -> list[tuple[int, bytes]]:
    items: list[tuple[int, bytes]] = []
    pos = 0
    n = len(data)
    while pos < n:
        b0 = data[pos]
        if b0 == 0:
            break
        id_len = 1
        mask = 0x80
        while id_len <= 4 and not (b0 & mask):
            mask >>= 1
            id_len += 1
        if id_len > 4 or pos + id_len > n:
            break
        elem_id = 0
        for i in range(id_len):
            elem_id = (elem_id << 8) | data[pos + i]
        pos += id_len

        if pos >= n:
            break
        sz_b0 = data[pos]
        if sz_b0 == 0:
            break
        sz_len = 1
        sz_mask = 0x80
        while sz_len <= 8 and not (sz_b0 & sz_mask):
            sz_mask >>= 1
            sz_len += 1
        if sz_len > 8 or pos + sz_len > n:
            break
        sz = sz_b0 & (sz_mask - 1)
        for i in range(1, sz_len):
            sz = (sz << 8) | data[pos + i]
        pos += sz_len

        payload = data[pos : pos + sz]
        items.append((elem_id, payload))
        pos += sz
    return items


def _read_uint(data: bytes) -> int:
    val = 0
    for b in data:
        val = (val << 8) | b
    return val


@dataclass(slots=True)
class MkvMediaInfo:
    """Lightweight metadata extracted from a Matroska/WebM Tracks header."""

    video_codec: str | None
    audio_codec: str | None
    subtitle_tracks: list[MkvSubtitleTrack]


_MKV_AUDIO_CODEC_MAP: dict[str, str] = {
    "A_AAC": "aac",
    "A_AAC/MPEG4/LC": "aac",
    "A_AAC/MPEG4/SBR": "aac",
    "A_AAC/MPEG2/LC": "aac",
    "A_AC3": "ac3",
    "A_EAC3": "eac3",
    "A_DTS": "dts",
    "A_TRUEHD": "truehd",
    "A_MPEG/L3": "mp3",
    "A_MPEG/L2": "mp2",
    "A_OPUS": "opus",
    "A_VORBIS": "vorbis",
    "A_FLAC": "flac",
}

_MKV_VIDEO_CODEC_MAP: dict[str, str] = {
    "V_MPEG4/ISO/AVC": "h264",
    "V_MPEGH/ISO/HEVC": "hevc",
    "V_VP8": "vp8",
    "V_VP9": "vp9",
    "V_AV1": "av1",
}


def _normalize_mkv_codec(codec_id: str, mapping: dict[str, str]) -> str:
    upper = codec_id.upper()
    if upper in mapping:
        return mapping[upper]
    for prefix, norm in mapping.items():
        if upper.startswith(prefix):
            return norm
    return codec_id.lower()


def _parse_tracks_element(
    tracks_data: bytes,
) -> MkvMediaInfo:
    tracks: list[MkvSubtitleTrack] = []
    video_codec: str | None = None
    audio_codec: str | None = None
    sub_idx = 0
    for elem_id, entry_bytes in _iter_ebml_children(tracks_data):
        if elem_id != _ID_TRACK_ENTRY:
            continue
        track_num = 0
        track_type = 0
        codec_id = ""
        lang = None
        title = None
        comp_algo: int | None = None
        comp_settings = b""

        for cid, cval in _iter_ebml_children(entry_bytes):
            if cid == _ID_TRACK_NUMBER:
                track_num = _read_uint(cval)
            elif cid == _ID_TRACK_TYPE:
                track_type = _read_uint(cval)
            elif cid == _ID_CODEC_ID:
                codec_id = cval.decode("utf-8", errors="replace").strip("\x00")
            elif cid == _ID_LANGUAGE and not lang:
                lang = cval.decode("utf-8", errors="replace").strip("\x00") or None
            elif cid == _ID_LANGUAGE_IETF:
                lang = cval.decode("utf-8", errors="replace").strip("\x00") or lang
            elif cid == _ID_NAME:
                title = cval.decode("utf-8", errors="replace").strip("\x00") or None
            elif cid == _ID_CONTENT_ENCODINGS:
                for ce_id, ce_val in _iter_ebml_children(cval):
                    if ce_id != _ID_CONTENT_ENCODING:
                        continue
                    for sub_id, sub_val in _iter_ebml_children(ce_val):
                        if sub_id == _ID_CONTENT_COMP_ALGO:
                            comp_algo = _read_uint(sub_val)
                        elif sub_id == _ID_CONTENT_COMP_SETTINGS:
                            comp_settings = sub_val

        if track_type == 0x01 and video_codec is None and codec_id:
            video_codec = _normalize_mkv_codec(codec_id, _MKV_VIDEO_CODEC_MAP)
        elif track_type == 0x02 and audio_codec is None and codec_id:
            audio_codec = _normalize_mkv_codec(codec_id, _MKV_AUDIO_CODEC_MAP)
        elif track_type == _TRACK_TYPE_SUBTITLE and track_num > 0:
            supported = codec_id in _TEXT_SUBTITLE_CODECS and comp_algo in (None, 0, 3)
            tracks.append(
                MkvSubtitleTrack(
                    index=sub_idx,
                    track_number=track_num,
                    codec_id=codec_id,
                    language=lang,
                    title=title,
                    supported=supported,
                    comp_algo=comp_algo,
                    comp_settings=comp_settings,
                )
            )
            sub_idx += 1
    return MkvMediaInfo(
        video_codec=video_codec,
        audio_codec=audio_codec,
        subtitle_tracks=tracks,
    )


def _scan_header(
    fh,
    *,
    max_header_bytes: int = 8 * 1024 * 1024,
) -> tuple[int, MkvMediaInfo, int]:
    """Read Segment Info + Tracks up to the first Cluster.

    Returns (timecode_scale_ns, MkvMediaInfo, segment_data_offset).
    """
    fh.seek(0)
    empty = MkvMediaInfo(video_codec=None, audio_codec=None, subtitle_tracks=[])
    top_id = _read_vint_id(fh)
    if top_id is None or top_id[0] != _ID_EBML:
        return 1_000_000, empty, 0
    ebml_size = _read_vint_size(fh)
    if ebml_size is None or ebml_size[0] is None:
        return 1_000_000, empty, 0
    fh.seek(ebml_size[0], os.SEEK_CUR)

    seg_id = _read_vint_id(fh)
    if seg_id is None or seg_id[0] != _ID_SEGMENT:
        return 1_000_000, empty, 0
    _seg_size = _read_vint_size(fh)
    segment_start = fh.tell()

    timecode_scale = 1_000_000
    media_info = empty

    while fh.tell() - segment_start < max_header_bytes:
        elem = _read_vint_id(fh)
        if elem is None:
            break
        eid, _ = elem
        if eid == _ID_CLUSTER:
            fh.seek(-elem[1], os.SEEK_CUR)
            break
        sz_info = _read_vint_size(fh)
        if sz_info is None:
            break
        sz, _ = sz_info
        if sz is None:
            break

        if eid == _ID_INFO and sz <= 1024 * 1024:
            info_bytes = fh.read(sz)
            for iid, ival in _iter_ebml_children(info_bytes):
                if iid == _ID_TIMECODE_SCALE:
                    timecode_scale = max(1, _read_uint(ival))
        elif eid == _ID_TRACKS and sz <= 4 * 1024 * 1024:
            tracks_bytes = fh.read(sz)
            media_info = _parse_tracks_element(tracks_bytes)
        else:
            fh.seek(sz, os.SEEK_CUR)

    return timecode_scale, media_info, segment_start


def probe_mkv_info(file_path: Path) -> MkvMediaInfo:
    """Quickly inspect a Matroska/WebM file header for video/audio codecs and subtitle tracks."""
    try:
        with open(file_path, "rb") as fh:
            _scale, info, _seg_start = _scan_header(fh)
            return info
    except OSError:
        return MkvMediaInfo(video_codec=None, audio_codec=None, subtitle_tracks=[])


def probe_mkv_subtitles(file_path: Path) -> list[MkvSubtitleTrack]:
    """Quickly inspect a Matroska/WebM file header for embedded subtitle tracks."""
    return probe_mkv_info(file_path).subtitle_tracks


def _decompress_payload(payload: bytes, track: MkvSubtitleTrack) -> bytes:
    if track.comp_algo is None:
        return payload
    if track.comp_algo == 3:  # Header Stripping
        return track.comp_settings + payload
    if track.comp_algo == 0:  # zlib
        try:
            return zlib.decompress(payload)
        except zlib.error:
            return payload
    return payload


def _clean_ass_dialogue(raw_text: str) -> str:
    # Matroska S_TEXT/ASS block payload format:
    # ReadOrder,Layer,Style,Name,MarginL,MarginR,MarginV,Effect,Text
    parts = raw_text.split(",", 8)
    text = parts[8] if len(parts) >= 9 else raw_text
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    text = _ASS_OVERRIDE_RE.sub("", text)
    return text.strip()


def _format_ms_vtt(ms: int) -> str:
    ms = max(0, ms)
    hours = ms // 3_600_000
    rem = ms % 3_600_000
    mins = rem // 60_000
    rem %= 60_000
    secs = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{mins:02d}:{secs:02d}.{millis:03d}"


def extract_mkv_subtitle_vtt(file_path: Path, subtitle_index: int) -> str | None:
    """Extract an embedded MKV text subtitle track to sanitized WebVTT with bounded memory."""
    try:
        file_size = os.path.getsize(file_path)
    except OSError:
        return None

    cues: list[tuple[int, int, str]] = []
    with open(file_path, "rb") as fh:
        timecode_scale, info, _ = _scan_header(fh)
        target = next((t for t in info.subtitle_tracks if t.index == subtitle_index), None)
        if target is None or not target.supported:
            return None

        target_num = target.track_number
        scale_ms = timecode_scale / 1_000_000.0
        cluster_tc = 0

        def _handle_block(block_bytes: bytes, duration_ticks: int | None) -> None:
            parsed = _parse_vint_from_bytes(block_bytes, 0)
            if parsed is None:
                return
            t_num, off = parsed
            if t_num != target_num or off + 3 > len(block_bytes):
                return
            rel_tc = struct.unpack(">h", block_bytes[off : off + 2])[0]
            flags = block_bytes[off + 2]
            lacing = (flags >> 1) & 0x03
            payload = block_bytes[off + 3 :]
            if lacing != 0:
                # Lacing rarely used for text subtitles; skip safely if unknown
                return
            raw_bytes = _decompress_payload(payload, target)
            text = raw_bytes.decode("utf-8", errors="replace").strip("\x00").strip()
            if not text:
                return

            start_ms = int((cluster_tc + rel_tc) * scale_ms)
            dur_ms = int(duration_ticks * scale_ms) if duration_ticks else 3000
            end_ms = start_ms + max(500, dur_ms)

            if target.codec_id in ("S_TEXT/ASS", "S_TEXT/SSA"):
                text = _clean_ass_dialogue(text)
            elif target.codec_id == "S_TEXT/UTF8":
                # Some muxers store SRT markup inside UTF8
                text = text.replace("\r\n", "\n").replace("\r", "\n")

            if text:
                cues.append((start_ms, end_ms, text))

        while fh.tell() < file_size:
            elem = _read_vint_id(fh)
            if elem is None:
                break
            eid, _ = elem
            sz_info = _read_vint_size(fh)
            if sz_info is None:
                break
            sz, _ = sz_info

            if eid == _ID_CLUSTER:
                cluster_end = (fh.tell() + sz) if sz is not None else file_size
                while fh.tell() < cluster_end:
                    celem = _read_vint_id(fh)
                    if celem is None:
                        break
                    ceid, cid_len = celem
                    if ceid == _ID_CLUSTER:
                        fh.seek(-cid_len, os.SEEK_CUR)
                        break
                    csz_info = _read_vint_size(fh)
                    if csz_info is None:
                        break
                    csz, _ = csz_info
                    if csz is None:
                        break

                    if ceid == _ID_CLUSTER_TIMECODE and csz <= 8:
                        cluster_tc = _read_uint(fh.read(csz))
                    elif ceid == _ID_SIMPLE_BLOCK and csz >= 4:
                        # Peek TrackNumber VINT (1-2 bytes) before reading payload!
                        peek = fh.read(min(4, csz))
                        parsed_tn = _parse_vint_from_bytes(peek, 0)
                        if parsed_tn and parsed_tn[0] == target_num and csz <= 512 * 1024:
                            rest = fh.read(csz - len(peek))
                            _handle_block(peek + rest, None)
                        else:
                            fh.seek(csz - len(peek), os.SEEK_CUR)
                    elif ceid == _ID_BLOCK_GROUP and csz <= 512 * 1024:
                        grp_bytes = fh.read(csz)
                        blk_data: bytes | None = None
                        blk_dur: int | None = None
                        for gid, gval in _iter_ebml_children(grp_bytes):
                            if gid == _ID_BLOCK:
                                blk_data = gval
                            elif gid == _ID_BLOCK_DURATION:
                                blk_dur = _read_uint(gval)
                        if blk_data is not None:
                            _handle_block(blk_data, blk_dur)
                    else:
                        fh.seek(csz, os.SEEK_CUR)
            else:
                if sz is None:
                    break
                fh.seek(sz, os.SEEK_CUR)

    if not cues:
        return "WEBVTT\n\n"

    cues.sort(key=lambda c: c[0])
    # If file was S_TEXT/UTF8 containing embedded SRT timestamps, normalize via srt_to_webvtt
    if target.codec_id == "S_TEXT/WEBVTT" and any("-->" in c[2] for c in cues[:3]):
        return srt_to_webvtt("\n\n".join(c[2] for c in cues))

    blocks: list[str] = []
    for start_ms, end_ms, raw_cue in cues:
        cleaned_lines = [sanitize_cue_text(ln) for ln in raw_cue.split("\n")]
        body = "\n".join(ln for ln in cleaned_lines if ln != "")
        if body:
            blocks.append(f"{_format_ms_vtt(start_ms)} --> {_format_ms_vtt(end_ms)}\n{body}")

    return "WEBVTT\n\n" + "\n\n".join(blocks) + "\n"


def format_embedded_label(track: MkvSubtitleTrack) -> str:
    """Build a friendly subtitle track label for the player UI."""
    parts: list[str] = []
    if track.title:
        parts.append(track.title)
    if track.language and (not track.title or track.language.lower() not in track.title.lower()):
        parts.append(track.language.upper())
    if not parts:
        parts.append(f"Track {track.index + 1}")
    label = " · ".join(parts)
    return f"{label} (Embedded)" if track.supported else f"{label} (Unsupported bitmap)"
