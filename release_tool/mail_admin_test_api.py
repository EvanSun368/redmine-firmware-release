"""管理员 SMTP 服务器连通性测试接口。"""

from __future__ import annotations

import ipaddress
import logging
import os
import smtplib
import socket
import ssl
from typing import Any, Dict

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .dependencies import _current_session, _json_error, _require_admin
from .email_sender import EmailSendError
from .mail_contact_helpers import mail_scope_label, normalize_mail_scope

_LOGGER = logging.getLogger(__name__)


class AdminMailServerTestRequest(BaseModel):
    scope: str = "internal"
    smtp_host: str = ""
    smtp_port: int = Field(default=25, ge=1, le=65535)
    smtp_from: str = ""
    use_tls: bool = False


def _allow_local_smtp() -> bool:
    return os.environ.get("RELEASE_TOOL_ALLOW_LOCAL_SMTP", "").strip() == "1"


def _is_blocked_ip(raw_ip: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return False
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified


def _validate_smtp_target(host: str, port: int) -> None:
    if not host or "\r" in host or "\n" in host:
        raise EmailSendError("请先填写有效的 SMTP 服务器")
    if not (1 <= port <= 65535):
        raise EmailSendError("SMTP 端口必须在 1 到 65535 之间")
    if _allow_local_smtp():
        return
    if host.lower() in {"localhost", "localhost.localdomain"} or _is_blocked_ip(host):
        raise EmailSendError("不允许测试本机回环或链路本地 SMTP 地址")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        _LOGGER.warning("SMTP host DNS resolution failed for %s:%s: %s", host, port, exc)
        raise EmailSendError("SMTP 服务器连通性测试失败：域名解析失败") from exc
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        if sockaddr and _is_blocked_ip(str(sockaddr[0])):
            raise EmailSendError("不允许测试解析到本机回环或链路本地的 SMTP 地址")


def _test_server_only(payload: AdminMailServerTestRequest) -> None:
    host = (payload.smtp_host or "").strip()
    if not host:
        raise EmailSendError("请先填写 SMTP 服务器")
    port = int(payload.smtp_port or 25)
    _validate_smtp_target(host, port)
    try:
        if port == 465:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, timeout=20, context=context) as smtp:
                smtp.noop()
        else:
            with smtplib.SMTP(host, port, timeout=20) as smtp:
                smtp.ehlo()
                if payload.use_tls:
                    smtp.starttls(context=ssl.create_default_context())
                    smtp.ehlo()
                smtp.noop()
    except EmailSendError:
        raise
    except (socket.timeout, TimeoutError) as exc:
        _LOGGER.warning("SMTP test timeout for %s:%s: %s", host, port, exc)
        raise EmailSendError("SMTP 服务器连通性测试失败：连接超时") from exc
    except socket.gaierror as exc:
        _LOGGER.warning("SMTP test DNS error for %s:%s: %s", host, port, exc)
        raise EmailSendError("SMTP 服务器连通性测试失败：域名解析失败") from exc
    except ConnectionRefusedError as exc:
        _LOGGER.warning("SMTP test connection refused for %s:%s: %s", host, port, exc)
        raise EmailSendError("SMTP 服务器连通性测试失败：服务器拒绝连接") from exc
    except ssl.SSLError as exc:
        _LOGGER.warning("SMTP test SSL error for %s:%s: %s", host, port, exc)
        raise EmailSendError("SMTP 服务器连通性测试失败：TLS/SSL 握手失败") from exc
    except smtplib.SMTPException as exc:
        _LOGGER.warning("SMTP test protocol error for %s:%s: %s", host, port, exc)
        raise EmailSendError("SMTP 服务器连通性测试失败：SMTP 协议错误") from exc
    except OSError as exc:
        _LOGGER.warning("SMTP test network error for %s:%s: %s", host, port, exc)
        raise EmailSendError("SMTP 服务器连通性测试失败：无法连接到服务器") from exc


def register_admin_mail_test_routes(app: FastAPI) -> None:
    if getattr(app.state, "admin_mail_test_routes_registered", False):
        return
    app.state.admin_mail_test_routes_registered = True

    @app.post("/api/mail/admin-test-connection")
    def api_test_admin_mail_server(
        payload: AdminMailServerTestRequest,
        session: Dict = Depends(_current_session),
    ) -> Dict[str, Any]:
        _require_admin(session)
        scope = normalize_mail_scope(payload.scope)
        try:
            _test_server_only(payload)
        except EmailSendError as exc:
            raise _json_error(str(exc)) from exc
        return {"ok": True, "message": f"{mail_scope_label(scope)} SMTP 服务器连通性测试通过"}
