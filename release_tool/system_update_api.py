"""管理员 Web 在线更新接口。"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import Depends, FastAPI, File, UploadFile
from pydantic import BaseModel

from .audit_log import record_audit
from .dependencies import _current_session, _json_error, _require_admin
from .system_update import (
    SystemUpdateError,
    apply_staged_update,
    get_update_status,
    rollback_update,
    schedule_process_restart,
    stage_update_package,
)


class SystemUpdateApplyRequest(BaseModel):
    token: str
    restart: bool = True
    install_requirements: bool = True


class SystemUpdateRollbackRequest(BaseModel):
    backup_id: str
    restart: bool = True


def register_system_update_routes(app: FastAPI) -> None:
    if getattr(app.state, "system_update_routes_registered", False):
        return
    app.state.system_update_routes_registered = True

    @app.get("/api/system-update/status")
    def api_system_update_status(
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, Any]:
        _require_admin(session)
        return get_update_status()

    @app.post("/api/system-update/upload")
    def api_system_update_upload(
        file: UploadFile = File(...),
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, Any]:
        _require_admin(session)
        try:
            result = stage_update_package(file.filename or "", file.file)
        except SystemUpdateError as exc:
            raise _json_error(str(exc), 400) from exc
        finally:
            try:
                file.file.close()
            except Exception:
                pass
        record_audit(
            actor=session.get("user_login", ""),
            action="system_update_uploaded",
            target_type="system",
            target_id=result["target_version"],
            details={
                "filename": result["filename"],
                "sha256": result["sha256"],
                "file_count": result["file_count"],
                "has_frontend_dist": result["has_frontend_dist"],
            },
        )
        return result

    @app.post("/api/system-update/apply")
    def api_system_update_apply(
        payload: SystemUpdateApplyRequest,
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, Any]:
        _require_admin(session)
        actor = session.get("user_login", "")
        try:
            result = apply_staged_update(
                payload.token,
                install_requirements=payload.install_requirements,
                actor=actor,
            )
        except SystemUpdateError as exc:
            raise _json_error(str(exc), 400) from exc

        record_audit(
            actor=actor,
            action="system_update_applied",
            target_type="system",
            target_id=result["target_version"],
            details={
                "previous_version": result["previous_version"],
                "backup_id": result["backup_id"],
                "applied_count": result["applied_count"],
                "restart": payload.restart,
            },
        )
        result["restarting"] = bool(payload.restart)
        if payload.restart:
            result["logs"].append("服务将在 1.5 秒后退出并由服务管理器自动重启...")
            schedule_process_restart(1.5)
        return result

    @app.post("/api/system-update/rollback")
    def api_system_update_rollback(
        payload: SystemUpdateRollbackRequest,
        session: Dict[str, Any] = Depends(_current_session),
    ) -> Dict[str, Any]:
        _require_admin(session)
        actor = session.get("user_login", "")
        try:
            result = rollback_update(payload.backup_id, actor=actor)
        except SystemUpdateError as exc:
            raise _json_error(str(exc), 400) from exc

        record_audit(
            actor=actor,
            action="system_update_rolled_back",
            target_type="system",
            target_id=result["target_version"],
            details={
                "previous_version": result["previous_version"],
                "backup_id": result["backup_id"],
                "restart": payload.restart,
            },
        )
        result["restarting"] = bool(payload.restart)
        if payload.restart:
            result["logs"].append("服务将在 1.5 秒后退出并由服务管理器自动重启...")
            schedule_process_restart(1.5)
        return result
