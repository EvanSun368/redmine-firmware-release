"""FastAPI 通用依赖和会话 helper。"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, Request

from .redmine_api import RedmineClient, RedmineError, RedmineNotFound
from .session_store import SessionMapping, SQLiteSessionStore
from .schemas import LoginResponse

SESSION_COOKIE = "release_tool_session"
SESSION_STORE = SQLiteSessionStore()
SESSIONS: Dict[str, Dict[str, Any]] = SessionMapping(SESSION_STORE)  # type: ignore[assignment]


def _close_client(client: Any) -> None:
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        close_fn()
        return
    http_session = getattr(client, "session", None)
    session_close = getattr(http_session, "close", None)
    if callable(session_close):
        session_close()


def _is_auth_error(exc: RedmineError) -> bool:
    status = getattr(exc, "status_code", None)
    if status in (401, 403):
        return True
    text = str(exc).lower()
    return any(token in text for token in ("登录失败", "权限不足", "401", "403", "unauthorized", "forbidden"))


def _is_project_access_denied(exc: RedmineError) -> bool:
    if isinstance(exc, RedmineNotFound):
        return True
    status = getattr(exc, "status_code", None)
    if status in (403, 404):
        return True
    if status is not None:
        return False
    text = str(exc).lower()
    return any(token in text for token in ("权限不足", "资源不存在", "403", "404", "forbidden", "not found"))


def _user_key(base_url: str, login: str) -> str:
    return f"{base_url.rstrip('/')}|{login}"


def _json_error(message: str, status_code: int = 400) -> HTTPException:
    return HTTPException(status_code=status_code, detail=message)


def _current_session(request: Request) -> Dict[str, Any]:
    sid = request.cookies.get(SESSION_COOKIE, "")
    state = getattr(request, "state", None)
    cached_sid = getattr(state, "sid", None)
    cached_session = getattr(state, "session", None)
    if sid and cached_sid == sid and isinstance(cached_session, dict):
        session: Optional[Dict[str, Any]] = cached_session
    else:
        session = SESSION_STORE.get(sid)
    if not session or not session.get("connected"):
        raise _json_error("请先登录 Redmine", 401)
    request.state.session_sid = sid
    try:
        refresh_seconds = max(30, int(os.environ.get("RELEASE_TOOL_PROJECT_ACCESS_CACHE_SECONDS", "300")))
    except ValueError:
        refresh_seconds = 300
    if (
        session.get("base_url")
        and time.time() - float(session.get("projects_checked_at") or 0) >= refresh_seconds
    ):
        client = _client_from_session(session)
        try:
            if session.get("is_admin"):
                try:
                    account = client.test_login()
                except RedmineError as exc:
                    if _is_auth_error(exc):
                        SESSION_STORE.delete(sid)
                        if state is not None:
                            state.session_cleared = True
                        raise _json_error(f"登录状态已失效，请重新登录：{exc}", 401) from exc
                    raise _json_error(f"暂时无法向 Redmine 复核管理员权限：{exc}", 503) from exc
                user = account.get("user", {}) if isinstance(account, dict) else {}
                is_admin = bool(user.get("admin", False))
                session["is_admin"] = is_admin
                try:
                    if is_admin:
                        session["projects"] = client.list_projects()
                    else:
                        session["projects"] = _visible_projects_for_user(client, session.get("projects", []), False)
                except RedmineError as exc:
                    raise _json_error(f"暂时无法向 Redmine 复核项目权限：{exc}", 503) from exc
            else:
                try:
                    session["projects"] = _visible_projects_for_user(client, session.get("projects", []), False)
                except RedmineError as exc:
                    raise _json_error(f"暂时无法向 Redmine 复核项目权限：{exc}", 503) from exc
            session["projects_checked_at"] = time.time()
            SESSION_STORE.set(sid, session)
        finally:
            _close_client(client)
    return session


def _current_client(session: Dict[str, Any] = Depends(_current_session), request: Request = None) -> RedmineClient:
    client = _client_from_session(session)
    if request is not None:
        state = getattr(request, "state", None)
        if state is not None:
            clients = getattr(state, "_redmine_clients", None)
            if not isinstance(clients, list):
                clients = []
                state._redmine_clients = clients
            clients.append(client)
    return client


def _client_from_session(session: Dict[str, Any]) -> RedmineClient:
    return RedmineClient(
        session.get("base_url", ""),
        session.get("username", ""),
        session.get("password", ""),
        api_key=session.get("api_key", ""),
        auth_mode=session.get("auth_mode", "password"),
    )


def _require_admin(session: Dict[str, Any]) -> None:
    if not session.get("is_admin"):
        raise _json_error("只有 Redmine 管理员可以修改该配置", 403)


def _public_session(session: Dict[str, Any]) -> LoginResponse:
    return LoginResponse(
        connected=True,
        user_login=session.get("user_login", ""),
        is_admin=bool(session.get("is_admin")),
        projects=session.get("projects", []),
    )


def _visible_projects_for_user(client: RedmineClient, projects: List[Dict[str, Any]], is_admin: bool) -> List[Dict[str, Any]]:
    if is_admin:
        return projects
    candidates = client.list_projects(membership=True)
    visible: List[Dict[str, Any]] = []
    for project in candidates:
        identifier = str(project.get("identifier") or "")
        if not identifier:
            continue
        try:
            client.get_wiki_index(identifier)
        except RedmineError as exc:
            if _is_project_access_denied(exc):
                continue
            raise
        visible.append(project)
    return visible
