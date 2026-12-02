"""Isolated tkinter native folder picker subprocess."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from pathlib import Path


class PickerUnavailableError(RuntimeError):
    """Raised when tkinter or a graphical display is not available."""


def _run_tk_dialog() -> str | None:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    with contextlib.suppress(tk.TclError):
        root.attributes("-topmost", True)
    root.update()
    selected = filedialog.askdirectory(title="Select LocalFlix Media Folder", mustexist=True)
    root.destroy()
    return selected or None


async def pick_folder_async(timeout_seconds: float = 120.0) -> str | None:
    """Launch the folder picker in an isolated subprocess so it never blocks asyncio."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.picker",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise PickerUnavailableError("Folder picker timed out.") from exc

    if proc.returncode != 0:
        err = stderr_b.decode("utf-8", errors="replace").strip()
        raise PickerUnavailableError(
            "Native folder picker could not open in this environment. "
            "Please type or paste the folder path manually."
            + (f" ({err})" if err else "")
        )

    raw = stdout_b.decode("utf-8", errors="replace").strip()
    if not raw:
        return None
    try:
        payload = json.loads(raw)
        path_val = payload.get("path")
        return str(Path(path_val)) if path_val else None
    except ValueError:
        return None


def main() -> int:
    try:
        chosen = _run_tk_dialog()
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps({"path": chosen}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
