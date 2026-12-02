"""Opt-in Windows Defender Firewall inspection and UAC-prompted rule helper."""

from __future__ import annotations

import ctypes
import logging
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger("localflix.firewall")

FIREWALL_RULE_NAME = "LocalFlix Media Server (Private)"


def build_firewall_netsh_args(program_path: str | None = None) -> list[str]:
    """Return exact netsh argument list scoped to Private profile and the Python/LocalFlix exe."""
    exe = str(Path(program_path or sys.executable).resolve())
    return [
        "advfirewall",
        "firewall",
        "add",
        "rule",
        f"name={FIREWALL_RULE_NAME}",
        "dir=in",
        "action=allow",
        f"program={exe}",
        "profile=private",
        "protocol=TCP",
        "enable=yes",
    ]


def format_firewall_command(program_path: str | None = None) -> str:
    """Format the exact transparent command shown to the user before any UAC prompt."""
    args = build_firewall_netsh_args(program_path)
    quoted = [f'"{a}"' if " " in a else a for a in args]
    return "netsh " + " ".join(quoted)


def inspect_windows_firewall(program_path: str | None = None) -> dict[str, Any]:
    """Inspect Windows Firewall Private profile status without modifying anything."""
    command_str = format_firewall_command(program_path)
    if sys.platform != "win32":
        return {
            "supported": False,
            "rule_present": None,
            "likely_blocking": False,
            "command": command_str,
            "message": "Windows Firewall helper is only applicable on Windows.",
        }

    netsh_exe = shutil.which("netsh")
    if not netsh_exe:
        return {
            "supported": False,
            "rule_present": None,
            "likely_blocking": False,
            "command": command_str,
            "message": "Could not locate netsh.exe to inspect Windows Firewall rules.",
        }

    exe_norm = str(Path(program_path or sys.executable).resolve()).lower()
    rule_present = False
    private_enabled = True
    try:
        state_proc = subprocess.run(
            [netsh_exe, "advfirewall", "show", "privateprofile", "state"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if state_proc.stdout and "off" in state_proc.stdout.lower():
            private_enabled = False

        rule_proc = subprocess.run(
            [netsh_exe, "advfirewall", "firewall", "show", "rule", f"name={FIREWALL_RULE_NAME}"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if rule_proc.returncode == 0 and rule_proc.stdout:
            out_lower = rule_proc.stdout.lower()
            if "allow" in out_lower and exe_norm in out_lower:
                rule_present = True
    except (OSError, subprocess.SubprocessError):
        return {
            "supported": True,
            "rule_present": False,
            "likely_blocking": True,
            "command": command_str,
            "message": "Could not verify Windows Firewall rule; phone connections may be blocked.",
        }

    likely_blocking = private_enabled and not rule_present
    msg = (
        "Private-network allow rule is configured for LocalFlix."
        if rule_present
        else (
            "Windows Firewall may block incoming connections from your phone on Private Wi-Fi. "
            "You can allow LocalFlix explicitly with the UAC button below."
            if likely_blocking
            else "Windows Private Firewall is currently off."
        )
    )
    return {
        "supported": True,
        "rule_present": rule_present,
        "likely_blocking": likely_blocking,
        "command": command_str,
        "message": msg,
    }


def request_uac_firewall_allow(program_path: str | None = None) -> dict[str, Any]:
    """Prompt Windows UAC elevation to run the exact netsh rule command after user consent."""
    if sys.platform != "win32":
        return {"ok": False, "message": "Windows Firewall helper only runs on Windows."}

    netsh_exe = shutil.which("netsh")
    if not netsh_exe:
        return {"ok": False, "message": "Could not locate netsh.exe."}

    args = build_firewall_netsh_args(program_path)
    params = " ".join(f'"{a}"' if " " in a else a for a in args)

    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    ret = shell32.ShellExecuteW(None, "runas", netsh_exe, params, None, 1)
    if ret <= 32:
        return {
            "ok": False,
            "message": (
                "UAC prompt was cancelled or blocked. You can run the command manually in an "
                "Administrator terminal."
            ),
        }
    return {
        "ok": True,
        "message": (
            "Windows UAC prompt launched to add the Private-network rule. "
            "Refresh firewall status after approving."
        ),
    }
