"""会话过期与清理。"""

from __future__ import annotations

import os
import time
from typing import Callable
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .dependencies import SESSION_COOKIE, SESSION_STORE, _close_client
from .session_config import SESSION_COOKIE_SAMESITE, SESSION_IDLE_SECONDS, SESSION_TTL_SECONDS, session_cookie_max_age, session_cookie_secure

_STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_LAST_SEEN_WRITE_INTERVAL_SECONDS = 60


def _expired(session: dict, now: float) -> bool:
    created_at = float(session.setdefault("created_at", now))
    last_seen_at = float(session.setdefault("last_seen_at", now))
    return (now - created_at) > SESSION_TTL_SECONDS or (now - last_seen_at) > SESSION_IDLE_SECONDS


def _normalize_origin(value: str) -> tuple[str, str, int] | None:
    text = (value or "").strip()
    if not text or text.lower() == "null":
        return None
    parsed = urlparse(text)
    scheme = (parsed.scheme or "").lower()
    hostname = (parsed.hostname or "").lower()
    if scheme not in ("http", "https") or not hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, hostname, port)


def _allowed_csrf_origins(request: Request) -> set[tuple[str, str, int]]:
    allowed: set[tuple[str, str, int]] = set()
    req_origin = _normalize_origin(str(request.url))
    if req_origin:
        allowed.add(req_origin)
    host_header = (request.headers.get("host") or "").strip()
    if host_header:
        scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip().lower()
        host_origin = _normalize_origin(f"{scheme}://{host_header}")
        if host_origin:
            allowed.add(host_origin)
        if request.url.scheme and request.url.scheme.lower() != scheme:
            fallback_origin = _normalize_origin(f"{request.url.scheme}://{host_header}")
            if fallback_origin:
                allowed.add(fallback_origin)
    for item in os.environ.get("RELEASE_TOOL_CORS_ORIGINS", "").split(","):
        cors_origin = _normalize_origin(item)
        if cors_origin:
            allowed.add(cors_origin)
    return allowed


def _is_csrf_allowed(request: Request) -> bool:
    if request.method.upper() not in _STATE_CHANGING_METHODS:
        return True
    path = request.url.path
    if not (path.startswith("/api/") or path == "/login"):
        return True
    origin = (request.headers.get("origin") or "").strip()
    referer = (request.headers.get("referer") or "").strip()
    source = origin or referer
    if not source:
        return True
    parsed_source = _normalize_origin(source)
    if parsed_source is None:
        return False
    return parsed_source in _allowed_csrf_origins(request)


def register_session_guard(app: FastAPI) -> None:
    if getattr(app.state, "session_guard_registered", False):
        return
    app.state.session_guard_registered = True

    @app.middleware("http")
    async def session_expiration_guard(request: Request, call_next: Callable):
        if not _is_csrf_allowed(request):
            return JSONResponse(status_code=403, content={"detail": "跨站请求被拒绝"})

        sid_to_refresh = ""
        remember_session = False
        path = request.url.path
        if (
            path.startswith("/api/")
            and not path.startswith("/api/auth/login")
            and not path.startswith("/api/auth/logout")
        ):
            sid = request.cookies.get(SESSION_COOKIE, "")
            session = SESSION_STORE.get(sid)
            if sid and session:
                now = time.time()
                if _expired(session, now):
                    SESSION_STORE.delete(sid)
                    request.state.session_cleared = True
                    response = JSONResponse(status_code=401, content={"detail": "登录会话已过期，请重新登录"})
                    response.delete_cookie(
                        SESSION_COOKIE,
                        httponly=True,
                        samesite=SESSION_COOKIE_SAMESITE,
                        secure=session_cookie_secure(),
                    )
                    return response
                if now - float(session.get("last_seen_at") or 0) >= _LAST_SEEN_WRITE_INTERVAL_SECONDS:
                    session["last_seen_at"] = now
                    SESSION_STORE.set(sid, session)
                request.state.session = session
                request.state.sid = sid
                sid_to_refresh = sid
                remember_session = bool(session.get("remember"))
        try:
            response = await call_next(request)
        finally:
            clients = getattr(request.state, "_redmine_clients", None)
            if isinstance(clients, list):
                for client in clients:
                    _close_client(client)
                clients.clear()
        if (
            sid_to_refresh
            and response.status_code < 400
            and not getattr(request.state, "session_cleared", False)
        ):
            response.set_cookie(
                SESSION_COOKIE,
                sid_to_refresh,
                httponly=True,
                samesite=SESSION_COOKIE_SAMESITE,
                secure=session_cookie_secure(),
                max_age=session_cookie_max_age() if remember_session else None,
            )
        return response
