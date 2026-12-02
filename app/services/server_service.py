"""Server lifecycle, SSE live status broadcasting, and shared application state."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import uvicorn

from app.config import AppConfig, ConfigStore
from app.ffmpeg_helper import ffmpeg_path, ffprobe_path
from app.firewall import inspect_windows_firewall
from app.mdns import MdnsPublisher
from app.network import (
    NetworkCandidate,
    PortUnavailableError,
    find_available_port,
    select_best_lan_ip,
)
from app.scanner import InvalidFolderError
from app.security import HostValidator, SessionManager, TokenRateLimiter
from app.services.media_service import MediaService
from app.watcher import FolderWatcher

logger = logging.getLogger("localflix.server_service")


class ServerAlreadyRunningError(RuntimeError):
    """Raised on double-start attempts while the LAN server is active."""


class ServerStartError(RuntimeError):
    """Raised when the LAN server cannot start (missing folder, port conflict, etc.)."""


class LocalFlixState:
    """Shared thread-safe runtime state used by both Admin and Media servers."""

    def __init__(self, config_store: ConfigStore | None = None) -> None:
        self.config_store = config_store or ConfigStore()
        self.config: AppConfig = self.config_store.load()
        self.install_secret: bytes = self.config_store.get_or_create_install_secret()
        self.media_service = MediaService(self.config, self.install_secret)
        self.session_manager = SessionManager()
        self.rate_limiter = TokenRateLimiter(
            max_attempts=self.config.rate_limit_max_attempts,
            window_seconds=self.config.rate_limit_window_seconds,
        )
        self.host_validator = HostValidator(
            enabled=self.config.host_check_enabled,
            mdns_hostname=self.config.mdns_name if self.config.enable_mdns else None,
        )
        self.server_service: ServerService | None = None


class ServerService:
    """Manages start/stop of the LAN Uvicorn server, network refresh, and SSE updates."""

    def __init__(
        self,
        state: LocalFlixState,
        media_app_factory: Callable[[LocalFlixState], Any],
        *,
        admin_port: int = 8079,
    ) -> None:
        self.state = state
        self._media_app_factory = media_app_factory
        self.admin_port = admin_port

        self._lock = threading.RLock()
        self._uvicorn_server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._actual_port: int | None = None
        self._selected_ip: str | None = None
        self._candidates: list[NetworkCandidate] = []
        self._last_error: str | None = None
        self._mdns = MdnsPublisher()
        self._watcher = FolderWatcher()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sse_subscribers: set[asyncio.Queue[str]] = set()
        self._sse_lock = threading.Lock()
        self._firewall_cache: dict[str, Any] | None = None
        self._firewall_cache_ts: float = 0.0

        self.refresh_network(notify=False)

    def bind_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def actual_port(self) -> int | None:
        with self._lock:
            return self._actual_port

    def refresh_network(self, *, notify: bool = True) -> list[NetworkCandidate]:
        selected, candidates = select_best_lan_ip(self.state.config.preferred_ip)
        with self._lock:
            self._selected_ip = selected
            self._candidates = candidates
            lan_ips = {c.ip for c in candidates}
            self.state.host_validator.update(
                enabled=self.state.config.host_check_enabled,
                lan_ips=lan_ips,
                mdns_hostname=(
                    self._mdns.active_hostname
                    or (self.state.config.mdns_name if self.state.config.enable_mdns else None)
                ),
            )
        if notify:
            self.broadcast_status()
        return candidates

    def set_folder(self, folder_path: str) -> dict[str, Any]:
        cleaned = folder_path.strip()
        if not cleaned:
            raise InvalidFolderError("No folder selected.")
        p = Path(cleaned).expanduser()
        if not p.exists() or not p.is_dir():
            raise InvalidFolderError("Selected folder does not exist or is not a directory.")

        resolved_str = str(p.resolve())
        cfg = self.state.config.model_copy(update={"media_root": resolved_str})
        self.state.config = cfg
        self.state.config_store.save(cfg)
        self.state.media_service.update_config(cfg)

        scan_res = self.state.media_service.rescan_sync()
        with self._lock:
            self._last_error = None
        self._restart_watcher_if_needed()
        self.broadcast_status()
        return {
            "folder": resolved_str,
            "total_videos": len(scan_res.items),
            "warnings": scan_res.warnings[:15],
        }

    def update_settings(self, updates: dict[str, Any]) -> AppConfig:
        cfg_data = self.state.config.model_dump()
        for key in (
            "preferred_port",
            "preferred_ip",
            "allow_downloads",
            "enable_mdns",
            "mdns_name",
            "enable_watcher",
            "enable_ffmpeg_transcode",
            "video_extensions",
            "subtitle_extensions",
            "language",
        ):
            if key in updates and updates[key] is not None:
                cfg_data[key] = updates[key]
        new_cfg = AppConfig.model_validate(cfg_data)
        self.state.config = new_cfg
        self.state.config_store.save(new_cfg)
        self.state.media_service.update_config(new_cfg)
        self.refresh_network(notify=False)
        self._restart_watcher_if_needed()
        if self.is_running:
            if new_cfg.enable_mdns and self._selected_ip and self._actual_port:
                self._mdns.start(new_cfg.mdns_name, self._selected_ip, self._actual_port)
            else:
                self._mdns.stop()
        self.broadcast_status()
        return new_cfg

    def _restart_watcher_if_needed(self) -> None:
        self._watcher.stop()
        if (
            self.is_running
            and self.state.config.enable_watcher
            and self.state.media_service.media_root is not None
            and self._loop is not None
        ):
            root = self.state.media_service.media_root

            async def _on_fs_change() -> None:
                with contextlib.suppress(InvalidFolderError):
                    await self.state.media_service.rescan_async()
                    self.broadcast_status()

            self._watcher.start(root, self._loop, _on_fs_change)

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._running:
                raise ServerAlreadyRunningError(
                    f"Server is already running on port {self._actual_port}."
                )

        if not self.state.config.media_root:
            msg = "No folder selected. Choose a media folder before starting the server."
            self._set_error(msg)
            raise ServerStartError(msg)

        try:
            self.state.media_service.rescan_sync()
        except InvalidFolderError as exc:
            self._set_error(str(exc))
            raise ServerStartError(str(exc)) from exc

        self.refresh_network(notify=False)
        try:
            port = find_available_port(
                self.state.config.preferred_port,
                host="0.0.0.0",
                max_attempts=50,
                exclude={self.admin_port},
            )
        except PortUnavailableError as exc:
            msg = (
                f"Port {self.state.config.preferred_port} and nearby ports are unavailable. "
                "Try another port in Settings."
            )
            self._set_error(msg)
            raise ServerStartError(msg) from exc

        media_app = self._media_app_factory(self.state)
        uv_config = uvicorn.Config(
            media_app,
            host="0.0.0.0",
            port=port,
            log_level="warning",
            access_log=False,
        )
        uv_server = uvicorn.Server(uv_config)
        # Prevent Uvicorn from overriding the main process signal handlers
        uv_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        started_event = threading.Event()
        startup_error: list[BaseException] = []

        def _serve() -> None:
            try:
                orig_startup = uv_server.startup

                async def _wrapped_startup(sockets=None):  # type: ignore[no-untyped-def]
                    await orig_startup(sockets=sockets)
                    started_event.set()

                uv_server.startup = _wrapped_startup  # type: ignore[method-assign]
                uv_server.run()
            except BaseException as exc:  # noqa: BLE001
                startup_error.append(exc)
                started_event.set()

        thread = threading.Thread(target=_serve, name="localflix-media-server", daemon=True)
        thread.start()
        started_event.wait(timeout=5.0)

        if startup_error or not uv_server.started:
            with contextlib.suppress(Exception):
                uv_server.should_exit = True
                thread.join(timeout=2.0)
            msg = "Could not start media server on 0.0.0.0 (port or permission issue)."
            self._set_error(msg)
            raise ServerStartError(msg)

        with self._lock:
            self._uvicorn_server = uv_server
            self._thread = thread
            self._running = True
            self._actual_port = port
            self._last_error = None

        if self.state.config.enable_mdns and self._selected_ip:
            mdns_host = self._mdns.start(self.state.config.mdns_name, self._selected_ip, port)
            if mdns_host:
                self.state.host_validator.update(mdns_hostname=mdns_host)

        self._restart_watcher_if_needed()
        self.broadcast_status()
        logger.info("LAN media server started on 0.0.0.0:%d", port)
        return self.get_status_payload()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            uv_server = self._uvicorn_server
            thread = self._thread
            self._uvicorn_server = None
            self._thread = None
            self._running = False
            self._actual_port = None

        self._watcher.stop()
        self._mdns.stop()

        if uv_server is not None:
            uv_server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

        self.broadcast_status()
        logger.info("LAN media server stopped.")
        return self.get_status_payload()

    def regenerate_token(self) -> str:
        new_token = self.state.session_manager.regenerate_token()
        self.broadcast_status()
        return new_token

    def _set_error(self, msg: str) -> None:
        with self._lock:
            self._last_error = msg
        self.broadcast_status()

    def get_lan_url(self, *, include_token: bool = False) -> str | None:
        with self._lock:
            if not self._running or not self._selected_ip or not self._actual_port:
                return None
            base = f"http://{self._selected_ip}:{self._actual_port}"
        if include_token:
            return f"{base}/?t={self.state.session_manager.token}"
        return base

    def get_firewall_status(self, *, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if (
                not force_refresh
                and self._firewall_cache is not None
                and (now - self._firewall_cache_ts) < 15.0
            ):
                return self._firewall_cache
        status = inspect_windows_firewall()
        with self._lock:
            self._firewall_cache = status
            self._firewall_cache_ts = now
        return status

    def get_status_payload(self, *, refresh_firewall: bool = False) -> dict[str, Any]:
        with self._lock:
            running = self._running
            media_port = self._actual_port
            selected_ip = self._selected_ip
            candidates = [
                {
                    "ip": c.ip,
                    "interface_name": c.interface_name,
                    "kind": c.kind,
                    "score": c.score,
                    "has_gateway": c.has_gateway,
                }
                for c in self._candidates
            ]
            last_error = self._last_error
            mdns_host = self._mdns.active_hostname

        cfg = self.state.config
        token = self.state.session_manager.token
        localhost_admin_url = f"http://127.0.0.1:{self.admin_port}/admin"
        localhost_viewer_url = (
            f"http://127.0.0.1:{media_port}/?t={token}" if running and media_port else None
        )
        lan_url = (
            f"http://{selected_ip}:{media_port}" if running and selected_ip and media_port else None
        )
        lan_url_with_token = f"{lan_url}/?t={token}" if lan_url else None
        mdns_url = (
            f"http://{mdns_host}:{media_port}/?t={token}"
            if running and mdns_host and media_port
            else None
        )

        return {
            "running": running,
            "admin_port": self.admin_port,
            "media_port": media_port,
            "preferred_port": cfg.preferred_port,
            "localhost_admin_url": localhost_admin_url,
            "localhost_viewer_url": localhost_viewer_url,
            "selected_ip": selected_ip,
            "lan_url": lan_url,
            "lan_url_with_token": lan_url_with_token,
            "mdns_url": mdns_url,
            "network_candidates": candidates,
            "media_root": cfg.media_root,
            "library_stats": self.state.media_service.get_stats(),
            "approximate_viewers": self.state.session_manager.approximate_active_viewers(),
            "ffmpeg_available": ffmpeg_path() is not None,
            "ffprobe_available": ffprobe_path() is not None,
            "firewall": self.get_firewall_status(force_refresh=refresh_firewall),
            "settings": {
                "preferred_port": cfg.preferred_port,
                "preferred_ip": cfg.preferred_ip,
                "allow_downloads": cfg.allow_downloads,
                "enable_mdns": cfg.enable_mdns,
                "mdns_name": cfg.mdns_name,
                "enable_watcher": cfg.enable_watcher,
                "enable_ffmpeg_transcode": cfg.enable_ffmpeg_transcode,
                "video_extensions": cfg.video_extensions,
                "subtitle_extensions": cfg.subtitle_extensions,
                "language": cfg.language,
            },
            "last_error": last_error,
            "timestamp": time.time(),
        }

    def subscribe_sse(self) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=16)
        with self._sse_lock:
            self._sse_subscribers.add(q)
        return q

    def unsubscribe_sse(self, q: asyncio.Queue[str]) -> None:
        with self._sse_lock:
            self._sse_subscribers.discard(q)

    def broadcast_status(self) -> None:
        payload = json.dumps(self.get_status_payload())
        with self._sse_lock:
            subs = list(self._sse_subscribers)
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _push_all() -> None:
            for q in subs:
                if q.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        q.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(payload)

        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_push_all)
