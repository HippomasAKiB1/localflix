"""Loopback-only Admin routes: dashboard UI, server lifecycle, QR, picker, and SSE."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from pathlib import Path
from typing import Any

import segno
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from app.firewall import request_uac_firewall_allow
from app.picker import PickerUnavailableError, pick_folder_async
from app.scanner import InvalidFolderError
from app.services.server_service import (
    LocalFlixState,
    ServerAlreadyRunningError,
    ServerStartError,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class FolderPayload(BaseModel):
    path: str


class SettingsPayload(BaseModel):
    preferred_port: int | None = None
    preferred_ip: str | None = None
    allow_downloads: bool | None = None
    enable_mdns: bool | None = None
    mdns_name: str | None = None
    enable_watcher: bool | None = None
    enable_ffmpeg_transcode: bool | None = None
    video_extensions: list[str] | None = None
    subtitle_extensions: list[str] | None = None
    language: str | None = None


def create_admin_router(state: LocalFlixState) -> APIRouter:
    """Create the Admin router (enforced loopback-only by security middleware)."""
    router = APIRouter()

    def _svc():  # type: ignore[no-untyped-def]
        if state.server_service is None:
            raise HTTPException(status_code=503, detail="Server lifecycle service is not ready.")
        return state.server_service

    @router.get("/admin", include_in_schema=False)
    async def admin_dashboard() -> FileResponse:
        return FileResponse(STATIC_DIR / "admin.html", media_type="text/html; charset=utf-8")

    @router.get("/api/admin/status")
    async def admin_status(request: Request) -> JSONResponse:
        svc = _svc()
        svc.bind_event_loop(asyncio.get_running_loop())
        return JSONResponse(svc.get_status_payload())

    @router.get("/api/admin/qr")
    async def admin_qr() -> Response:
        svc = _svc()
        lan_url = svc.get_lan_url(include_token=True)
        if not lan_url:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": (
                        "Start the server on an active Wi-Fi/LAN connection to generate a QR code."
                    )
                },
            )
        # Never encode localhost/127.0.0.1 in the phone QR code
        if "127.0.0.1" in lan_url or "localhost" in lan_url.lower():
            return JSONResponse(
                status_code=409,
                content={"detail": "No active LAN IP address detected for QR code generation."},
            )
        qr = segno.make(lan_url, error="m")
        buf = io.BytesIO()
        qr.save(buf, kind="svg", scale=6, dark="#e5e7eb", light="#14161a", xmldecl=False)
        return Response(
            content=buf.getvalue(),
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/admin/start")
    async def admin_start() -> JSONResponse:
        svc = _svc()
        svc.bind_event_loop(asyncio.get_running_loop())
        try:
            status = svc.start()
        except ServerAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ServerStartError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(status)

    @router.post("/api/admin/stop")
    async def admin_stop() -> JSONResponse:
        svc = _svc()
        return JSONResponse(svc.stop())

    @router.post("/api/admin/folder")
    async def admin_set_folder(payload: FolderPayload) -> JSONResponse:
        svc = _svc()
        try:
            res = svc.set_folder(payload.path)
        except InvalidFolderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({**res, "status": svc.get_status_payload()})

    @router.post("/api/admin/pick-folder")
    async def admin_pick_folder() -> JSONResponse:
        svc = _svc()
        try:
            chosen = await pick_folder_async()
        except PickerUnavailableError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not chosen:
            return JSONResponse({"cancelled": True, "status": svc.get_status_payload()})
        try:
            res = svc.set_folder(chosen)
        except InvalidFolderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"cancelled": False, **res, "status": svc.get_status_payload()})

    @router.post("/api/admin/rescan")
    async def admin_rescan() -> JSONResponse:
        svc = _svc()
        try:
            scan_res = await state.media_service.rescan_async()
        except InvalidFolderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        svc.broadcast_status()
        return JSONResponse(
            {
                "total_videos": len(scan_res.items),
                "warnings": scan_res.warnings[:25],
                "status": svc.get_status_payload(),
            }
        )

    @router.post("/api/admin/regenerate-token")
    async def admin_regenerate_token() -> JSONResponse:
        svc = _svc()
        svc.regenerate_token()
        return JSONResponse({"status": svc.get_status_payload()})

    @router.post("/api/admin/refresh-network")
    async def admin_refresh_network() -> JSONResponse:
        svc = _svc()
        svc.refresh_network(notify=True)
        return JSONResponse({"status": svc.get_status_payload()})

    @router.post("/api/admin/settings")
    async def admin_update_settings(payload: SettingsPayload) -> JSONResponse:
        svc = _svc()
        updates: dict[str, Any] = payload.model_dump(exclude_unset=True)
        svc.update_settings(updates)
        return JSONResponse({"status": svc.get_status_payload()})

    @router.get("/api/admin/firewall")
    async def admin_firewall_status() -> JSONResponse:
        svc = _svc()
        return JSONResponse(svc.get_firewall_status(force_refresh=True))

    @router.post("/api/admin/firewall/allow")
    async def admin_firewall_allow() -> JSONResponse:
        svc = _svc()
        result = request_uac_firewall_allow()
        fw = svc.get_firewall_status(force_refresh=True)
        svc.broadcast_status()
        return JSONResponse({**result, "firewall": fw})

    @router.get("/api/admin/events")
    async def admin_events(request: Request) -> StreamingResponse:
        svc = _svc()
        svc.bind_event_loop(asyncio.get_running_loop())
        queue = svc.subscribe_sse()

        async def _event_stream():  # type: ignore[no-untyped-def]
            try:
                initial = json.dumps(svc.get_status_payload())
                yield f"event: status\ndata: {initial}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        data = await asyncio.wait_for(queue.get(), timeout=15.0)
                    except TimeoutError:
                        # Refresh approximate viewer count & keep SSE alive
                        data = json.dumps(svc.get_status_payload())
                    yield f"event: status\ndata: {data}\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                with contextlib.suppress(Exception):
                    svc.unsubscribe_sse(queue)

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router
