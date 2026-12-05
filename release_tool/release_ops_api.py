"""发布预览和邮件重发接口。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import Depends, FastAPI, File, Form, UploadFile
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .access_control import require_project_access
from .attachment_policy import AttachmentContent, content_size, sha256_hex, validate_attachment_batch
from .dependencies import _current_client, _current_session
from .email_sender import EmailSendError
from .mail_contact_helpers import mail_scope_label as _mail_scope_label
from .mail_delivery_helpers import load_published_mail_attachments
from .mail_delivery_helpers import send_release_notice as _send_release_notice
from .mail_delivery_helpers import validate_notice_preflight as _validate_notice_preflight
from .mail_history import record_mail_send
from .redmine_api import RedmineClient, RedmineError
from .release_helpers import validate_release_preflight
from .release_planner import ReleasePlanner
from .release_page import ReleaseForm, parse_inline_ref, proj_tag_from_project


def _split_changelog(changelog: str) -> List[str]:
    return [line.strip() for line in (changelog or "").splitlines() if line.strip()]


def _read_preview_files(files: Optional[List[UploadFile]]) -> List[Dict[str, Any]]:
    rows: List[Tuple[str, str, AttachmentContent]] = []
    for upload in files or []:
        if upload.filename:
            upload.file.seek(0)
            rows.append((upload.filename, "", upload.file))
    validate_attachment_batch(rows)
    return [
        {"filename": filename, "size": content_size(content), "sha256": sha256_hex(content)}
        for filename, _description, content in rows
    ]


def _read_mail_files(files: Optional[List[UploadFile]]) -> List[Tuple[str, str, AttachmentContent]]:
    result: List[Tuple[str, str, AttachmentContent]] = []
    for upload in files or []:
        if upload.filename:
            upload.file.seek(0)
            result.append((upload.filename, "", upload.file))
    validate_attachment_batch(result)
    return result


def _size_text(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def _history_wiki_title(wiki_title: str) -> str:
    inline = parse_inline_ref(wiki_title)
    return inline[0] if inline else wiki_title


def _record_resend_failure(
    *,
    session: Dict[str, Any],
    project_id: str,
    wiki_title: str,
    version_name: str,
    scope: str,
    subject: str,
    to_addrs: List[str],
    cc_addrs: List[str],
    error_message: str,
) -> None:
    record_mail_send(
        project_id=project_id,
        wiki_title=_history_wiki_title(wiki_title),
        version_name=version_name.strip(),
        scope=scope,
        subject=(subject or "").strip(),
        to_addrs=to_addrs,
        cc_addrs=cc_addrs,
        attachment_count=0,
        sender_user=session.get("user_login", ""),
        status="failed",
        error_message=error_message,
        send_type="resend",
    )


def register_release_ops_routes(app: FastAPI) -> None:
    if getattr(app.state, "release_ops_routes_registered", False):
        return
    app.state.release_ops_routes_registered = True

    async def _build_release_plan(
        *,
        project_id: str,
        version_name: str,
        release_date: str,
        commit: str,
        product_line: str,
        changelog: str,
        replace_attachments: bool,
        edit_title: str,
        notice_enabled: bool,
        mail_scope: str,
        mail_to: str,
        mail_cc: str,
        mail_subject: str,
        mail_body: str,
        files: List[UploadFile],
        session: Dict[str, Any],
        client: RedmineClient,
        log_preflight: bool,
        error_prefix: str,
        include_summary: bool,
    ) -> Any:
        require_project_access(session, project_id)
        logs: List[str] = []
        items = _split_changelog(changelog)
        try:
            validate_release_preflight(
                project_id,
                version_name,
                release_date,
                commit,
                items,
                product_line=product_line,
                filenames=[upload.filename for upload in (files or []) if upload.filename],
            )
            if log_preflight:
                logs.append("基础字段预检查通过")
            if notice_enabled:
                notice_scope, notice_to_addrs, notice_cc_addrs = _validate_notice_preflight(
                    session, mail_scope, mail_to, mail_cc, mail_subject, mail_body
                )
                mail_scope_label = _mail_scope_label(notice_scope)
            else:
                notice_to_addrs = []
                notice_cc_addrs = []
                mail_scope_label = ""

            preview_files = await run_in_threadpool(_read_preview_files, files)
            form = ReleaseForm(
                project_id=project_id,
                proj_tag=proj_tag_from_project(project_id, edit_title or None),
                version_name=version_name.strip(),
                release_date=release_date.strip(),
                commit=commit.strip(),
                product_line=product_line.strip(),
                changelog_items=items,
                files=[(item["filename"], "", b"x") for item in preview_files],
                wiki_title=edit_title or None,
                replace_attachments=bool(replace_attachments),
            )
            plan = await run_in_threadpool(
                ReleasePlanner(client).build_plan,
                form,
                new_files=preview_files,
                notice_enabled=notice_enabled,
                mail_scope_label=mail_scope_label,
                mail_to_count=len(notice_to_addrs),
                mail_cc_count=len(notice_cc_addrs),
                logs=logs,
            )
            response = {**plan, "logs": logs}
            if include_summary:
                response["summary"] = "\n".join(plan["summary_lines"])
            return response
        except (ValueError, EmailSendError, RedmineError) as exc:
            logs.append(f"{error_prefix}：{exc}")
            return JSONResponse(status_code=400, content={"detail": str(exc), "logs": logs})

    @app.post("/api/releases/preview")
    async def api_preview_release(
        project_id: str = Form(...),
        version_name: str = Form(...),
        release_date: str = Form(...),
        commit: str = Form(...),
        product_line: str = Form(""),
        changelog: str = Form(...),
        replace_attachments: bool = Form(False),
        edit_title: str = Form(""),
        notice_enabled: bool = Form(False),
        mail_scope: str = Form("internal"),
        mail_to: str = Form(""),
        mail_cc: str = Form(""),
        mail_subject: str = Form(""),
        mail_body: str = Form(""),
        send_type: str = Form("manual"),
        files: List[UploadFile] = File(default=[]),
        session: Dict[str, Any] = Depends(_current_session),
        client: RedmineClient = Depends(_current_client),
    ) -> Dict[str, Any]:
        return await _build_release_plan(
            project_id=project_id,
            version_name=version_name,
            release_date=release_date,
            commit=commit,
            product_line=product_line,
            changelog=changelog,
            replace_attachments=replace_attachments,
            edit_title=edit_title,
            notice_enabled=notice_enabled,
            mail_scope=mail_scope,
            mail_to=mail_to,
            mail_cc=mail_cc,
            mail_subject=mail_subject,
            mail_body=mail_body,
            files=files,
            session=session,
            client=client,
            log_preflight=True,
            error_prefix="预览失败",
            include_summary=True,
        )

    @app.post("/api/releases/plan")
    async def api_plan_release(
        project_id: str = Form(...),
        version_name: str = Form(...),
        release_date: str = Form(...),
        commit: str = Form(...),
        product_line: str = Form(""),
        changelog: str = Form(...),
        replace_attachments: bool = Form(False),
        edit_title: str = Form(""),
        notice_enabled: bool = Form(False),
        mail_scope: str = Form("internal"),
        mail_to: str = Form(""),
        mail_cc: str = Form(""),
        mail_subject: str = Form(""),
        mail_body: str = Form(""),
        files: List[UploadFile] = File(default=[]),
        session: Dict[str, Any] = Depends(_current_session),
        client: RedmineClient = Depends(_current_client),
    ) -> Dict[str, Any]:
        return await _build_release_plan(
            project_id=project_id,
            version_name=version_name,
            release_date=release_date,
            commit=commit,
            product_line=product_line,
            changelog=changelog,
            replace_attachments=replace_attachments,
            edit_title=edit_title,
            notice_enabled=notice_enabled,
            mail_scope=mail_scope,
            mail_to=mail_to,
            mail_cc=mail_cc,
            mail_subject=mail_subject,
            mail_body=mail_body,
            files=files,
            session=session,
            client=client,
            log_preflight=False,
            error_prefix="计划生成失败",
            include_summary=False,
        )

    @app.post("/api/releases/notice/send")
    async def api_send_release_notice(
        project_id: str = Form(...),
        wiki_title: str = Form(...),
        version_name: str = Form(""),
        mail_scope: str = Form("internal"),
        mail_to: str = Form(""),
        mail_cc: str = Form(""),
        mail_subject: str = Form(""),
        mail_body: str = Form(""),
        send_type: str = Form("manual"),
        files: List[UploadFile] = File(default=[]),
        session: Dict[str, Any] = Depends(_current_session),
        client: RedmineClient = Depends(_current_client),
    ) -> Dict[str, Any]:
        require_project_access(session, project_id)
        logs: List[str] = []
        normalized_send_type = send_type if send_type in {"manual", "retry", "resend"} else "manual"
        use_published_files = normalized_send_type == "resend"
        try:
            scope, to_addrs, cc_addrs = _validate_notice_preflight(
                session, mail_scope, mail_to, mail_cc, mail_subject, mail_body
            )
            if use_published_files:
                try:
                    file_rows = await run_in_threadpool(load_published_mail_attachments, client, project_id, wiki_title)
                except EmailSendError as exc:
                    _record_resend_failure(
                        session=session,
                        project_id=project_id,
                        wiki_title=wiki_title,
                        version_name=version_name,
                        scope=scope,
                        subject=mail_subject,
                        to_addrs=to_addrs,
                        cc_addrs=cc_addrs,
                        error_message=str(exc),
                    )
                    raise
                logs.append(f"补发邮件将附带已发布固件 {len(file_rows)} 个")
                for filename, _description, content in file_rows:
                    logs.append(f"- {filename} ({_size_text(len(content))})")
            else:
                file_rows = await run_in_threadpool(_read_mail_files, files)
            logs.append(
                f"邮件预检查通过：{_mail_scope_label(scope)}，收件人 {len(to_addrs)} 个，抄送 {len(cc_addrs)} 个"
            )
            message = await run_in_threadpool(
                _send_release_notice,
                session=session,
                client=client,
                project_id=project_id,
                wiki_title=wiki_title,
                version_name=version_name.strip(),
                file_rows=file_rows,
                mail_scope=scope,
                mail_to=to_addrs,
                mail_cc=cc_addrs,
                mail_subject=mail_subject,
                mail_body=mail_body,
                send_type=normalized_send_type,
            )
            logs.append(message)
            return {"ok": True, "message": message, "logs": logs}
        except (EmailSendError, RedmineError) as exc:
            logs.append(f"邮件发送失败：{exc}")
            return JSONResponse(status_code=400, content={"detail": str(exc), "logs": logs})
