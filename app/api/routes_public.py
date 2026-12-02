"""Authenticated Viewer routes: library, metadata, streaming, thumbnails, and transcoding."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from app.ffmpeg_helper import (
    extract_embedded_subtitle_ffmpeg,
    ffmpeg_path,
    ffprobe_path,
    get_or_create_thumbnail,
    probe_media_async,
    stream_ffmpeg_mp4,
)
from app.mkv_subtitles import (
    extract_mkv_subtitle_vtt,
    format_embedded_label,
    probe_mkv_info,
)
from app.security import make_viewer_dependency
from app.services.server_service import LocalFlixState
from app.streaming import build_media_response
from app.subtitles import SubtitleError, load_subtitle_as_vtt, sanitize_webvtt

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def detect_browser_class(user_agent: str) -> str:
    """Classify client browser for codec compatibility hints."""
    ua = user_agent.lower()
    if any(tok in ua for tok in ("iphone", "ipad", "ipod")):
        return "ios_safari"
    if "android" in ua:
        return "android_chrome"
    return "desktop"


def create_public_router(state: LocalFlixState) -> APIRouter:
    """Create viewer-facing routes protected by token/cookie authentication."""
    require_viewer = make_viewer_dependency(state.session_manager, state.rate_limiter)
    router = APIRouter(dependencies=[Depends(require_viewer)])

    @router.get("/", include_in_schema=False)
    async def viewer_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")

    @router.get("/watch", include_in_schema=False)
    async def viewer_watch_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")

    @router.get("/api/viewer/info")
    async def viewer_info(request: Request) -> JSONResponse:
        cfg = state.config
        return JSONResponse(
            {
                "allow_downloads": cfg.allow_downloads,
                "ffmpeg_available": ffmpeg_path() is not None,
                "ffprobe_available": ffprobe_path() is not None,
                "ffmpeg_transcode_enabled": cfg.enable_ffmpeg_transcode,
                "browser_class": detect_browser_class(request.headers.get("user-agent", "")),
                "language": cfg.language,
                "stats": state.media_service.get_stats(),
            }
        )

    @router.get("/api/library")
    async def viewer_library(
        request: Request,
        folder_id: str | None = Query(default=None),
        search: str = Query(default=""),
        sort: str = Query(default="name"),
        order: str = Query(default="asc"),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=48, ge=1, le=200),
    ) -> JSONResponse:
        browser_class = detect_browser_class(request.headers.get("user-agent", ""))
        data = state.media_service.query_library(
            folder_id=folder_id,
            search=search,
            sort=sort,
            order=order,
            page=page,
            page_size=page_size,
            browser_class=browser_class,
        )
        return JSONResponse({**data, "ffmpeg_available": ffmpeg_path() is not None})

    @router.get("/api/series")
    async def viewer_series(request: Request) -> JSONResponse:
        browser_class = detect_browser_class(request.headers.get("user-agent", ""))
        return JSONResponse(
            {
                "series": state.media_service.get_series_groups(browser_class),
                "ffmpeg_available": ffmpeg_path() is not None,
            }
        )

    @router.get("/api/media/{item_id}")
    async def viewer_media_detail(request: Request, item_id: str) -> JSONResponse:
        resolved = state.media_service.resolve_item_file(item_id)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Video was not found in the library.")
        item, file_path = resolved
        if not file_path.exists():
            raise HTTPException(
                status_code=404,
                detail="This file was moved or deleted after the last library scan.",
            )

        if item.codec_info is None and ffprobe_path() is not None:
            duration, codec_info = await probe_media_async(file_path)
            if duration is not None or codec_info is not None:
                state.media_service.store_probe_result(item, duration, codec_info)

        embedded_subtitles: list[dict[str, Any]] = []
        if item.codec_info is None and item.ext in (".mkv", ".webm"):
            mkv_info = await anyio.to_thread.run_sync(probe_mkv_info, file_path)
            sub_list = [
                {
                    "index": tr.index,
                    "language": tr.language,
                    "title": tr.title,
                    "codec": tr.codec_id,
                    "supported": tr.supported,
                    "label": format_embedded_label(tr),
                }
                for tr in mkv_info.subtitle_tracks
            ]
            if mkv_info.video_codec or mkv_info.audio_codec or sub_list:
                state.media_service.store_probe_result(
                    item,
                    item.duration,
                    {
                        "video_codec": mkv_info.video_codec,
                        "audio_codec": mkv_info.audio_codec,
                        "subtitle_tracks": sub_list,
                    },
                )

        if item.codec_info and item.codec_info.get("subtitle_tracks"):
            for tr in item.codec_info["subtitle_tracks"]:
                embedded_subtitles.append(
                    {
                        **tr,
                        "url": f"/api/subtitles/embedded/{item.id}/{tr['index']}",
                    }
                )

        browser_class = detect_browser_class(request.headers.get("user-agent", ""))
        payload: dict[str, Any] = {
            **state.media_service.serialize_item(item, browser_class=browser_class),
            "embedded_subtitles": embedded_subtitles,
            "adjacent": state.media_service.get_adjacent_episodes(item_id),
            "all_subtitles": state.media_service.list_all_subtitles(),
            "allow_downloads": state.config.allow_downloads,
            "ffmpeg_installed": ffmpeg_path() is not None,
            "ffmpeg_transcode_available": (
                state.config.enable_ffmpeg_transcode and ffmpeg_path() is not None
            ),
        }
        return JSONResponse(payload)

    @router.get("/api/media/{item_id}/thumbnail")
    async def viewer_thumbnail(item_id: str) -> Response:
        resolved = state.media_service.resolve_item_file(item_id)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Video not found.")
        item, file_path = resolved
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="Video file not found.")

        cache_dir = state.config_store.data_dir / "thumbs"
        cache_key = f"{item.id}_{item.size}_{item.mtime_ns}"
        thumb = await get_or_create_thumbnail(file_path, cache_dir, cache_key)
        if thumb is None:
            return Response(status_code=404)
        return FileResponse(
            thumb,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    @router.api_route("/stream/{item_id}", methods=["GET", "HEAD"])
    async def viewer_stream(
        request: Request,
        item_id: str,
        download: bool = Query(default=False),
    ) -> Response:
        resolved = state.media_service.resolve_item_file(item_id)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Video was not found.")
        item, file_path = resolved
        as_download = bool(download and state.config.allow_downloads)
        return build_media_response(
            request=request,
            file_path=file_path,
            opaque_id=item.id,
            display_name=item.name,
            chunk_size=state.config.chunk_size_bytes,
            as_download=as_download,
        )

    @router.get("/stream/{item_id}/transcode")
    async def viewer_transcode(
        item_id: str,
        mode: str = Query(default="transcode"),
        start: float = Query(default=0.0, ge=0.0),
    ) -> StreamingResponse:
        if not state.config.enable_ffmpeg_transcode:
            raise HTTPException(
                status_code=403,
                detail="On-demand FFmpeg conversion is disabled in host settings.",
            )
        if ffmpeg_path() is None:
            raise HTTPException(status_code=503, detail="FFmpeg is not installed on the host.")
        resolved = state.media_service.resolve_item_file(item_id)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Video not found.")
        _item, file_path = resolved
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="Video file was removed after scan.")

        remux_only = mode.lower() == "remux"
        return StreamingResponse(
            stream_ffmpeg_mp4(file_path, remux_only=remux_only, start_seconds=start),
            media_type="video/mp4",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/api/subtitles/embedded/{item_id}/{sub_index}")
    async def viewer_embedded_subtitle(item_id: str, sub_index: int) -> Response:
        if sub_index < 0 or sub_index > 64:
            raise HTTPException(status_code=400, detail="Invalid subtitle track index.")
        resolved = state.media_service.resolve_item_file(item_id)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Video was not found.")
        item, file_path = resolved
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="Video file was not found.")

        cache_dir = state.config_store.data_dir / "subs"
        cache_file = cache_dir / f"{item.id}_{sub_index}_{item.size}_{item.mtime_ns}.vtt"
        if cache_file.exists():
            vtt_content = cache_file.read_text(encoding="utf-8")
        else:
            extracted: str | None = None
            if ffmpeg_path() is not None:
                extracted = await extract_embedded_subtitle_ffmpeg(file_path, sub_index)
            if extracted is None and item.ext in (".mkv", ".webm"):
                extracted = await anyio.to_thread.run_sync(
                    extract_mkv_subtitle_vtt, file_path, sub_index
                )
            if extracted is None:
                raise HTTPException(
                    status_code=422,
                    detail="Could not extract this embedded subtitle track in browser format.",
                )
            vtt_content = sanitize_webvtt(extracted)
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(vtt_content, encoding="utf-8")

        return Response(
            content=vtt_content,
            media_type="text/vtt; charset=utf-8",
            headers={
                "Cache-Control": "private, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/api/subtitles/{sub_id}")
    async def viewer_subtitle(sub_id: str) -> Response:
        resolved = state.media_service.resolve_subtitle_file(sub_id)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Subtitle file was not found.")
        _name, sub_path = resolved
        try:
            vtt_content = load_subtitle_as_vtt(
                sub_path,
                max_bytes=state.config.max_subtitle_bytes,
            )
        except SubtitleError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(
            content=vtt_content,
            media_type="text/vtt; charset=utf-8",
            headers={
                "Cache-Control": "private, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
