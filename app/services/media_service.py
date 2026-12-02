"""Media library indexing, querying, pagination, series grouping, and safe path lookup."""

from __future__ import annotations

import logging
import posixpath
import re
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from app.config import AppConfig
from app.ids import PathSecurityError, resolve_safe_path
from app.scanner import (
    MAY_NOT_PLAY_EXTS,
    FolderItem,
    InvalidFolderError,
    MediaItem,
    ScanResult,
    scan_directory,
    scan_directory_async,
)

logger = logging.getLogger("localflix.media_service")

_EPISODE_RE = re.compile(
    r"^(?P<series>.+?)[\s._-]+(?:S(?P<season>\d{1,2})E(?P<episode>\d{1,3})|"
    r"(?P<season_x>\d{1,2})x(?P<episode_x>\d{1,3})|"
    r"(?:Ep|Episode)[\s._-]*(?P<ep_only>\d{1,3}))\b",
    re.IGNORECASE,
)


def classify_compatibility(
    ext: str,
    codec_info: dict[str, Any] | None = None,
    browser_class: str = "generic",
) -> dict[str, str]:
    """Return playback compatibility badge and plain-language explanation."""
    lower_ext = ext.lower()
    if codec_info:
        v_codec = str(codec_info.get("video_codec") or "").lower()
        a_codec = str(codec_info.get("audio_codec") or "").lower()

        # H.264 + AAC/MP3 in MP4/M4V/MOV plays broadly on Android Chrome, iOS Safari, and Desktop
        native_video = v_codec in {"h264", "avc1", "vp8", "vp9", "av1"}
        if browser_class == "ios_safari":
            native_video = v_codec in {"h264", "avc1", "hevc", "h265"}
            native_audio = a_codec in {"aac", "mp3", "alac", "ac3", "eac3", ""}
            native_container = lower_ext in {".mp4", ".m4v", ".mov"}
        else:
            native_audio = a_codec in {"aac", "mp3", "opus", "vorbis", "flac", ""}
            native_container = lower_ext in {".mp4", ".m4v", ".webm", ".mov"}

        if native_container and native_video and native_audio:
            return {
                "status": "plays_natively",
                "label": "Plays natively",
                "reason": (
                    f"{lower_ext.upper()} ({v_codec or 'unknown'}/{a_codec or 'none'}) "
                    "is widely supported by mobile browsers."
                ),
            }
        if lower_ext == ".mkv" and v_codec in {"h264", "avc1"} and a_codec in {"aac", "mp3", ""}:
            return {
                "status": "may_not_play",
                "label": "May not play",
                "reason": (
                    "MKV container has inconsistent browser support; iOS Safari typically "
                    "rejects MKV even when H.264/AAC streams are compatible."
                ),
            }
        return {
            "status": "needs_conversion",
            "label": "Needs conversion",
            "reason": (
                f"Format {lower_ext.upper()} with {v_codec or 'unknown'}/"
                f"{a_codec or 'unknown'} codecs is unsupported in most mobile browsers."
            ),
        }

    # Heuristic fallback without ffprobe
    if lower_ext in MAY_NOT_PLAY_EXTS:
        return {
            "status": "may_not_play",
            "label": "May not play",
            "reason": (
                f"{lower_ext.upper()} files often use containers or audio codecs (e.g. AC3/DTS) "
                "that mobile browsers cannot decode natively without conversion."
            ),
        }
    return {
        "status": "likely_native",
        "label": "Likely plays natively",
        "reason": (
            f"{lower_ext.upper()} usually plays natively if encoded with H.264/AAC (MP4) "
            "or VP9/Opus (WebM). Exact codec check requires optional ffprobe."
        ),
    }


def _parse_series_info(item: MediaItem) -> tuple[str, int, int] | None:
    match = _EPISODE_RE.match(item.stem)
    if match:
        series_raw = re.sub(r"[._]+", " ", match.group("series")).strip(" -")
        season = int(match.group("season") or match.group("season_x") or 1)
        episode = int(
            match.group("episode") or match.group("episode_x") or match.group("ep_only") or 0
        )
        if series_raw:
            return (series_raw, season, episode)
    if item.folder_rel_path:
        folder_name = posixpath.basename(item.folder_rel_path)
        return (folder_name, 1, 0)
    return None


class MediaService:
    """Thread-safe media library index and query facade."""

    def __init__(self, config: AppConfig, install_secret: bytes) -> None:
        self._lock = threading.RLock()
        self._config = config
        self._secret = install_secret
        self._scan_result: ScanResult | None = None
        self._probe_cache: dict[str, tuple[float | None, dict[str, Any] | None]] = {}

    def update_config(self, config: AppConfig) -> None:
        with self._lock:
            self._config = config

    @property
    def media_root(self) -> Path | None:
        with self._lock:
            if not self._config.media_root:
                return None
            return Path(self._config.media_root)

    def clear(self) -> None:
        with self._lock:
            self._scan_result = None

    def rescan_sync(self) -> ScanResult:
        with self._lock:
            cfg = self._config
        if not cfg.media_root:
            raise InvalidFolderError("No folder selected.")
        root = Path(cfg.media_root)
        result = scan_directory(
            root=root,
            secret=self._secret,
            video_exts=set(cfg.video_extensions),
            subtitle_exts=set(cfg.subtitle_extensions),
        )
        self._apply_cached_probes(result)
        with self._lock:
            self._scan_result = result
        return result

    async def rescan_async(self) -> ScanResult:
        with self._lock:
            cfg = self._config
        if not cfg.media_root:
            raise InvalidFolderError("No folder selected.")
        root = Path(cfg.media_root)
        result = await scan_directory_async(
            root=root,
            secret=self._secret,
            video_exts=set(cfg.video_extensions),
            subtitle_exts=set(cfg.subtitle_extensions),
        )
        self._apply_cached_probes(result)
        with self._lock:
            self._scan_result = result
        return result

    def _apply_cached_probes(self, result: ScanResult) -> None:
        with self._lock:
            for item in result.items:
                cache_key = f"{item.id}:{item.size}:{item.mtime_ns}"
                cached = self._probe_cache.get(cache_key)
                if cached is not None:
                    item.duration, item.codec_info = cached

    def store_probe_result(
        self,
        item: MediaItem,
        duration: float | None,
        codec_info: dict[str, Any] | None,
    ) -> None:
        with self._lock:
            cache_key = f"{item.id}:{item.size}:{item.mtime_ns}"
            self._probe_cache[cache_key] = (duration, codec_info)
            item.duration = duration
            item.codec_info = codec_info

    def get_snapshot(self) -> ScanResult | None:
        with self._lock:
            return self._scan_result

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            snap = self._scan_result
        if snap is None:
            return {
                "total_videos": 0,
                "total_folders": 0,
                "total_size_bytes": 0,
                "scanned_at": None,
                "scan_duration_ms": None,
                "warnings": [],
            }
        total_size = sum(i.size for i in snap.items)
        return {
            "total_videos": len(snap.items),
            "total_folders": len(snap.folders),
            "total_size_bytes": total_size,
            "scanned_at": snap.scanned_at,
            "scan_duration_ms": snap.scan_duration_ms,
            "warnings": list(snap.warnings[:25]),
        }

    def get_item(self, item_id: str) -> MediaItem | None:
        with self._lock:
            snap = self._scan_result
        if snap is None:
            return None
        return snap.id_to_item.get(item_id)

    def resolve_item_file(self, item_id: str) -> tuple[MediaItem, Path] | None:
        with self._lock:
            snap = self._scan_result
            root = self.media_root
        if snap is None or root is None:
            return None
        item = snap.id_to_item.get(item_id)
        if item is None:
            return None
        try:
            safe_path = resolve_safe_path(root, item.rel_path)
        except PathSecurityError:
            return None
        return item, safe_path

    def resolve_subtitle_file(self, sub_id: str) -> tuple[str, Path] | None:
        with self._lock:
            snap = self._scan_result
            root = self.media_root
        if snap is None or root is None:
            return None
        sub = snap.all_subtitles.get(sub_id)
        if sub is None:
            return None
        try:
            safe_path = resolve_safe_path(root, sub.rel_path)
        except PathSecurityError:
            return None
        return sub.name, safe_path

    def list_all_subtitles(self) -> list[dict[str, str]]:
        with self._lock:
            snap = self._scan_result
        if snap is None:
            return []
        return [
            {
                "id": sub.id,
                "name": sub.name,
                "ext": sub.ext,
                "folder": posixpath.dirname(sub.rel_path),
            }
            for sub in sorted(snap.all_subtitles.values(), key=lambda s: s.name.casefold())
        ]

    def get_breadcrumbs(self, folder_id: str | None) -> list[dict[str, str]]:
        with self._lock:
            snap = self._scan_result
        if snap is None:
            return []
        rel = ""
        if folder_id and folder_id in snap.folder_id_to_rel:
            rel = snap.folder_id_to_rel[folder_id]

        crumbs: list[dict[str, str]] = []
        root_folder = snap.folders.get("")
        if root_folder:
            crumbs.append({"id": root_folder.id, "name": root_folder.name, "rel_path": ""})

        if rel:
            acc = ""
            for part in rel.split("/"):
                acc = part if not acc else f"{acc}/{part}"
                folder = snap.folders.get(acc)
                if folder:
                    crumbs.append({"id": folder.id, "name": folder.name, "rel_path": acc})
        return crumbs

    def query_library(
        self,
        *,
        folder_id: str | None = None,
        search: str = "",
        sort: str = "name",
        order: str = "asc",
        page: int = 1,
        page_size: int = 48,
        browser_class: str = "generic",
    ) -> dict[str, Any]:
        with self._lock:
            snap = self._scan_result

        if snap is None:
            return {
                "root_name": None,
                "current_folder_id": None,
                "breadcrumbs": [],
                "folders": [],
                "items": [],
                "total_items": 0,
                "page": 1,
                "page_size": page_size,
                "total_pages": 1,
                "warnings": [],
            }

        target_rel = ""
        if folder_id and folder_id in snap.folder_id_to_rel:
            target_rel = snap.folder_id_to_rel[folder_id]
        current_folder = snap.folders[target_rel]

        q = search.strip().casefold()
        if q:
            # Global search across the library
            filtered = [
                i for i in snap.items if q in i.name.casefold() or q in i.rel_path.casefold()
            ]
            child_folders: list[FolderItem] = []
        else:
            filtered = [i for i in snap.items if i.folder_rel_path == target_rel]
            child_folders = [
                f
                for f in snap.folders.values()
                if f.parent_id == current_folder.id and f.video_count > 0
            ]
            child_folders.sort(key=lambda f: f.name.casefold())

        reverse = order.lower() == "desc"
        if sort == "size":
            filtered.sort(key=lambda i: (i.size, i.name.casefold()), reverse=reverse)
        elif sort == "date":
            filtered.sort(key=lambda i: (i.mtime_ns, i.name.casefold()), reverse=reverse)
        else:
            filtered.sort(key=lambda i: i.name.casefold(), reverse=reverse)

        total_items = len(filtered)
        page_size = max(1, min(200, page_size))
        total_pages = max(1, (total_items + page_size - 1) // page_size)
        page = max(1, min(page, total_pages))
        start_idx = (page - 1) * page_size
        page_items = filtered[start_idx : start_idx + page_size]

        serialized_items = [
            self.serialize_item(item, browser_class=browser_class) for item in page_items
        ]
        serialized_folders = [
            {
                "id": f.id,
                "name": f.name,
                "video_count": f.video_count,
                "direct_video_count": f.direct_video_count,
            }
            for f in child_folders
        ]

        return {
            "root_name": snap.root_name,
            "current_folder_id": current_folder.id,
            "breadcrumbs": self.get_breadcrumbs(current_folder.id),
            "folders": serialized_folders,
            "items": serialized_items,
            "total_items": total_items,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "warnings": list(snap.warnings[:10]),
        }

    def serialize_item(
        self,
        item: MediaItem,
        *,
        browser_class: str = "generic",
    ) -> dict[str, Any]:
        compat = classify_compatibility(item.ext, item.codec_info, browser_class=browser_class)
        return {
            "id": item.id,
            "name": item.name,
            "stem": item.stem,
            "ext": item.ext,
            "folder_id": item.folder_id,
            "folder_name": posixpath.basename(item.folder_rel_path) or "Root",
            "size": item.size,
            "mtime_ns": item.mtime_ns,
            "modified_iso": item.modified_iso,
            "duration": item.duration,
            "codec_info": item.codec_info,
            "compatibility": compat,
            "subtitles": [asdict(s) for s in item.subtitles],
        }

    def get_adjacent_episodes(self, item_id: str) -> dict[str, dict[str, str] | None]:
        """Return previous and next episode metadata for auto-play next episode."""
        with self._lock:
            snap = self._scan_result
        if snap is None:
            return {"prev": None, "next": None}
        current = snap.id_to_item.get(item_id)
        if current is None:
            return {"prev": None, "next": None}

        siblings = [
            i for i in snap.items if i.folder_rel_path == current.folder_rel_path
        ]
        if len(siblings) <= 1:
            return {"prev": None, "next": None}

        def sort_key(it: MediaItem) -> tuple[int, int, str]:
            parsed = _parse_series_info(it)
            if parsed:
                return (parsed[1], parsed[2], it.name.casefold())
            return (1, 0, it.name.casefold())

        siblings.sort(key=sort_key)
        idx = next((idx for idx, it in enumerate(siblings) if it.id == item_id), -1)
        if idx == -1:
            return {"prev": None, "next": None}

        prev_item = siblings[idx - 1] if idx > 0 else None
        next_item = siblings[idx + 1] if idx + 1 < len(siblings) else None
        return {
            "prev": {"id": prev_item.id, "name": prev_item.name} if prev_item else None,
            "next": {"id": next_item.id, "name": next_item.name} if next_item else None,
        }

    def get_series_groups(self, browser_class: str = "generic") -> list[dict[str, Any]]:
        """Group multi-file series/shows for Series view."""
        with self._lock:
            snap = self._scan_result
        if snap is None:
            return []

        groups: dict[str, list[tuple[int, int, MediaItem]]] = {}
        for item in snap.items:
            parsed = _parse_series_info(item)
            if not parsed:
                continue
            series_name, season, episode = parsed
            groups.setdefault(series_name, []).append((season, episode, item))

        result: list[dict[str, Any]] = []
        for series_name, entries in sorted(groups.items(), key=lambda kv: kv[0].casefold()):
            if len(entries) < 2:
                continue
            entries.sort(key=lambda t: (t[0], t[1], t[2].name.casefold()))
            result.append(
                {
                    "series": series_name,
                    "episode_count": len(entries),
                    "episodes": [
                        {
                            **self.serialize_item(it, browser_class=browser_class),
                            "season": season,
                            "episode": episode,
                        }
                        for season, episode, it in entries
                    ],
                }
            )
        return result
