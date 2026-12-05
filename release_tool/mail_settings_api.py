"""邮件设置接口。"""

from __future__ import annotations

import hmac
import time
from typing import Any, Dict

from fastapi import Depends, FastAPI, Query, Request, Response

from .audit_log import record_audit
from .config_store import (
    MAIL_SCOPE_EXTERNAL,
    MAIL_SCOPE_INTERNAL,
    get_email_server_settings,
    get_internal_contact_settings,
    get_user_internal_email_settings,
    remove_contact_emails,
    store_email_server_settings,
    store_internal_contact_settings,
    store_user_internal_email_settings,
)
from .dependencies import SESSION_STORE, _current_session, _json_error, _require_admin
from .external_account_contacts import (
    get_external_account_contacts_for_user,
    get_user_external_email_account_settings,
    store_user_external_email_account_settings,
)
from .internal_contact_people import clean_people, get_internal_contact_people, store_internal_contact_people
from .mail_contact_helpers import contacts_for_scope, normalize_mail_scope
from .redmine_api import RedmineClient, RedmineError
from .schemas import AdminMailSettingsRequest, MailPasswordRevealRequest, UserExternalMailRequest, UserInternalMailRequest


def register_mail_settings_routes(app: FastAPI) -> None:
    if getattr(app.state, "mail_settings_routes_registered", False):
        return
    app.state.mail_settings_routes_registered = True
    @app.get("/api/mail/settings")
    def api_mail_settings(session: Dict[str, Any] = Depends(_current_session)) -> Dict[str, Any]:
        internal_server = get_email_server_settings(MAIL_SCOPE_INTERNAL)
        external_server = get_email_server_settings(MAIL_SCOPE_EXTERNAL)
        internal_contacts = get_internal_contact_settings()
        internal_people = get_internal_contact_people() or clean_people(None, internal_contacts.get("contacts_to", []))
        user_internal = get_user_internal_email_settings(session.get("user_key", ""))
        user_external = get_user_external_email_account_settings(session.get("user_key", ""))
        return {
            "is_admin": bool(session.get("is_admin")),
            "admin": {
                "internal_server": internal_server,
                "external_server": external_server,
                "internal_contacts": {**internal_contacts, "contacts_people": internal_people},
            },
            "user_internal": {
                "smtp_user": user_internal["smtp_user"],
                "smtp_password": "",
                "smtp_password_set": bool(user_internal.get("smtp_password")),
                "smtp_from": user_internal["smtp_from"],
                "contacts_to": user_internal["contacts_to"],
                "contacts_cc": user_internal["contacts_cc"],
                "contact_templates": user_internal["contact_templates"],
            },
            "user_external": {
                "smtp_user": user_external["smtp_user"],
                "smtp_password": "",
                "smtp_password_set": bool(user_external.get("smtp_password")),
                "smtp_from": user_external["smtp_from"],
                "contacts_to": user_external["contacts_to"],
                "contacts_cc": user_external["contacts_cc"],
                "contacts_to_people": user_external.get("contacts_to_people", []),
                "contacts_cc_people": user_external.get("contacts_cc_people", []),
                "contact_templates": user_external["contact_templates"],
            },
        }

    @app.post("/api/mail/passwords/reveal")
    def api_reveal_mail_passwords(
        payload: MailPasswordRevealRequest,
        request: Request,
        response: Response = None,
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, str]:
        credential = payload.credential
        if not credential:
            raise _json_error("请输入当前 Redmine 密码或 API Key")
        actor = str(session.get("user_login") or session.get("username") or "")
        now = time.time()
        if float(session.get("mail_reveal_locked_until") or 0) > now:
            record_audit(
                actor=actor,
                action="mail_passwords_revealed",
                target_type="mail_settings",
                details={"status": "locked"},
            )
            raise _json_error("身份验证失败次数过多，请稍后再试", 429)
        auth_mode = session.get("auth_mode", "password")
        expected_credential = session.get("api_key", "") if auth_mode == "api_key" else session.get("password", "")
        if not hmac.compare_digest(str(credential), str(expected_credential)):
            failures = int(session.get("mail_reveal_failures") or 0) + 1
            session["mail_reveal_failures"] = failures
            if failures >= 3:
                session["mail_reveal_locked_until"] = now + 300
                record_audit(
                    actor=actor,
                    action="mail_passwords_revealed",
                    target_type="mail_settings",
                    details={"status": "locked", "failures": failures},
                )
            session_sid = getattr(request.state, "session_sid", "")
            if session_sid:
                SESSION_STORE.set(session_sid, session)
            raise _json_error("身份验证失败", 401)
        client = RedmineClient(
            session.get("base_url", ""),
            session.get("username", ""),
            credential if auth_mode != "api_key" else "",
            api_key=credential if auth_mode == "api_key" else "",
            auth_mode=auth_mode,
        )
        try:
            client.test_login()
        except RedmineError as exc:
            raise _json_error(f"身份验证失败：{exc}", 401) from exc
        session.pop("mail_reveal_failures", None)
        session.pop("mail_reveal_locked_until", None)
        session_sid = getattr(request.state, "session_sid", "")
        if session_sid:
            SESSION_STORE.set(session_sid, session)
        user_key = session.get("user_key", "")
        if response is not None:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        record_audit(
            actor=actor,
            action="mail_passwords_revealed",
            target_type="mail_settings",
            details={"status": "success", "auth_mode": auth_mode},
        )
        return {
            "internal_password": get_user_internal_email_settings(user_key).get("smtp_password", ""),
            "external_password": get_user_external_email_account_settings(user_key).get("smtp_password", ""),
        }

    @app.put("/api/mail/admin-settings")
    def api_save_admin_mail_settings(
        payload: AdminMailSettingsRequest,
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, bool]:
        _require_admin(session)
        previous = get_internal_contact_settings()
        previous_emails = {
            str(email or "").strip().lower()
            for email in [*(previous.get("contacts_to") or []), *(previous.get("contacts_cc") or [])]
            if str(email or "").strip()
        }
        previous_emails.update(
            str(item.get("email") or "").strip().lower()
            for item in get_internal_contact_people()
            if str(item.get("email") or "").strip()
        )
        store_email_server_settings(
            MAIL_SCOPE_INTERNAL,
            smtp_host=payload.internal_server.smtp_host,
            smtp_port=payload.internal_server.smtp_port,
            smtp_from=payload.internal_server.smtp_from,
            use_tls=payload.internal_server.use_tls,
        )
        store_email_server_settings(
            MAIL_SCOPE_EXTERNAL,
            smtp_host=payload.external_server.smtp_host,
            smtp_port=payload.external_server.smtp_port,
            smtp_from="",
            use_tls=payload.external_server.use_tls,
        )

        internal_people = clean_people([item.model_dump() for item in payload.internal_contacts.contacts_people])
        contacts_to = [item["email"] for item in internal_people] or payload.internal_contacts.contacts_to or payload.internal_contacts.contacts
        contacts_cc = payload.internal_contacts.contacts_cc
        store_internal_contact_people(internal_people or clean_people(None, contacts_to))
        store_internal_contact_settings(contacts_to=contacts_to, contacts_cc=contacts_cc)
        kept = {str(email).strip().lower() for email in [*contacts_to, *contacts_cc] if str(email).strip()}
        removed = sorted(previous_emails.difference(kept))
        remove_contact_emails(removed)
        record_audit(
            actor=session.get("user_login", ""),
            action="mail_admin_settings_updated",
            target_type="mail_settings",
            details={
                "internal_server_configured": bool(payload.internal_server.smtp_host),
                "external_server_configured": bool(payload.external_server.smtp_host),
                "internal_contacts_to_count": len(contacts_to),
                "internal_contacts_cc_count": len(contacts_cc),
            },
        )
        return {"ok": True}

    @app.put("/api/mail/user-internal-settings")
    def api_save_user_internal_mail_settings(
        payload: UserInternalMailRequest,
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, bool]:
        user_key = session.get("user_key", "")
        old = get_user_internal_email_settings(user_key)
        same_user = payload.smtp_user.strip().lower() == str(old.get("smtp_user") or "").strip().lower()
        if payload.clear_password:
            smtp_password = ""
        elif payload.smtp_password:
            smtp_password = payload.smtp_password
        elif same_user:
            smtp_password = old.get("smtp_password", "")
        else:
            smtp_password = ""
        store_user_internal_email_settings(
            user_key,
            smtp_user=payload.smtp_user,
            smtp_password=smtp_password,
            smtp_from=payload.smtp_from,
            contacts_to=payload.contacts_to,
            contacts_cc=payload.contacts_cc,
            contact_templates=[item.model_dump() for item in payload.contact_templates],
        )
        record_audit(
            actor=session.get("user_login", ""),
            action="mail_user_internal_settings_updated",
            target_type="mail_settings",
            details={
                "smtp_user_configured": bool(payload.smtp_user),
                "smtp_from_configured": bool(payload.smtp_from),
                "smtp_password_set": bool(smtp_password),
                "contacts_to_count": len(payload.contacts_to),
                "contacts_cc_count": len(payload.contacts_cc),
                "contact_template_count": len(payload.contact_templates),
            },
        )
        return {"ok": True}

    @app.put("/api/mail/user-external-settings")
    def api_save_user_external_mail_settings(
        payload: UserExternalMailRequest,
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, bool]:
        user_key = session.get("user_key", "")
        old = get_user_external_email_account_settings(user_key)
        same_user = payload.smtp_user.strip().lower() == str(old.get("smtp_user") or "").strip().lower()
        if payload.clear_password:
            smtp_password = ""
        elif payload.smtp_password:
            smtp_password = payload.smtp_password
        elif same_user:
            smtp_password = old.get("smtp_password", "")
        else:
            smtp_password = ""
        store_user_external_email_account_settings(
            user_key,
            smtp_user=payload.smtp_user,
            smtp_password=smtp_password,
            smtp_from=payload.smtp_from,
            contacts_to=payload.contacts_to,
            contacts_cc=payload.contacts_cc,
            contacts_to_people=[item.model_dump() for item in payload.contacts_to_people],
            contacts_cc_people=[item.model_dump() for item in payload.contacts_cc_people],
            contact_templates=[item.model_dump() for item in payload.contact_templates],
        )
        record_audit(
            actor=session.get("user_login", ""),
            action="mail_user_external_settings_updated",
            target_type="mail_settings",
            details={
                "smtp_user_configured": bool(payload.smtp_user),
                "smtp_from_configured": bool(payload.smtp_from),
                "smtp_password_set": bool(smtp_password),
                "contacts_to_count": len(payload.contacts_to),
                "contacts_cc_count": len(payload.contacts_cc),
                "contact_template_count": len(payload.contact_templates),
                "external_account": payload.smtp_user,
            },
        )
        return {"ok": True}

    @app.get("/api/mail/contacts")
    def api_mail_contacts(
        scope: str = Query(MAIL_SCOPE_INTERNAL),
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, Any]:
        return contacts_for_scope(session, normalize_mail_scope(scope))

    @app.get("/api/mail/external-account-contacts")
    def api_external_account_contacts(
        smtp_user: str = Query(""),
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, Any]:
        return get_external_account_contacts_for_user(session.get("user_key", ""), smtp_user)
