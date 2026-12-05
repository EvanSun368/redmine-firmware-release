"""邮件发送工具。"""

from __future__ import annotations

import mimetypes
import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

from .attachment_policy import AttachmentContent, content_bytes, validate_mail_attachment_batch

class EmailSendError(Exception):
    pass


@dataclass
class EmailSettings:
    smtp_host: str
    smtp_port: int = 25
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    use_tls: bool = False


_EMAIL_SPLIT_RE = re.compile(r"[;,，；\s]+")
_ALLOWED_ATTACHMENT_MAINTYPES = {"application", "text", "image", "audio", "video"}


def _reject_header_newlines(value: str, label: str) -> None:
    if "\r" in value or "\n" in value:
        raise EmailSendError(f"{label}不能包含换行符")


def split_emails(*values: object) -> list[str]:
    """把手动输入和选择项合并为邮箱列表，自动去重。"""
    result: list[str] = []
    seen: set[str] = set()

    def add_one(value: object) -> None:
        if value is None:
            return
        if isinstance(value, (list, tuple, set)):
            for item in value:
                add_one(item)
            return
        for item in _EMAIL_SPLIT_RE.split(str(value).strip()):
            email = item.strip()
            if not email or "@" not in email:
                continue
            key = email.lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(email)

    for value in values:
        add_one(value)
    return result


def normalize_contact_lines(text: str) -> list[str]:
    return split_emails(text or "")


def send_release_email(
    settings: EmailSettings,
    *,
    to_addrs: list[str],
    cc_addrs: list[str] | None,
    subject: str,
    body: str,
    attachments: list[tuple[str, str, AttachmentContent]],
) -> None:
    if not settings.smtp_host:
        raise EmailSendError("请先填写 SMTP 服务器")
    if not settings.smtp_from:
        raise EmailSendError("请先填写发件人邮箱")
    if not to_addrs:
        raise EmailSendError("请填写或选择至少一个收件人")

    cc_addrs = cc_addrs or []
    _reject_header_newlines(subject or "", "邮件主题")
    _reject_header_newlines(settings.smtp_from or "", "发件人邮箱")
    for addr in to_addrs:
        _reject_header_newlines(addr or "", "收件人邮箱")
    for addr in cc_addrs:
        _reject_header_newlines(addr or "", "抄送邮箱")
    for filename, _description, _content in attachments:
        _reject_header_newlines(filename or "", "附件文件名")

    try:
        validate_mail_attachment_batch(attachments)
    except Exception as exc:
        raise EmailSendError(str(exc)) from exc

    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.smtp_from
        msg["To"] = ", ".join(to_addrs)
        if cc_addrs:
            msg["Cc"] = ", ".join(cc_addrs)
        msg.set_content(body)

        for filename, _description, content in attachments:
            data = content_bytes(content)
            if not data:
                continue
            mime_type, _encoding = mimetypes.guess_type(filename)
            if mime_type and "/" in mime_type:
                maintype, subtype = mime_type.split("/", 1)
            else:
                maintype, subtype = "application", "octet-stream"
            if maintype not in _ALLOWED_ATTACHMENT_MAINTYPES:
                maintype, subtype = "application", "octet-stream"
            msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    except EmailSendError:
        raise
    except Exception as exc:
        raise EmailSendError(f"构造邮件内容失败：{exc}") from exc

    recipients = to_addrs + cc_addrs
    try:
        if int(settings.smtp_port) == 465:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(settings.smtp_host, int(settings.smtp_port), timeout=60, context=context) as smtp:
                _smtp_login_if_needed(smtp, settings)
                smtp.send_message(msg, from_addr=settings.smtp_from, to_addrs=recipients)
        else:
            with smtplib.SMTP(settings.smtp_host, int(settings.smtp_port), timeout=60) as smtp:
                smtp.ehlo()
                if settings.use_tls:
                    smtp.starttls(context=ssl.create_default_context())
                    smtp.ehlo()
                _smtp_login_if_needed(smtp, settings)
                smtp.send_message(msg, from_addr=settings.smtp_from, to_addrs=recipients)
    except Exception as exc:  # noqa: BLE001 - 展示给用户的桌面工具，需要保留原始错误信息
        raise EmailSendError(str(exc)) from exc


def test_smtp_connection(settings: EmailSettings) -> None:
    """连接 SMTP 并执行登录验证，不发送邮件。"""
    if not settings.smtp_host:
        raise EmailSendError("请先填写 SMTP 服务器")
    if not settings.smtp_user:
        raise EmailSendError("请填写 SMTP 用户名")
    if not settings.smtp_password:
        raise EmailSendError("请填写 SMTP 密码")

    try:
        if int(settings.smtp_port) == 465:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(settings.smtp_host, int(settings.smtp_port), timeout=20, context=context) as smtp:
                _smtp_login_if_needed(smtp, settings)
                smtp.noop()
        else:
            with smtplib.SMTP(settings.smtp_host, int(settings.smtp_port), timeout=20) as smtp:
                smtp.ehlo()
                if settings.use_tls:
                    smtp.starttls(context=ssl.create_default_context())
                    smtp.ehlo()
                _smtp_login_if_needed(smtp, settings)
                smtp.noop()
    except smtplib.SMTPAuthenticationError as exc:
        detail = exc.smtp_error.decode(errors="ignore") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        raise EmailSendError(f"SMTP 用户名或密码验证失败：{detail or exc}") from exc
    except Exception as exc:  # noqa: BLE001 - 需要把服务器/网络错误直接展示给用户
        raise EmailSendError(f"SMTP 连通性测试失败：{exc}") from exc


def _smtp_login_if_needed(smtp: smtplib.SMTP, settings: EmailSettings) -> None:
    if settings.smtp_user:
        smtp.login(settings.smtp_user, settings.smtp_password or "")
