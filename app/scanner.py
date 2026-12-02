"""Non-blocking recursive media and subtitle scanner with symlink/junction safety."""

from __future__ import annotations

import logging
import os
import posixpath
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import anyio

from app.ids import PathSecurityError, compute_opaque_id, is_within_root, normalize_rel_path

logger = logging.getLogger("localflix.scanner")

# Formats that often require conversion or specific mobile player support when ffprobe is absent
MAY_NOT_PLAY_EXTS: frozenset[str] = frozenset({".mkv", ".avi", ".ts", ".mpg", ".mpeg", ".3gp"})


class InvalidFolderError(ValueError):
    """Raised when the selected media root folder is missing or unreadable."""


@dataclass(slots=True)
class SubtitleRef:
    """Reference to a discovered subtitle file inside the media root."""

    id: str
    name: str
    ext: str
    rel_path: str
    language_hint: str | None = None


@dataclass(slots=True)
class MediaItem:
    """Metadata for a single indexed video file."""

    id: str
    name: str
    stem: str
    ext: str
    rel_path: str
    folder_rel_path: str
    folder_id: str
    size: int
    mtime_ns: int
    modified_iso: str
    duration: float | None = None
    codec_info: dict | None = None
    subtitles: list[SubtitleRef] = field(default_factory=list)


@dataclass(slots=True)
class FolderItem:
    """Metadata for a folder inside the media root."""

    id: str
    name: str
    rel_path: str
    parent_id: str | None
    video_count: int = 0
    direct_video_count: int = 0


@dataclass(slots=True)
class ScanResult:
    """Complete snapshot of a media root scan."""

    root_name: str
    items: list[MediaItem]
    folders: dict[str, FolderItem]
    folder_id_to_rel: dict[str, str]
    id_to_item: dict[str, MediaItem]
    all_subtitles: dict[str, SubtitleRef]
    warnings: list[str]
    scanned_at: float
    scan_duration_ms: float


def _extract_language_hint(video_stem: str, sub_stem: str) -> str | None:
    if sub_stem.casefold() == video_stem.casefold():
        return None
    prefix = f"{video_stem}."
    if sub_stem.casefold().startswith(prefix.casefold()):
        hint = sub_stem[len(prefix) :].strip()
        if hint and len(hint) <= 16:
            return hint
    return None


def _is_matching_sidecar(video_stem: str, sub_stem: str) -> bool:
    v_cf = video_stem.casefold()
    s_cf = sub_stem.casefold()
    return s_cf == v_cf or s_cf.startswith(f"{v_cf}.")


def scan_directory(
    root: Path,
    secret: bytes,
    video_exts: set[str] | frozenset[str],
    subtitle_exts: set[str] | frozenset[str],
) -> ScanResult:
    """Synchronously scan root directory for videos and subtitles.

    Uses os.scandir and an explicit stack with realpath cycle/escape checks.
    Never follows symlinks or junctions pointing outside root.
    """
    started = time.perf_counter()
    if not root.exists() or not root.is_dir():
        raise InvalidFolderError("Selected folder does not exist or is not a directory.")

    try:
        real_root = Path(os.path.realpath(root))
        # Verify readability of root
        with os.scandir(real_root) as _:
            pass
    except OSError as exc:
        raise InvalidFolderError("Permission denied when opening the selected folder.") from exc

    norm_video_exts = {e.lower() for e in video_exts}
    norm_sub_exts = {e.lower() for e in subtitle_exts}

    root_id = compute_opaque_id(secret, "")
    root_name = root.name or str(root)
    folders: dict[str, FolderItem] = {
        "": FolderItem(id=root_id, name=root_name, rel_path="", parent_id=None)
    }
    folder_id_to_rel: dict[str, str] = {root_id: ""}

    items: list[MediaItem] = []
    id_to_item: dict[str, MediaItem] = {}
    all_subtitles: dict[str, SubtitleRef] = {}
    folder_subtitles: dict[str, list[tuple[str, SubtitleRef]]] = {}
    warnings: list[str] = []

    visited_real_dirs: set[str] = {os.path.normcase(os.path.realpath(real_root))}
    stack: list[tuple[Path, str, str]] = [(real_root, "", root_id)]

    while stack:
        current_dir, current_rel, current_folder_id = stack.pop()
        try:
            with os.scandir(current_dir) as entries_iter:
                entries = sorted(entries_iter, key=lambda e: e.name.casefold())
        except OSError as exc:
            msg = f"Skipped unreadable folder: {current_rel or root_name}"
            warnings.append(msg)
            logger.warning("%s (%s)", msg, exc.__class__.__name__)
            continue

        subdirs_to_push: list[tuple[Path, str, str]] = []
        for entry in entries:
            name = entry.name
            rel_posix = name if not current_rel else f"{current_rel}/{name}"
            try:
                normalize_rel_path(rel_posix)
            except PathSecurityError:
                warnings.append(f"Skipped unsafe entry name: {name}")
                continue

            entry_path = Path(entry.path)
            try:
                is_dir = entry.is_dir(follow_symlinks=True)
                is_file = entry.is_file(follow_symlinks=True)
            except OSError:
                warnings.append(f"Skipped inaccessible entry: {rel_posix}")
                continue

            if not is_within_root(real_root, entry_path, allow_root=False):
                warnings.append(f"Skipped link outside media folder: {rel_posix}")
                continue

            if is_dir:
                try:
                    real_sub = Path(os.path.realpath(entry_path))
                    norm_real_sub = os.path.normcase(str(real_sub))
                except OSError:
                    warnings.append(f"Skipped unreadable subfolder: {rel_posix}")
                    continue
                if norm_real_sub in visited_real_dirs:
                    warnings.append(f"Skipped cyclic folder link: {rel_posix}")
                    continue
                visited_real_dirs.add(norm_real_sub)
                sub_id = compute_opaque_id(secret, rel_posix)
                folders[rel_posix] = FolderItem(
                    id=sub_id,
                    name=name,
                    rel_path=rel_posix,
                    parent_id=current_folder_id,
                )
                folder_id_to_rel[sub_id] = rel_posix
                subdirs_to_push.append((real_sub, rel_posix, sub_id))
                continue

            if not is_file:
                continue

            ext = posixpath.splitext(name)[1].lower()
            stem = posixpath.splitext(name)[0]
            if ext not in norm_video_exts and ext not in norm_sub_exts:
                continue

            try:
                st = entry.stat(follow_symlinks=True)
            except OSError:
                warnings.append(f"Skipped inaccessible file: {rel_posix}")
                continue

            opaque_id = compute_opaque_id(secret, rel_posix)
            if ext in norm_sub_exts:
                sub_ref = SubtitleRef(
                    id=opaque_id,
                    name=name,
                    ext=ext,
                    rel_path=rel_posix,
                )
                all_subtitles[opaque_id] = sub_ref
                folder_subtitles.setdefault(current_rel, []).append((stem, sub_ref))
                continue

            modified_iso = datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat()
            item = MediaItem(
                id=opaque_id,
                name=name,
                stem=stem,
                ext=ext,
                rel_path=rel_posix,
                folder_rel_path=current_rel,
                folder_id=current_folder_id,
                size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                modified_iso=modified_iso,
            )
            items.append(item)
            id_to_item[opaque_id] = item
            folders[current_rel].direct_video_count += 1

        # Push in reverse order so depth-first traversal preserves alphabetical order
        for sub in reversed(subdirs_to_push):
            stack.append(sub)

    # Match sidecar subtitles in the same folder
    for item in items:
        candidates = folder_subtitles.get(item.folder_rel_path, ())
        matched: list[SubtitleRef] = []
        for sub_stem, sub_ref in candidates:
            if _is_matching_sidecar(item.stem, sub_stem):
                matched.append(
                    SubtitleRef(
                        id=sub_ref.id,
                        name=sub_ref.name,
                        ext=sub_ref.ext,
                        rel_path=sub_ref.rel_path,
                        language_hint=_extract_language_hint(item.stem, sub_stem),
                    )
                )
        item.subtitles = matched

    # Roll up recursive video counts per folder
    for item in items:
        rel_dir = item.folder_rel_path
        while True:
            folder = folders.get(rel_dir)
            if folder:
                folder.video_count += 1
            if not rel_dir:
                break
            rel_dir = posixpath.dirname(rel_dir)

    duration_ms = (time.perf_counter() - started) * 1000.0
    return ScanResult(
        root_name=root_name,
        items=items,
        folders=folders,
        folder_id_to_rel=folder_id_to_rel,
        id_to_item=id_to_item,
        all_subtitles=all_subtitles,
        warnings=warnings,
        scanned_at=time.time(),
        scan_duration_ms=round(duration_ms, 2),
    )


async def scan_directory_async(
    root: Path,
    secret: bytes,
    video_exts: set[str] | frozenset[str],
    subtitle_exts: set[str] | frozenset[str],
) -> ScanResult:
    """Run directory scan off the asyncio event loop."""
    return await anyio.to_thread.run_sync(
        scan_directory,
        root,
        secret,
        video_exts,
        subtitle_exts,
    )
