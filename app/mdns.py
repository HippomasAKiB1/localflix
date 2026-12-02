"""Optional mDNS (zeroconf) publisher for localflix.local with safe fallback."""

from __future__ import annotations

import logging
import socket

logger = logging.getLogger("localflix.mdns")


class MdnsPublisher:
    """Publishes an HTTP service advertisement for <name>.local via optional zeroconf."""

    def __init__(self) -> None:
        self._zc = None
        self._info = None
        self.active_hostname: str | None = None

    def start(self, name: str, ip: str, port: int) -> str | None:
        self.stop()
        try:
            from zeroconf import IPVersion, ServiceInfo, Zeroconf
        except ImportError:
            logger.info("zeroconf is not installed; skipping mDNS advertisement.")
            return None

        clean_name = "".join(ch for ch in name.lower() if ch.isalnum() or ch == "-") or "localflix"
        fqdn = f"{clean_name}.local."
        service_type = "_http._tcp.local."
        try:
            zc = Zeroconf(ip_version=IPVersion.V4Only)
            info = ServiceInfo(
                service_type,
                f"LocalFlix ({clean_name}).{service_type}",
                addresses=[socket.inet_aton(ip)],
                port=port,
                properties={"path": "/"},
                server=fqdn,
            )
            zc.register_service(info)
            self._zc = zc
            self._info = info
            self.active_hostname = f"{clean_name}.local"
            logger.info("mDNS advertised http://%s:%d", self.active_hostname, port)
            return self.active_hostname
        except Exception as exc:  # noqa: BLE001
            logger.warning("mDNS advertisement unavailable (%s); using IP fallback.", exc)
            self.stop()
            return None

    def stop(self) -> None:
        if self._zc is not None:
            try:
                if self._info is not None:
                    self._zc.unregister_service(self._info)
                self._zc.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignoring mDNS shutdown error: %s", exc)
        self._zc = None
        self._info = None
        self.active_hostname = None
