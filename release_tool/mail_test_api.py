"""邮件账号连通性测试接口。"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Tuple

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from . import config_store
from .config_store import MAIL_SCOPE_EXTERNAL, MAIL_SCOPE_INTERNAL
from .dependencies import _current_session, _json_error
from .email_sender import EmailSendError, EmailSettings, test_smtp_connection
from .mail_contact_helpers import mail_scope_label, normalize_mail_scope

_MAIL_TEST_RATE_LIMIT = 10
_MAIL_TEST_RATE_WINDOW_SECONDS = 60.0
_MAIL_TEST_RATE_LOCK = threading.Lock()
_MAIL_TEST_TIMESTAMPS: Dict[str, list[float]] = {}


def _enforce_mail_test_rate_limit(session: Dict[str, Any]) -> None:
    key = str(session.get("user_key") or session.get("user_login") or "anonymous")
    now = time.monotonic()
    cutoff = now - _MAIL_TEST_RATE_WINDOW_SECONDS
    with _MAIL_TEST_RATE_LOCK:
        recent = [ts for ts in _MAIL_TEST_TIMESTAMPS.get(key, []) if ts > cutoff]
        if len(recent) >= _MAIL_TEST_RATE_LIMIT:
            _MAIL_TEST_TIMESTAMPS[key] = recent
            raise _json_error("SMTP 连通性测试过于频繁，请稍后再试", 429)
        recent.append(now)
        _MAIL_TEST_TIMESTAMPS[key] = recent


class MailConnectionTestRequest(BaseModel):
    scope: str = MAIL_SCOPE_INTERNAL
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""


def _stored_user_mail_settings(scope: str, user_key: str) -> Dict[str, Any]:
    if scope == MAIL_SCOPE_INTERNAL:
        return config_store.get_user_internal_email_settings(user_key)
    if scope == MAIL_SCOPE_EXTERNAL:
        return config_store.get_user_external_email_settings(user_key)
    return {}


def _build_test_settings(payload: MailConnectionTestRequest, session: Dict[str, Any]) -> Tuple[str, EmailSettings]:
    scope = normalize_mail_scope(payload.scope)
    server = config_store.get_email_server_settings(scope)
    user_cfg = _stored_user_mail_settings(scope, session.get("user_key", ""))
    req_user = (payload.smtp_user or "").strip()
    saved_user = str(user_cfg.get("smtp_user") or "").strip()
    if payload.smtp_password:
        password = payload.smtp_password
    elif req_user and saved_user and req_user.lower() == saved_user.lower():
        password = user_cfg.get("smtp_password", "")
    else:
        password = ""
    sender = payload.smtp_from or user_cfg.get("smtp_from", "") or server.get("smtp_from", "")
    return (
        scope,
        EmailSettings(
            smtp_host=server.get("smtp_host", ""),
            smtp_port=int(server.get("smtp_port") or 25),
            smtp_user=req_user,
            smtp_password=password,
            smtp_from=sender,
            use_tls=bool(server.get("use_tls")),
        ),
    )


def register_mail_test_routes(app: FastAPI) -> None:
    if getattr(app.state, "mail_test_routes_registered", False):
        return
    app.state.mail_test_routes_registered = True

    @app.post("/api/mail/test-connection")
    def api_test_mail_connection(
        payload: MailConnectionTestRequest,
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, Any]:
        _enforce_mail_test_rate_limit(session)
        scope, settings = _build_test_settings(payload, session)
        try:
            test_smtp_connection(settings)
        except EmailSendError as exc:
            raise _json_error(str(exc)) from exc
        return {"ok": True, "message": f"{mail_scope_label(scope)} SMTP 连通性测试通过"}
