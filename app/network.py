"""LAN interface detection, IP range validation, and port availability scanning."""

from __future__ import annotations

import ipaddress
import json
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass

_VIRTUAL_ADAPTER_KEYWORDS: tuple[str, ...] = (
    "vethernet",
    "wsl",
    "hyper-v",
    "docker",
    "vmware",
    "virtualbox",
    "vbox",
    "tailscale",
    "zerotier",
    "wireguard",
    "nordlynx",
    "openvpn",
    "tap-",
    "tun",
    "loopback",
    "pseudo",
    "npcap",
    "teredo",
    "isatap",
    "hamachi",
    "bridge",
)

_WIFI_KEYWORDS: tuple[str, ...] = ("wi-fi", "wifi", "wlan", "wireless", "802.11", "airport")
_HOTSPOT_KEYWORDS: tuple[str, ...] = ("local area connection*", "wi-fi direct", "hotspot", "rndis")
_ETHERNET_KEYWORDS: tuple[str, ...] = ("ethernet", "eth", "en0", "enp", "eno", "lan")


class PortUnavailableError(RuntimeError):
    """Raised when no listening port is available in the configured scan range."""


@dataclass(slots=True)
class NetworkCandidate:
    """A candidate IPv4 address for LAN streaming."""

    ip: str
    interface_name: str
    kind: str  # wifi | ethernet | hotspot | virtual | apipa | fallback | other
    score: int
    has_gateway: bool = False


def _strip_zone_and_brackets(host_or_ip: str) -> str:
    value = host_or_ip.strip()
    if value.startswith("[") and "]" in value:
        value = value[1 : value.index("]")]
    if "%" in value:
        value = value.split("%", 1)[0]
    return value


def parse_ip_address(ip_str: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IPv4 or IPv6 address, unwrapping IPv4-mapped IPv6 addresses."""
    if not ip_str:
        return None
    cleaned = _strip_zone_and_brackets(ip_str)
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def is_loopback_ip(ip_str: str) -> bool:
    """Return True only if ip_str is a loopback address (127.0.0.0/8 or ::1)."""
    addr = parse_ip_address(ip_str)
    return addr is not None and addr.is_loopback


def is_allowed_lan_ip(ip_str: str) -> bool:
    """Return True if client IP is loopback, RFC1918 private, link-local, or IPv6 ULA/link-local.

    Rejects all public internet source IPs.
    """
    addr = parse_ip_address(ip_str)
    if addr is None:
        return False
    if addr.is_unspecified or addr.is_multicast:
        return False

    if isinstance(addr, ipaddress.IPv4Address):
        if addr.is_loopback or addr.is_link_local:
            return True
        rfc1918_nets = (
            ipaddress.IPv4Network("10.0.0.0/8"),
            ipaddress.IPv4Network("172.16.0.0/12"),
            ipaddress.IPv4Network("192.168.0.0/16"),
        )
        return any(addr in net for net in rfc1918_nets)

    # IPv6: ::1, fc00::/7 (ULA), fe80::/10 (link-local)
    if addr.is_loopback or addr.is_link_local:
        return True
    ula_net = ipaddress.IPv6Network("fc00::/7")
    return addr in ula_net


def _classify_adapter(name: str, ip_str: str, has_gateway: bool) -> tuple[str, int]:
    lower = name.lower()
    addr = ipaddress.IPv4Address(ip_str)

    if addr.is_link_local:
        return ("apipa", -150)

    is_virtual = any(kw in lower for kw in _VIRTUAL_ADAPTER_KEYWORDS)
    if is_virtual:
        return ("virtual", -100 + (10 if has_gateway else 0))

    if any(kw in lower for kw in _HOTSPOT_KEYWORDS):
        return ("hotspot", 85 + (15 if has_gateway else 0))

    if any(kw in lower for kw in _WIFI_KEYWORDS):
        return ("wifi", 100 + (20 if has_gateway else 0))

    if any(kw in lower for kw in _ETHERNET_KEYWORDS):
        return ("ethernet", 90 + (20 if has_gateway else 0))

    return ("other", 50 + (20 if has_gateway else 0))


def parse_windows_ipconfig(output: str) -> list[NetworkCandidate]:
    """Parse Windows `ipconfig` text output into ranked NetworkCandidates."""
    candidates: list[NetworkCandidate] = []
    current_adapter = ""
    current_ips: list[str] = []
    has_gateway = False

    def flush() -> None:
        nonlocal current_adapter, current_ips, has_gateway
        for ip_val in current_ips:
            try:
                addr = ipaddress.IPv4Address(ip_val)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_unspecified:
                continue
            kind, score = _classify_adapter(current_adapter, ip_val, has_gateway)
            candidates.append(
                NetworkCandidate(
                    ip=ip_val,
                    interface_name=current_adapter or "Network Adapter",
                    kind=kind,
                    score=score,
                    has_gateway=has_gateway,
                )
            )
        current_ips = []
        has_gateway = False

    header_re = re.compile(r"^[^\s].*?:\s*$")
    ipv4_re = re.compile(r"IPv4[^:]*:\s*([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)", re.IGNORECASE)
    gw_re = re.compile(r"Default Gateway[^:]*:\s*([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)", re.IGNORECASE)

    for line in output.splitlines():
        if header_re.match(line):
            flush()
            current_adapter = line.rstrip().rstrip(":")
            continue
        m_ip = ipv4_re.search(line)
        if m_ip:
            current_ips.append(m_ip.group(1).strip())
            continue
        m_gw = gw_re.search(line)
        if m_gw and m_gw.group(1).strip():
            has_gateway = True

    flush()
    return candidates


def parse_linux_ip_json(output: str) -> list[NetworkCandidate]:
    """Parse `ip -j addr` JSON output on Linux into ranked NetworkCandidates."""
    candidates: list[NetworkCandidate] = []
    try:
        ifaces = json.loads(output)
    except ValueError:
        return candidates
    if not isinstance(ifaces, list):
        return candidates

    for iface in ifaces:
        if not isinstance(iface, dict):
            continue
        ifname = str(iface.get("ifname", "unknown"))
        operstate = str(iface.get("operstate", "")).upper()
        if operstate == "DOWN":
            continue
        for addr_info in iface.get("addr_info", []):
            if addr_info.get("family") != "inet":
                continue
            local_ip = str(addr_info.get("local", ""))
            try:
                addr = ipaddress.IPv4Address(local_ip)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_unspecified:
                continue
            has_gw = addr_info.get("scope") == "global"
            kind, score = _classify_adapter(ifname, local_ip, has_gw)
            candidates.append(
                NetworkCandidate(
                    ip=local_ip,
                    interface_name=ifname,
                    kind=kind,
                    score=score,
                    has_gateway=has_gw,
                )
            )
    return candidates


def _udp_probe_ip() -> str | None:
    """Determine outbound local IPv4 address without sending any packets."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip_str = sock.getsockname()[0]
        addr = ipaddress.IPv4Address(ip_str)
        if not addr.is_loopback and not addr.is_unspecified:
            return ip_str
    except OSError:
        return None
    finally:
        sock.close()
    return None


def _hostname_fallback_ips() -> list[str]:
    ips: list[str] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return ips
    for info in infos:
        ip_str = str(info[4][0])
        try:
            addr = ipaddress.IPv4Address(ip_str)
        except ValueError:
            continue
        if not addr.is_loopback and not addr.is_unspecified and ip_str not in ips:
            ips.append(ip_str)
    return ips


def detect_lan_candidates() -> list[NetworkCandidate]:
    """Detect and rank local LAN IPv4 addresses without hardcoding."""
    candidates: list[NetworkCandidate] = []

    if sys.platform == "win32":
        ipconfig_exe = shutil.which("ipconfig")
        if ipconfig_exe:
            try:
                proc = subprocess.run(
                    [ipconfig_exe],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if proc.stdout:
                    candidates.extend(parse_windows_ipconfig(proc.stdout))
            except (OSError, subprocess.SubprocessError):
                pass
    elif sys.platform.startswith("linux"):
        ip_exe = shutil.which("ip")
        if ip_exe:
            try:
                proc = subprocess.run(
                    [ip_exe, "-j", "addr"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if proc.stdout:
                    candidates.extend(parse_linux_ip_json(proc.stdout))
            except (OSError, subprocess.SubprocessError):
                pass

    if not candidates:
        probe_ip = _udp_probe_ip()
        if probe_ip:
            kind, score = _classify_adapter("Primary Interface", probe_ip, True)
            candidates.append(
                NetworkCandidate(
                    ip=probe_ip,
                    interface_name="Primary Interface",
                    kind="fallback" if kind == "other" else kind,
                    score=score,
                    has_gateway=True,
                )
            )
        for fallback_ip in _hostname_fallback_ips():
            if not any(c.ip == fallback_ip for c in candidates):
                kind, score = _classify_adapter("Host Interface", fallback_ip, False)
                candidates.append(
                    NetworkCandidate(
                        ip=fallback_ip,
                        interface_name="Host Interface",
                        kind="fallback" if kind == "other" else kind,
                        score=score,
                        has_gateway=False,
                    )
                )

    # Deduplicate by IP keeping highest score
    best_by_ip: dict[str, NetworkCandidate] = {}
    for cand in candidates:
        prev = best_by_ip.get(cand.ip)
        if prev is None or cand.score > prev.score:
            best_by_ip[cand.ip] = cand

    ranked = sorted(best_by_ip.values(), key=lambda c: (-c.score, c.ip))
    return ranked


def select_best_lan_ip(
    preferred_ip: str | None = None,
) -> tuple[str | None, list[NetworkCandidate]]:
    """Return the selected LAN IPv4 address and all detected candidates."""
    candidates = detect_lan_candidates()
    if preferred_ip and any(c.ip == preferred_ip for c in candidates):
        return preferred_ip, candidates
    # Prefer non-APIPA, non-virtual if available
    non_virtual = [c for c in candidates if c.kind not in ("virtual", "apipa")]
    if non_virtual:
        return non_virtual[0].ip, candidates
    if candidates:
        return candidates[0].ip, candidates
    return None, []


def is_port_available(port: int, host: str = "0.0.0.0") -> bool:
    """Return True if TCP port can be bound on host."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def find_available_port(
    preferred_port: int,
    host: str = "0.0.0.0",
    max_attempts: int = 50,
    exclude: set[int] | None = None,
) -> int:
    """Find preferred_port or scan upward for the first available TCP port."""
    excluded = exclude or set()
    port = preferred_port
    for _ in range(max_attempts):
        if port > 65535:
            break
        if port not in excluded and is_port_available(port, host=host):
            return port
        port += 1
    raise PortUnavailableError(
        f"No available port found starting at {preferred_port} (checked {max_attempts} ports)."
    )
