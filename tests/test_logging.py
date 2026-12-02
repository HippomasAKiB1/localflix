"""Tests for token and cookie redaction in logs."""

from __future__ import annotations

import logging

from app.logging_setup import GLOBAL_TOKEN_REDACTOR, RedactingFilter, redact_sensitive_text


def test_redact_sensitive_text() -> None:
    sample = "GET /?t=superSecretToken123 HTTP/1.1 Cookie: localflix_session=abc987"
    redacted = redact_sensitive_text(sample)
    assert "superSecretToken123" not in redacted
    assert "abc987" not in redacted
    assert "[REDACTED]" in redacted


def test_logging_filter_masks_registered_token(caplog) -> None:  # type: ignore[no-untyped-def]
    secret_tok = "tok_9f8e7d6c5b4a3210"
    GLOBAL_TOKEN_REDACTOR.register(secret_tok)
    try:
        logger = logging.getLogger("localflix.test_redaction")
        logger.setLevel(logging.INFO)
        filt = RedactingFilter()
        logger.addFilter(filt)
        with caplog.at_level(logging.INFO, logger="localflix.test_redaction"):
            logger.info("Connecting with %s and query ?t=abc12345", secret_tok)
        assert secret_tok not in caplog.text
        assert "abc12345" not in caplog.text
        assert "[REDACTED]" in caplog.text
    finally:
        GLOBAL_TOKEN_REDACTOR.unregister(secret_tok)
