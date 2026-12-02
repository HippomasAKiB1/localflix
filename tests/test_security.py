"""Tests for token/cookie exchange, regeneration invalidation, rate limiting, and isolation."""

from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.testclient import TestClient

from app.security import (
    SESSION_COOKIE_NAME,
    HostValidator,
    LocalFlixSecurityMiddleware,
    SessionManager,
    TokenRateLimiter,
    make_viewer_dependency,
    register_security_handlers,
)


def _build_test_app(
    *,
    host_check_enabled: bool = True,
    max_attempts: int = 3,
    allow_admin_routes: bool = True,
) -> tuple[FastAPI, SessionManager, HostValidator]:
    app = FastAPI()
    register_security_handlers(app)
    session_mgr = SessionManager()
    rate_limiter = TokenRateLimiter(max_attempts=max_attempts, window_seconds=60)
    host_validator = HostValidator(
        enabled=host_check_enabled,
        lan_ips={"192.168.1.50"},
        mdns_hostname="localflix",
    )

    app.add_middleware(
        LocalFlixSecurityMiddleware,
        host_validator=host_validator,
        allow_admin_routes=allow_admin_routes,
    )

    require_viewer = make_viewer_dependency(session_mgr, rate_limiter)

    @app.get("/", dependencies=[Depends(require_viewer)])
    async def viewer_home():
        return HTMLResponse("<h1>Viewer Library</h1>")

    @app.get("/api/library", dependencies=[Depends(require_viewer)])
    async def viewer_library():
        return JSONResponse({"items": ["demo.mp4"]})

    @app.get("/api/admin/status")
    async def admin_status():
        return JSONResponse({"running": True})

    @app.post("/api/admin/stop")
    async def admin_stop():
        return JSONResponse({"stopped": True})

    return app, session_mgr, host_validator


def test_token_cookie_exchange_and_clean_redirect() -> None:
    app, session_mgr, _ = _build_test_app()
    token = session_mgr.token
    assert len(token) >= 40  # 256-bit base64url is 43 chars

    client = TestClient(
        app,
        base_url="http://192.168.1.50:8080",
        client=("192.168.1.100", 51234),
    )

    # Unauthenticated request fails
    r_unauth = client.get("/api/library")
    assert r_unauth.status_code == 401

    # Token exchange redirects cleanly without token in Location and sets HttpOnly SameSite=Strict
    r_exchange = client.get(f"/?t={token}", follow_redirects=False)
    assert r_exchange.status_code == 303
    assert r_exchange.headers["location"] == "/"
    assert token not in r_exchange.headers["location"]
    set_cookie = r_exchange.headers["set-cookie"]
    assert SESSION_COOKIE_NAME in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=strict" in set_cookie.lower() or "samesite=strict" in set_cookie.lower()

    # Subsequent request using cookie succeeds
    r_lib = client.get("/api/library")
    assert r_lib.status_code == 200
    assert r_lib.json() == {"items": ["demo.mp4"]}

    # Security headers present and no CORS
    assert r_lib.headers["x-content-type-options"] == "nosniff"
    assert r_lib.headers["referrer-policy"] == "no-referrer"
    assert "content-security-policy" in r_lib.headers
    assert "access-control-allow-origin" not in r_lib.headers

    # Regenerating token invalidates existing cookie immediately
    new_token = session_mgr.regenerate_token()
    assert new_token != token
    r_stale = client.get("/api/library")
    assert r_stale.status_code == 401


def test_admin_vs_viewer_role_enforcement() -> None:
    app, _, _ = _build_test_app()

    lan_client = TestClient(
        app,
        base_url="http://192.168.1.50:8080",
        client=("192.168.1.77", 55000),
    )
    assert lan_client.get("/api/admin/status").status_code == 403
    assert lan_client.post("/api/admin/stop").status_code == 403

    loopback_client = TestClient(
        app,
        base_url="http://127.0.0.1:8080",
        client=("127.0.0.1", 55001),
    )
    assert loopback_client.get("/api/admin/status").status_code == 200
    assert loopback_client.post("/api/admin/stop").status_code == 200


def test_public_ip_rejected() -> None:
    app, _, _ = _build_test_app()
    public_client = TestClient(
        app,
        base_url="http://192.168.1.50:8080",
        client=("8.8.8.8", 44321),
    )
    resp = public_client.get("/")
    assert resp.status_code == 403
    assert "local network" in resp.json()["detail"].lower()


def test_host_header_dns_rebinding_defense() -> None:
    app, session_mgr, _ = _build_test_app(host_check_enabled=True)
    evil_client = TestClient(
        app,
        base_url="http://evil-rebind.example.com:8080",
        client=("192.168.1.88", 55111),
    )
    resp = evil_client.get(f"/?t={session_mgr.token}", follow_redirects=False)
    assert resp.status_code == 403
    assert "host" in resp.json()["detail"].lower()

    mdns_client = TestClient(
        app,
        base_url="http://localflix.local:8080",
        client=("192.168.1.88", 55112),
    )
    resp_ok = mdns_client.get(f"/?t={session_mgr.token}", follow_redirects=False)
    assert resp_ok.status_code == 303


def test_token_rate_limiting() -> None:
    app, session_mgr, _ = _build_test_app(max_attempts=3)
    client = TestClient(
        app,
        base_url="http://192.168.1.50:8080",
        client=("192.168.1.99", 55222),
    )
    for _ in range(3):
        r = client.get("/?t=wrong-token", follow_redirects=False)
        assert r.status_code == 401

    # 4th attempt is rate-limited even with a valid token until window expires
    r_blocked = client.get(f"/?t={session_mgr.token}", follow_redirects=False)
    assert r_blocked.status_code == 429
    assert "retry-after" in r_blocked.headers


def test_browser_html_token_handoff_and_401_connect_page() -> None:
    app, session_mgr, _ = _build_test_app()
    token = session_mgr.token
    browser = TestClient(
        app,
        base_url="http://192.168.1.50:8080",
        client=("192.168.1.101", 55333),
        headers={"Accept": "text/html,application/xhtml+xml"},
    )

    # Unauthenticated browser navigation gets a friendly 401 HTML connect page
    r_unauth = browser.get("/")
    assert r_unauth.status_code == 401
    assert "text/html" in r_unauth.headers["content-type"]
    assert 'name="t"' in r_unauth.text
    assert "/static/js/auth-login.js" in r_unauth.text

    # QR scan with Accept: text/html gets 200 same-origin handoff + SameSite=Strict cookie
    r_handoff = browser.get(f"/?t={token}", follow_redirects=False)
    assert r_handoff.status_code == 200
    assert "text/html" in r_handoff.headers["content-type"]
    assert token not in r_handoff.text
    assert "/static/js/auth-redirect.js" in r_handoff.text
    assert 'data-target="/"' in r_handoff.text
    set_cookie = r_handoff.headers["set-cookie"]
    assert SESSION_COOKIE_NAME in set_cookie
    assert "HttpOnly" in set_cookie
    assert "samesite=strict" in set_cookie.lower()

    # Subsequent same-origin navigation succeeds with cookie
    assert browser.get("/").status_code == 200
    assert browser.get("/api/library").status_code == 200
