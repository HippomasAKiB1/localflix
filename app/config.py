"""Configuration models, defaults, and persistent local settings store."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

DEFAULT_VIDEO_EXTENSIONS: tuple[str, ...] = (
    ".mp4",
    ".mkv",
    ".avi",
    ".mov",
    ".webm",
    ".m4v",
    ".mpg",
    ".mpeg",
    ".ts",
    ".3gp",
)

DEFAULT_SUBTITLE_EXTENSIONS: tuple[str, ...] = (".srt", ".vtt")

MIN_CHUNK_SIZE = 64 * 1024
MAX_CHUNK_SIZE = 2 * 1024 * 1024
DEFAULT_CHUNK_SIZE = 512 * 1024


def normalize_ext_list(exts: list[str]) -> list[str]:
    """Normalize file extensions to lowercase with a leading dot."""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in exts:
        ext = raw.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = f".{ext}"
        if ext not in seen:
            seen.add(ext)
            normalized.append(ext)
    return normalized


class AppConfig(BaseModel):
    """Runtime and persisted configuration for LocalFlix."""

    media_root: str | None = None
    preferred_port: int = Field(default=8080, ge=1024, le=65535)
    admin_port: int = Field(default=8079, ge=1024, le=65535)
    preferred_ip: str | None = None
    video_extensions: list[str] = Field(default_factory=lambda: list(DEFAULT_VIDEO_EXTENSIONS))
    subtitle_extensions: list[str] = Field(
        default_factory=lambda: list(DEFAULT_SUBTITLE_EXTENSIONS)
    )
    chunk_size_bytes: int = Field(default=DEFAULT_CHUNK_SIZE, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE)
    allow_downloads: bool = False
    enable_mdns: bool = False
    mdns_name: str = "localflix"
    enable_watcher: bool = False
    enable_ffmpeg_transcode: bool = False
    max_subtitle_bytes: int = Field(default=5 * 1024 * 1024, ge=65536, le=20 * 1024 * 1024)
    host_check_enabled: bool = True
    rate_limit_max_attempts: int = Field(default=10, ge=1, le=200)
    rate_limit_window_seconds: int = Field(default=60, ge=5, le=3600)
    language: str = "en"

    @field_validator("video_extensions", "subtitle_extensions", mode="before")
    @classmethod
    def _clean_extensions(cls, value: list[str]) -> list[str]:
        return normalize_ext_list(list(value))

    @field_validator("mdns_name")
    @classmethod
    def _clean_mdns_name(cls, value: str) -> str:
        cleaned = "".join(ch for ch in value.strip().lower() if ch.isalnum() or ch == "-")
        return cleaned or "localflix"

    @field_validator("media_root")
    @classmethod
    def _clean_media_root(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


def default_data_dir() -> Path:
    """Return the local data directory for config and per-install secret."""
    env_dir = os.environ.get("LOCALFLIX_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    project_local = Path(__file__).resolve().parent.parent / ".localflix"
    return project_local


class ConfigStore:
    """Thread-safe atomic persistence for AppConfig and per-install HMAC secret."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = (data_dir or default_data_dir()).resolve()
        self.config_path = self.data_dir / "config.json"
        self.secret_path = self.data_dir / "secret.key"

    def ensure_dir(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def load(self) -> AppConfig:
        if not self.config_path.exists():
            return AppConfig()
        try:
            raw = self.config_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            return AppConfig.model_validate(data)
        except (OSError, ValueError, TypeError):
            return AppConfig()

    def save(self, config: AppConfig) -> None:
        self.ensure_dir()
        tmp_path = self.data_dir / f".config.{secrets.token_hex(6)}.tmp"
        payload = json.dumps(config.model_dump(), indent=2, ensure_ascii=False)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.config_path)

    def get_or_create_install_secret(self) -> bytes:
        self.ensure_dir()
        if self.secret_path.exists():
            try:
                raw_hex = self.secret_path.read_text(encoding="utf-8").strip()
                secret = bytes.fromhex(raw_hex)
                if len(secret) >= 32:
                    return secret
            except (OSError, ValueError):
                pass
        secret = secrets.token_bytes(32)
        tmp_path = self.data_dir / f".secret.{secrets.token_hex(6)}.tmp"
        tmp_path.write_text(secret.hex(), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, self.secret_path)
        return secret
