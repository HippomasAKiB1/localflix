"""Tests for LAN detection, virtual adapter filtering, IP range checks, and port scanning."""

from __future__ import annotations

import socket

import pytest

from app import network


def test_ip_range_classification() -> None:
    assert network.is_loopback_ip("127.0.0.1")
    assert network.is_loopback_ip("::1")
    assert network.is_loopback_ip("::ffff:127.0.0.1")
    assert not network.is_loopback_ip("192.168.1.50")

    assert network.is_allowed_lan_ip("127.0.0.1")
    assert network.is_allowed_lan_ip("192.168.1.25")
    assert network.is_allowed_lan_ip("10.0.0.5")
    assert network.is_allowed_lan_ip("172.16.4.12")
    assert network.is_allowed_lan_ip("169.254.10.20")
    assert network.is_allowed_lan_ip("fd12:3456:789a::1")
    assert network.is_allowed_lan_ip("::ffff:192.168.1.25")

    assert not network.is_allowed_lan_ip("8.8.8.8")
    assert not network.is_allowed_lan_ip("1.1.1.1")
    assert not network.is_allowed_lan_ip("93.184.216.34")
    assert not network.is_allowed_lan_ip("2001:4860:4860::8888")
    assert not network.is_allowed_lan_ip("0.0.0.0")
    assert not network.is_allowed_lan_ip("not-an-ip")


def test_windows_ipconfig_parser_prefers_wifi_over_virtual_and_apipa() -> None:
    sample = """
Windows IP Configuration

Ethernet adapter vEthernet (WSL (Hyper-V firewall)):

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 172.25.144.1
   Subnet Mask . . . . . . . . . . . : 255.255.240.0
   Default Gateway . . . . . . . . . :

Wireless LAN adapter Wi-Fi:

   Connection-specific DNS Suffix  . : home
   IPv4 Address. . . . . . . . . . . : 192.168.1.42
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . : 192.168.1.1

Ethernet adapter Ethernet 2:

   Autoconfiguration IPv4 Address. . : 169.254.12.34
   Subnet Mask . . . . . . . . . . . : 255.255.0.0
   Default Gateway . . . . . . . . . :
"""
    parsed = network.parse_windows_ipconfig(sample)
    ranked = sorted(parsed, key=lambda c: -c.score)
    assert ranked[0].ip == "192.168.1.42"
    assert ranked[0].kind == "wifi"
    assert any(c.ip == "172.25.144.1" and c.kind == "virtual" for c in ranked)
    assert any(c.ip == "169.254.12.34" and c.kind == "apipa" for c in ranked)


def test_lan_detection_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(network.sys, "platform", "unknownos")
    monkeypatch.setattr(network, "_udp_probe_ip", lambda: "192.168.43.10")
    monkeypatch.setattr(network, "_hostname_fallback_ips", lambda: [])

    selected, candidates = network.select_best_lan_ip()
    assert selected == "192.168.43.10"
    assert len(candidates) == 1
    assert candidates[0].kind == "fallback"


def test_find_available_port_skips_occupied() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    occupied_port = sock.getsockname()[1]
    try:
        found = network.find_available_port(occupied_port, host="127.0.0.1", max_attempts=10)
        assert found > occupied_port
    finally:
        sock.close()
