"""Optional folder watcher (watchdog) that triggers debounced library rescans."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

logger = logging.getLogger("localflix.watcher")


class FolderWatcher:
    """Watches the selected media root for filesystem changes using optional watchdog."""

    def __init__(self, debounce_seconds: float = 1.5) -> None:
        self.debounce_seconds = debounce_seconds
        self._observer = None
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()

    def start(
        self,
        folder: Path,
        loop: asyncio.AbstractEventLoop,
        on_change_coro: Callable[[], Coroutine[Any, Any, None]],
    ) -> bool:
        self.stop()
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            logger.info("watchdog is not installed; auto-rescan watcher disabled.")
            return False

        watcher = self

        class _DebouncedHandler(FileSystemEventHandler):
            def on_any_event(self, event) -> None:  # type: ignore[no-untyped-def]
                if getattr(event, "is_directory", False):
                    return
                watcher._schedule(loop, on_change_coro)

        try:
            observer = Observer()
            observer.schedule(_DebouncedHandler(), str(folder), recursive=True)
            observer.start()
            self._observer = observer
            logger.info("Folder watcher started for %s", folder.name)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not start folder watcher: %s", exc)
            self.stop()
            return False

    def _schedule(
        self,
        loop: asyncio.AbstractEventLoop,
        on_change_coro: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()

            def fire() -> None:
                if not loop.is_closed():
                    asyncio.run_coroutine_threadsafe(on_change_coro(), loop)

            self._timer = threading.Timer(self.debounce_seconds, fire)
            self._timer.daemon = True
            self._timer.start()

    def stop(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=3.0)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignoring watcher stop error: %s", exc)
            self._observer = None
