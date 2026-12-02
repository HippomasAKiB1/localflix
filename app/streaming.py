"""Explicit HTTP Range streaming engine with bounded-memory async chunked reads."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import anyio
from fastapi import Request, Response
from fastapi.responses import StreamingResponse

logger = logging.getLogger("localflix.streaming")

VIDEO_MIME_TYPES: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".mov": "video/quicktime",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
    ".ts": "video/mp2t",
    ".3gp": "video/3gpp",
}

_RANGE_SPEC_RE = re.compile(r"^(\d*)-(\d*)$")


class RangeParseError(ValueError):
    """Raised when a byte Range header is malformed or unsatisfiable."""


@dataclass(frozen=True, slots=True)
class ByteRange:
    """Inclusive byte range [start, end] within a file."""

    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1


def content_type_for_extension(ext: str) -> str:
    """Return the standard MIME type for a video file extension."""
    return VIDEO_MIME_TYPES.get(ext.lower(), "application/octet-stream")


def build_etag(opaque_id: str, size: int, mtime_ns: int) -> str:
    """Build a strong quoted ETag from stable ID, size, and mtime_ns."""
    digest = hashlib.blake2b(
        f"{opaque_id}:{size}:{mtime_ns}".encode(),
        digest_size=12,
    ).hexdigest()
    return f'"{digest}"'


def parse_single_byte_range(range_header: str, file_size: int) -> ByteRange | None:
    """Parse an HTTP Range header against file_size.

    Returns:
        ByteRange for a valid single byte range,
        None when the range unit is not `bytes` (per RFC 9110, ignore non-bytes units).
    Raises:
        RangeParseError for malformed, multi-range, or unsatisfiable `bytes=` requests.
    """
    header = range_header.strip()
    if not header:
        raise RangeParseError("Empty Range header.")

    if "=" not in header:
        raise RangeParseError("Malformed Range header without '='.")

    unit, spec_part = header.split("=", 1)
    if unit.strip().lower() != "bytes":
        return None

    spec = spec_part.strip()
    if not spec or "," in spec:
        # Multi-range requests are explicitly unsupported and return 416.
        raise RangeParseError("Multi-range or empty byte range is not supported.")

    if file_size <= 0:
        raise RangeParseError("Cannot satisfy range on empty file.")

    match = _RANGE_SPEC_RE.match(spec)
    if not match:
        raise RangeParseError("Malformed byte range specification.")

    start_raw, end_raw = match.groups()
    if not start_raw and not end_raw:
        raise RangeParseError("Empty byte range bounds.")

    if not start_raw:
        # Suffix range: bytes=-n
        suffix_len = int(end_raw)
        if suffix_len <= 0:
            raise RangeParseError("Suffix byte range must be positive.")
        start = max(0, file_size - suffix_len)
        end = file_size - 1
        return ByteRange(start=start, end=end)

    start = int(start_raw)
    if start >= file_size:
        raise RangeParseError("Requested start offset is beyond EOF.")

    if not end_raw:
        # Open-ended range: bytes=a-
        end = file_size - 1
    else:
        end = int(end_raw)
        if end < start:
            raise RangeParseError("Range end is smaller than range start.")
        end = min(end, file_size - 1)

    return ByteRange(start=start, end=end)


def _etag_matches(header_val: str, current_etag: str) -> bool:
    raw = header_val.strip()
    if raw == "*":
        return True
    candidates = [part.strip() for part in raw.split(",")]
    return current_etag in candidates


def _if_range_allows_partial(if_range_val: str, current_etag: str, mtime_sec: float) -> bool:
    val = if_range_val.strip()
    if not val:
        return False
    if val.startswith('"') or val.startswith('W/"'):
        return val == current_etag
    try:
        parsed_dt = parsedate_to_datetime(val)
    except (TypeError, ValueError):
        return False
    if parsed_dt is None:
        return False
    return int(parsed_dt.timestamp()) == int(mtime_sec)


def _read_chunk_at(fh, start_offset: int, to_read: int) -> bytes:  # type: ignore[no-untyped-def]
    fh.seek(start_offset)
    return fh.read(to_read)


async def stream_file_range(
    path: Path,
    start: int,
    length: int,
    chunk_size: int = 512 * 1024,
) -> AsyncIterator[bytes]:
    """Stream exact byte slice [start, start + length) in bounded chunks off the event loop."""
    fh = await anyio.to_thread.run_sync(open, path, "rb")
    offset = start
    remaining = length
    try:
        while remaining > 0:
            to_read = min(chunk_size, remaining)
            try:
                chunk = await anyio.to_thread.run_sync(_read_chunk_at, fh, offset, to_read)
            except OSError as exc:
                logger.info("Stream interrupted reading %s: %s", path.name, exc.__class__.__name__)
                break
            if not chunk:
                break
            offset += len(chunk)
            remaining -= len(chunk)
            yield chunk
    except anyio.get_cancelled_exc_class():
        logger.debug("Client disconnected during stream of %s", path.name)
        raise
    finally:
        with contextlib.suppress(OSError):
            await anyio.to_thread.run_sync(fh.close)


def build_media_response(
    request: Request,
    file_path: Path,
    opaque_id: str,
    display_name: str,
    chunk_size: int = 512 * 1024,
    *,
    as_download: bool = False,
) -> Response:
    """Build a 200, 206, 304, 404, or 416 HTTP response for a media file."""
    try:
        st = os.stat(file_path)
    except FileNotFoundError:
        return Response(status_code=404, content="Media file was removed or is no longer found.")
    except PermissionError:
        return Response(status_code=403, content="Permission denied reading media file.")
    except OSError:
        return Response(status_code=404, content="Media file could not be accessed.")

    if not os.path.isfile(file_path):
        return Response(status_code=404, content="Media item is not a regular file.")

    file_size = st.st_size
    mtime_sec = st.st_mtime
    etag = build_etag(opaque_id, file_size, st.st_mtime_ns)
    last_modified = formatdate(mtime_sec, usegmt=True)
    mime = content_type_for_extension(file_path.suffix)

    base_headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Last-Modified": last_modified,
        "Cache-Control": "private, max-age=0, must-revalidate",
        "X-Content-Type-Options": "nosniff",
    }
    if as_download:
        quoted = quote(display_name)
        base_headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quoted}"

    if_none_match = request.headers.get("if-none-match")
    if if_none_match and _etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=base_headers)

    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if range_header and if_range and not _if_range_allows_partial(if_range, etag, mtime_sec):
        range_header = None

    byte_range: ByteRange | None = None
    if range_header is not None:
        try:
            byte_range = parse_single_byte_range(range_header, file_size)
        except RangeParseError:
            err_headers = {**base_headers, "Content-Range": f"bytes */{file_size}"}
            return Response(status_code=416, headers=err_headers)

    is_head = request.method.upper() == "HEAD"

    if byte_range is not None:
        partial_headers = {
            **base_headers,
            "Content-Type": mime,
            "Content-Length": str(byte_range.length),
            "Content-Range": f"bytes {byte_range.start}-{byte_range.end}/{file_size}",
        }
        if is_head:
            return Response(status_code=206, headers=partial_headers)
        return StreamingResponse(
            stream_file_range(file_path, byte_range.start, byte_range.length, chunk_size),
            status_code=206,
            headers=partial_headers,
            media_type=mime,
        )

    full_headers = {
        **base_headers,
        "Content-Type": mime,
        "Content-Length": str(file_size),
    }
    if is_head:
        return Response(status_code=200, headers=full_headers)

    if file_size == 0:
        return Response(status_code=200, headers=full_headers, content=b"")

    return StreamingResponse(
        stream_file_range(file_path, 0, file_size, chunk_size),
        status_code=200,
        headers=full_headers,
        media_type=mime,
    )
