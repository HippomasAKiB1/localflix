"""Safe launcher for LocalFlix with automatic local .venv bootstrap and CLI flags."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent


def _in_virtualenv() -> bool:
    return sys.prefix != sys.base_prefix


def _venv_python_path(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def ensure_local_venv_and_reexec() -> None:
    """Create/use a local .venv and install pinned dependencies there if not already in a venv."""
    if getattr(sys, "frozen", False):
        return
    if os.environ.get("LOCALFLIX_SKIP_VENV") == "1":
        return
    if _in_virtualenv():
        return

    venv_dir = ROOT_DIR / ".venv"
    venv_py = _venv_python_path(venv_dir)
    if not venv_py.exists():
        print("[LocalFlix] Creating local virtual environment in .venv ...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)

    probe = subprocess.run(
        [str(venv_py), "-c", "import fastapi, uvicorn, pydantic, segno"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        req_file = ROOT_DIR / "requirements.txt"
        print("[LocalFlix] Installing dependencies into local .venv ...")
        subprocess.run(
            [str(venv_py), "-m", "pip", "install", "-r", str(req_file)],
            check=True,
        )

    proc = subprocess.run([str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]], check=False)
    raise SystemExit(proc.returncode)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="localflix",
        description="LocalFlix — Self-hosted local-network video streaming server.",
    )
    parser.add_argument(
        "--folder",
        type=str,
        default=None,
        help="Path to the media folder to share on your local Wi-Fi.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Preferred port for the LAN media server (default: 8080, scans upward on conflict).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the Host Dashboard in your browser.",
    )
    parser.add_argument(
        "--host-check",
        choices=["on", "off"],
        default="on",
        help="Host-header DNS-rebinding protection (dev only: 'off' weakens security).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    ensure_local_venv_and_reexec()
    args = parse_args(argv)

    import uvicorn

    from app.logging_setup import configure_logging
    from app.main import create_admin_app, create_media_app
    from app.network import find_available_port
    from app.scanner import InvalidFolderError
    from app.services.server_service import (
        LocalFlixState,
        ServerAlreadyRunningError,
        ServerService,
        ServerStartError,
    )
    from app.tray import TrayController

    logger = configure_logging()
    state = LocalFlixState()

    if args.host_check == "off":
        logger.warning(
            "SECURITY WARNING: --host-check off disables DNS-rebinding Host validation (dev only)."
        )
        state.config = state.config.model_copy(update={"host_check_enabled": False})
        state.host_validator.update(enabled=False)

    preferred_media_port = args.port or state.config.preferred_port
    if args.port is not None:
        state.config = state.config.model_copy(update={"preferred_port": args.port})
        state.config_store.save(state.config)

    admin_port = find_available_port(
        state.config.admin_port,
        host="127.0.0.1",
        max_attempts=50,
        exclude={preferred_media_port},
    )
    svc = ServerService(state, create_media_app, admin_port=admin_port)
    state.server_service = svc

    if args.folder:
        try:
            svc.set_folder(args.folder)
        except InvalidFolderError as exc:
            logger.error("Invalid --folder path: %s", exc)
            return 2

    if state.config.media_root:
        try:
            status = svc.start()
            print(f"[LocalFlix] Streaming active on {status['lan_url_with_token']}")
        except (ServerStartError, ServerAlreadyRunningError) as exc:
            logger.warning("Could not auto-start LAN server: %s", exc)

    admin_url = f"http://127.0.0.1:{admin_port}/admin"
    print(f"[LocalFlix] Host Dashboard: {admin_url}")
    print("[LocalFlix] Press Ctrl+C to stop cleanly.")

    admin_app = create_admin_app(state)
    uv_config = uvicorn.Config(
        admin_app,
        host="127.0.0.1",
        port=admin_port,
        log_level="warning",
        access_log=False,
    )
    admin_server = uvicorn.Server(uv_config)

    def _shutdown_all() -> None:
        svc.stop()
        admin_server.should_exit = True

    tray = TrayController(admin_url, _shutdown_all)
    tray.start()

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(admin_url)).start()

    try:
        admin_server.run()
    except KeyboardInterrupt:
        pass
    finally:
        tray.stop()
        svc.stop()
        # Brief pause so background threads finish closing sockets
        time.sleep(0.05)
        print("[LocalFlix] Stopped cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
