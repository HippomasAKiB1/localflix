"""Optional system tray icon integration (pystray + Pillow) with graceful fallback."""

from __future__ import annotations

import logging
import threading
import webbrowser
from collections.abc import Callable

logger = logging.getLogger("localflix.tray")


class TrayController:
    """Runs an optional desktop tray icon for quick Dashboard access and shutdown."""

    def __init__(self, dashboard_url: str, on_quit: Callable[[], None]) -> None:
        self.dashboard_url = dashboard_url
        self.on_quit = on_quit
        self._icon = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            logger.debug("pystray/Pillow not installed; system tray disabled.")
            return False

        img = Image.new("RGBA", (64, 64), (24, 27, 32, 255))
        draw = ImageDraw.Draw(img)
        draw.polygon([(24, 18), (48, 32), (24, 46)], fill=(224, 82, 82, 255))

        def _open_dash(_icon, _item) -> None:  # type: ignore[no-untyped-def]
            webbrowser.open(self.dashboard_url)

        def _stop_app(icon, _item) -> None:  # type: ignore[no-untyped-def]
            icon.stop()
            self.on_quit()

        menu = pystray.Menu(
            pystray.MenuItem("Open Dashboard", _open_dash, default=True),
            pystray.MenuItem("Stop LocalFlix", _stop_app),
        )
        self._icon = pystray.Icon("localflix", img, "LocalFlix", menu)
        self._thread = threading.Thread(target=self._icon.run, name="localflix-tray", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Tray stop ignored: %s", exc)
            self._icon = None
