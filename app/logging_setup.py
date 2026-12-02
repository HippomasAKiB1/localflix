"""Logging configuration with automatic token, cookie, and credential redaction."""

from __future__ import annotations

import logging
import re
import threading
from typing import Any

_QUERY_TOKEN_RE = re.compile(r"([?&](?:t|token|auth)=)([^&\s\"']+)", re.IGNORECASE)
_HEADER_SECRET_RE = re.compile(
    r"((?:Authorization:\s*Bearer\s+|Cookie:\s*|Set-Cookie:\s*|localflix_session=))([^\s;,\r\n\"']+)",
    re.IGNORECASE,
)


class TokenRedactor:
    """Thread-safe registry of active secret tokens to redact from all logs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._secrets: set[str] = set()

    def register(self, token: str) -> None:
        if token and len(token) >= 8:
            with self._lock:
                self._secrets.add(token)

    def unregister(self, token: str) -> None:
        with self._lock:
            self._secrets.discard(token)

    def snapshot(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._secrets)


GLOBAL_TOKEN_REDACTOR = TokenRedactor()


def redact_sensitive_text(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Strip query tokens, session cookies, and known active tokens from log text."""
    if not text:
        return text
    cleaned = _QUERY_TOKEN_RE.sub(r"\1[REDACTED]", text)
    cleaned = _HEADER_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    secrets_to_mask = extra_secrets or GLOBAL_TOKEN_REDACTOR.snapshot()
    for secret in secrets_to_mask:
        if secret and secret in cleaned:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


class RedactingFilter(logging.Filter):
    """Logging filter that redacts tokens and cookies before formatting."""

    def __init__(self, redactor: TokenRedactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor or GLOBAL_TOKEN_REDACTOR

    def filter(self, record: logging.LogRecord) -> bool:
        secrets_snapshot = self._redactor.snapshot()
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg, secrets_snapshot)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_sensitive_text(v, secrets_snapshot) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                new_args: list[Any] = []
                for arg in record.args:
                    if isinstance(arg, str):
                        new_args.append(redact_sensitive_text(arg, secrets_snapshot))
                    else:
                        new_args.append(arg)
                record.args = tuple(new_args)
        if record.exc_text:
            record.exc_text = redact_sensitive_text(record.exc_text, secrets_snapshot)
        return True


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure LocalFlix and Uvicorn loggers with token redaction."""
    redacting_filter = RedactingFilter()
    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_app_logger = logging.getLogger("localflix")
    root_app_logger.setLevel(level)
    if not root_app_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        handler.addFilter(redacting_filter)
        root_app_logger.addHandler(handler)
    else:
        for handler in root_app_logger.handlers:
            if not any(isinstance(f, RedactingFilter) for f in handler.filters):
                handler.addFilter(redacting_filter)

    if not any(isinstance(f, RedactingFilter) for f in root_app_logger.filters):
        root_app_logger.addFilter(redacting_filter)

    for uvicorn_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(uvicorn_name)
        if not any(isinstance(f, RedactingFilter) for f in uv_logger.filters):
            uv_logger.addFilter(redacting_filter)
        for handler in uv_logger.handlers:
            if not any(isinstance(f, RedactingFilter) for f in handler.filters):
                handler.addFilter(redacting_filter)

    return root_app_logger
