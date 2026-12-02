"""Stable opaque HMAC IDs and strict path containment / sanitization."""

from __future__ import annotations

import hashlib
import hmac
import os
import posixpath
from pathlib import Path, PurePosixPath

RESERVED_WINDOWS_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class PathSecurityError(ValueError):
    """Raised when a relative path fails containment or Windows safety checks."""


def _strip_windows_long_prefix(path_str: str) -> str:
    """Normalize \\\\?\\ long-path prefix when comparing canonical paths."""
    if path_str.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path_str[8:]
    if path_str.startswith("\\\\?\\"):
        return path_str[4:]
    return path_str


def _canonical_for_compare(path: Path | str) -> str:
    resolved = os.path.realpath(str(path))
    stripped = _strip_windows_long_prefix(resolved)
    return os.path.normcase(stripped)


def is_within_root(root: Path, candidate: Path, *, allow_root: bool = False) -> bool:
    """Verify candidate's resolved real path is strictly contained within root."""
    try:
        real_root = _canonical_for_compare(root)
        real_candidate = _canonical_for_compare(candidate)
    except OSError:
        return False

    try:
        common = os.path.commonpath([real_root, real_candidate])
    except ValueError:
        return False

    if common != real_root:
        return False
    return allow_root or real_candidate != real_root


def _validate_component(part: str) -> None:
    if not part or part in (".", ".."):
        raise PathSecurityError("Invalid path segment.")
    if "\x00" in part:
        raise PathSecurityError("Null byte not allowed in path.")
    if ":" in part:
        raise PathSecurityError("Colon / Alternate Data Stream syntax is not allowed.")
    if "%" in part and ("%2e" in part.lower() or "%2f" in part.lower() or "%5c" in part.lower()):
        raise PathSecurityError("Encoded traversal sequence is not allowed.")
    if part.endswith(" ") or part.endswith("."):
        raise PathSecurityError("Trailing space or dot in filename is not allowed.")
    stem = part.split(".", 1)[0].upper()
    if stem in RESERVED_WINDOWS_NAMES:
        raise PathSecurityError("Reserved device name is not allowed.")


def normalize_rel_path(rel_path: str, *, allow_empty: bool = False) -> str:
    """Validate and normalize a root-relative path to POSIX form."""
    if rel_path is None:
        raise PathSecurityError("Missing relative path.")
    if "\x00" in rel_path:
        raise PathSecurityError("Null byte in path.")

    raw = rel_path
    if not raw or not raw.strip():
        if allow_empty:
            return ""
        raise PathSecurityError("Empty relative path.")

    if raw.startswith(("/", "\\")):
        raise PathSecurityError("Absolute paths are not allowed.")
    if len(raw) >= 2 and raw[1] == ":":
        raise PathSecurityError("Drive-qualified paths are not allowed.")
    if ":" in raw:
        raise PathSecurityError("Alternate Data Streams are not allowed.")

    posix_like = raw.replace("\\", "/")
    if "//" in posix_like:
        raise PathSecurityError("Empty path segment is not allowed.")

    parts = posix_like.split("/")
    for part in parts:
        _validate_component(part)

    normalized = posixpath.normpath(posix_like)
    if normalized in (".", "..") or normalized.startswith("../") or normalized.startswith("/"):
        raise PathSecurityError("Path traversal is not allowed.")
    return normalized


def resolve_safe_path(root: Path, rel_path: str, *, allow_root: bool = False) -> Path:
    """Resolve a validated relative path inside root, blocking symlink/junction escapes."""
    if not root or not root.exists() or not root.is_dir():
        raise PathSecurityError("Media root folder is unavailable.")

    normalized = normalize_rel_path(rel_path, allow_empty=allow_root)
    if not normalized:
        return Path(os.path.realpath(root))

    current = Path(os.path.realpath(root))
    for part in PurePosixPath(normalized).parts:
        _validate_component(part)
        current = current / part
        if (current.exists() or current.is_symlink()) and not is_within_root(
            root, current, allow_root=False
        ):
            raise PathSecurityError("Symlink or junction escapes media root.")

    if not is_within_root(root, current, allow_root=allow_root):
        raise PathSecurityError("Resolved path escapes media root.")

    return Path(os.path.realpath(current))


def compute_opaque_id(
    secret: bytes,
    rel_posix_path: str,
    *,
    case_insensitive: bool | None = None,
) -> str:
    """Compute deterministic HMAC-SHA256 opaque ID for a root-relative path."""
    if case_insensitive is None:
        case_insensitive = os.name == "nt"
    if rel_posix_path == "":
        normalized = ""
    else:
        normalized = normalize_rel_path(rel_posix_path, allow_empty=True)
    key_material = normalized.casefold() if case_insensitive else normalized
    digest = hmac.new(secret, key_material.encode("utf-8"), hashlib.sha256).hexdigest()
    return digest[:24]
