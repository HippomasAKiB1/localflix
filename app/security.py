"""Security layer: tokens, HttpOnly cookies, IP/Host guards, rate limiting, and headers."""

from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urlencode

from fastapi import Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.logging_setup import GLOBAL_TOKEN_REDACTOR
from app.network import is_allowed_lan_ip, is_loopback_ip

SESSION_COOKIE_NAME = "localflix_session"

STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


class SessionManager:
    """Manages the 256-bit session token, active viewer cookies, and approximate viewer count."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._token: str = ""
        self._token_bytes: bytes = b""
        self._recent_sessions: dict[str, float] = {}
        self.regenerate_token()

    @property
    def token(self) -> str:
        with self._lock:
            return self._token

    def regenerate_token(self) -> str:
        new_token = secrets.token_urlsafe(32)  # 256 bits of entropy
        GLOBAL_TOKEN_REDACTOR.register(new_token)
        with self._lock:
            self._token = new_token
            self._token_bytes = new_token.encode("utf-8")
            self._recent_sessions.clear()
        return new_token

    def verify_token(self, candidate: str | None) -> bool:
        if not candidate:
            return False
        with self._lock:
            expected = self._token_bytes
        return hmac.compare_digest(candidate.encode("utf-8"), expected)

    def create_session_cookie_value(self) -> str:
        nonce = secrets.token_urlsafe(16)
        with self._lock:
            key = self._token_bytes
        sig = hmac.new(key, nonce.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{nonce}.{sig}"

    def verify_session_cookie(self, cookie_val: str | None) -> str | None:
        """Return session nonce if valid for current token, otherwise None."""
        if not cookie_val or "." not in cookie_val:
            return None
        nonce, sig = cookie_val.split(".", 1)
        if not nonce or not sig:
            return None
        with self._lock:
            key = self._token_bytes
        expected_sig = hmac.new(key, nonce.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, expected_sig):
            return nonce
        return None

    def record_viewer_activity(self, session_nonce: str, client_ip: str) -> None:
        now = time.monotonic()
        key = f"{client_ip}:{session_nonce}"
        with self._lock:
            self._recent_sessions[key] = now
            self._prune_locked(now)

    def approximate_active_viewers(self, ttl_seconds: float = 300.0) -> int:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now, ttl_seconds=ttl_seconds)
            return len(self._recent_sessions)

    def _prune_locked(self, now: float, ttl_seconds: float = 300.0) -> None:
        expired = [k for k, ts in self._recent_sessions.items() if now - ts > ttl_seconds]
        for k in expired:
            del self._recent_sessions[k]


class TokenRateLimiter:
    """Bounded per-IP sliding-window rate limiter for failed token attempts."""

    def __init__(
        self,
        max_attempts: int = 10,
        window_seconds: int = 60,
        max_tracked_ips: int = 2048,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.max_tracked_ips = max_tracked_ips
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}

    def is_blocked(self, client_ip: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            dq = self._failures.get(client_ip)
            if not dq:
                return False, 0
            cutoff = now - self.window_seconds
            while dq and dq[0] < cutoff:
                dq.popleft()
            if not dq:
                del self._failures[client_ip]
                return False, 0
            if len(dq) >= self.max_attempts:
                retry_after = max(1, int(self.window_seconds - (now - dq[0])) + 1)
                return True, retry_after
            return False, 0

    def record_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            if client_ip not in self._failures and len(self._failures) >= self.max_tracked_ips:
                # Evict oldest entry to keep memory bounded
                oldest_ip = next(iter(self._failures))
                del self._failures[oldest_ip]
            dq = self._failures.setdefault(client_ip, deque())
            cutoff = now - self.window_seconds
            while dq and dq[0] < cutoff:
                dq.popleft()
            dq.append(now)

    def clear_ip(self, client_ip: str) -> None:
        with self._lock:
            self._failures.pop(client_ip, None)


@dataclass(slots=True)
class HostValidator:
    """Validates HTTP Host header against known local and LAN hosts (DNS-rebinding defense)."""

    enabled: bool = True
    mdns_hostname: str | None = None
    lan_ips: set[str] = field(default_factory=set)
    extra_allowed_hosts: set[str] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def update(
        self,
        *,
        enabled: bool | None = None,
        lan_ips: set[str] | None = None,
        mdns_hostname: str | None = None,
    ) -> None:
        with self._lock:
            if enabled is not None:
                self.enabled = enabled
            if lan_ips is not None:
                self.lan_ips = set(lan_ips)
            if mdns_hostname is not None:
                self.mdns_hostname = mdns_hostname

    @staticmethod
    def extract_hostname(host_header: str) -> str:
        raw = host_header.strip().lower()
        if not raw:
            return ""
        if raw.startswith("["):
            end_bracket = raw.find("]")
            if end_bracket == -1:
                return ""
            return raw[1:end_bracket]
        if ":" in raw:
            # IPv4/hostname with optional :port
            return raw.split(":", 1)[0]
        return raw

    def is_allowed(self, host_header: str | None) -> bool:
        with self._lock:
            if not self.enabled:
                return True
            if not host_header:
                return False
            hostname = self.extract_hostname(host_header)
            if not hostname:
                return False

            allowed = {"localhost", "127.0.0.1", "::1"}
            allowed.update(ip.lower() for ip in self.lan_ips)
            allowed.update(h.lower() for h in self.extra_allowed_hosts)
            if self.mdns_hostname:
                allowed.add(self.mdns_hostname.lower())
                if not self.mdns_hostname.lower().endswith(".local"):
                    allowed.add(f"{self.mdns_hostname.lower()}.local")

            if hostname in allowed:
                return True

            # Also allow valid private/link-local IP literals matching local server binding
            try:
                addr = ipaddress.ip_address(hostname)
                if str(addr) in allowed:
                    return True
            except ValueError:
                pass

            return False


def get_client_ip(request: Request) -> str:
    """Return the direct TCP peer IP (never trusting spoofable X-Forwarded-For headers)."""
    if request.client and request.client.host:
        return request.client.host
    return ""


def apply_security_headers(response: Response) -> None:
    """Attach mandatory security headers (no CORS, strict CSP, no-referrer, nosniff)."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Content-Security-Policy", STRICT_CSP)


class LocalFlixSecurityMiddleware(BaseHTTPMiddleware):
    """Enforces private-IP filtering, Host validation, loopback admin isolation, and CSP."""

    def __init__(
        self,
        app,  # type: ignore[no-untyped-def]
        *,
        host_validator: HostValidator,
        allow_admin_routes: bool = True,
    ) -> None:
        super().__init__(app)
        self.host_validator = host_validator
        self.allow_admin_routes = allow_admin_routes

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        client_ip = get_client_ip(request)

        # 1. Reject any public / non-LAN source IP
        if not is_allowed_lan_ip(client_ip):
            resp = JSONResponse(
                status_code=403,
                content={"detail": "Access restricted to local network devices only."},
            )
            apply_security_headers(resp)
            return resp

        # 2. Enforce Host header check (DNS-rebinding protection)
        host_header = request.headers.get("host")
        if not self.host_validator.is_allowed(host_header):
            resp = JSONResponse(
                status_code=403,
                content={"detail": "Invalid or unrecognized Host header."},
            )
            apply_security_headers(resp)
            return resp

        # 3. Enforce Admin role separation (loopback ONLY)
        path = request.url.path
        is_admin_path = (
            path == "/admin" or path.startswith("/admin/") or path.startswith("/api/admin")
        )
        if is_admin_path and (not self.allow_admin_routes or not is_loopback_ip(client_ip)):
            resp = JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "Admin controls are only accessible from this computer (localhost)."
                    )
                },
            )
            apply_security_headers(resp)
            return resp

        response = await call_next(request)
        apply_security_headers(response)
        return response


def build_clean_redirect_url(request: Request) -> str:
    """Return request path + non-token query params for clean token-free redirect."""
    params = [(k, v) for k, v in request.query_params.multi_items() if k not in ("t", "token")]
    if not params:
        return request.url.path or "/"
    return f"{request.url.path or '/'}?{urlencode(params)}"


class ViewerAuthChallenge(Exception):
    """Control-flow exception carrying a pre-built auth redirect or error response."""

    def __init__(self, response: Response) -> None:
        self.response = response


def register_security_handlers(app) -> None:  # type: ignore[no-untyped-def]
    """Register exception handler so viewer auth redirects/errors return cleanly with headers."""

    @app.exception_handler(ViewerAuthChallenge)
    async def _handle_viewer_challenge(
        _request: Request,
        exc: ViewerAuthChallenge,
    ) -> Response:
        apply_security_headers(exc.response)
        return exc.response


def _wants_html(request: Request) -> bool:
    """Return True for browser top-level HTML page navigations on viewer pages."""
    if request.url.path not in ("/", "/watch"):
        return False
    accept = request.headers.get("accept", "").lower()
    return "text/html" in accept


def _build_same_origin_handoff_html(clean_target: str) -> str:
    safe_target = html.escape(clean_target, quote=True)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'  <meta http-equiv="refresh" content="0;url={safe_target}">\n'
        "  <title>Connecting to LocalFlix…</title>\n"
        '  <link rel="stylesheet" href="/static/css/auth.css">\n'
        "</head>\n"
        f'<body data-target="{safe_target}">\n'
        '  <main class="auth-card">\n'
        '    <div class="brand">\n'
        '      <img src="/static/icon.svg" alt="" width="32" height="32">\n'
        "      <h1>Connecting to LocalFlix…</h1>\n"
        "    </div>\n"
        "    <p>Setting up your private session. If not redirected automatically, tap below.</p>\n"
        f'    <a class="btn" href="{safe_target}">Continue to Library</a>\n'
        "  </main>\n"
        '  <script src="/static/js/auth-redirect.js" defer></script>\n'
        "</body>\n"
        "</html>\n"
    )


def _build_connect_prompt_html(error_message: str | None = None) -> str:
    err_html = (
        f'<div class="error-note" role="alert">{html.escape(error_message)}</div>'
        if error_message
        else ""
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>LocalFlix — Connect</title>\n"
        '  <link rel="stylesheet" href="/static/css/auth.css">\n'
        "</head>\n"
        "<body>\n"
        '  <main class="auth-card">\n'
        '    <div class="brand">\n'
        '      <img src="/static/icon.svg" alt="" width="32" height="32">\n'
        "      <h1>LocalFlix</h1>\n"
        "    </div>\n"
        f"    {err_html}\n"
        "    <p>Your session is missing or expired. Scan the QR code on the host computer, "
        "or paste the Phone / LAN URL or access token below.</p>\n"
        '    <form id="tokenForm" method="get" action="/">\n'
        '      <label for="tokenInput">Access token or URL</label>\n'
        '      <input id="tokenInput" name="t" type="text" required '
        'placeholder="Paste token or http://192.168.x.x:8080/?t=..." autocomplete="off">\n'
        '      <button class="btn" type="submit">Connect</button>\n'
        "    </form>\n"
        "  </main>\n"
        '  <script src="/static/js/auth-login.js" defer></script>\n'
        "</body>\n"
        "</html>\n"
    )


def authenticate_viewer_request(
    request: Request,
    session_manager: SessionManager,
    rate_limiter: TokenRateLimiter,
) -> str:
    """Authenticate a viewer request via query token (cookie exchange) or valid session cookie.

    Returns the authenticated session nonce on success, or raises ViewerAuthChallenge
    carrying a clean handoff/redirect (with Set-Cookie), 401, or 429 response.
    """
    client_ip = get_client_ip(request)
    token_param = request.query_params.get("t") or request.query_params.get("token")
    is_html = _wants_html(request)

    if token_param is not None:
        blocked, retry_after = rate_limiter.is_blocked(client_ip)
        if blocked:
            raise ViewerAuthChallenge(
                JSONResponse(
                    status_code=429,
                    headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
                    content={
                        "detail": "Too many failed access attempts. Please wait and try again."
                    },
                )
            )

        if session_manager.verify_token(token_param):
            rate_limiter.clear_ip(client_ip)
            cookie_val = session_manager.create_session_cookie_value()
            clean_target = build_clean_redirect_url(request)
            if is_html:
                # 200 same-origin HTML handoff ensures SameSite=Strict cookies are sent on
                # the clean navigation even when launched from an external phone QR app.
                handoff = HTMLResponse(
                    content=_build_same_origin_handoff_html(clean_target),
                    status_code=200,
                )
            else:
                handoff = RedirectResponse(url=clean_target, status_code=303)
            handoff.headers["Cache-Control"] = "no-store"
            handoff.headers["Referrer-Policy"] = "no-referrer"
            handoff.set_cookie(
                key=SESSION_COOKIE_NAME,
                value=cookie_val,
                httponly=True,
                samesite="strict",
                secure=False,  # Local LAN HTTP server
                path="/",
            )
            raise ViewerAuthChallenge(handoff)

        rate_limiter.record_failure(client_ip)
        err_msg = "Access token is invalid or expired. Scan the QR code again."
        if is_html:
            raise ViewerAuthChallenge(
                HTMLResponse(
                    content=_build_connect_prompt_html(err_msg),
                    status_code=401,
                    headers={"Cache-Control": "no-store"},
                )
            )
        raise ViewerAuthChallenge(
            JSONResponse(
                status_code=401,
                headers={"Cache-Control": "no-store"},
                content={"detail": err_msg},
            )
        )

    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
    nonce = session_manager.verify_session_cookie(cookie_val)
    if nonce is None:
        err_msg = "Session missing or expired. Open the link or QR code on the host."
        if is_html:
            raise ViewerAuthChallenge(
                HTMLResponse(
                    content=_build_connect_prompt_html(err_msg),
                    status_code=401,
                    headers={"Cache-Control": "no-store"},
                )
            )
        raise ViewerAuthChallenge(
            JSONResponse(
                status_code=401,
                headers={"Cache-Control": "no-store"},
                content={"detail": err_msg},
            )
        )

    session_manager.record_viewer_activity(nonce, client_ip)
    request.state.session_nonce = nonce
    return nonce


def make_viewer_dependency(
    session_manager: SessionManager,
    rate_limiter: TokenRateLimiter,
):  # type: ignore[no-untyped-def]
    """Create a FastAPI dependency that enforces viewer token/cookie auth."""

    def _require_viewer(request: Request) -> str:
        return authenticate_viewer_request(request, session_manager, rate_limiter)

    return _require_viewer
