"""PyInstaller build script for packaging LocalFlix as a Windows executable."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def main() -> int:
    pyinstaller = shutil.which("pyinstaller")
    if not pyinstaller:
        print(
            "PyInstaller is not installed in the active environment.\n"
            "Install it inside .venv with:\n"
            "  .\\.venv\\Scripts\\python.exe -m pip install pyinstaller",
            file=sys.stderr,
        )
        return 1

    sep = ";" if sys.platform == "win32" else ":"
    static_src = ROOT_DIR / "app" / "static"
    cmd = [
        pyinstaller,
        "--noconfirm",
        "--clean",
        "--name",
        "LocalFlix",
        "--onedir",
        "--add-data",
        f"{static_src}{sep}app/static",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        str(ROOT_DIR / "run.py"),
    ]
    print("Running:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR), check=False)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
