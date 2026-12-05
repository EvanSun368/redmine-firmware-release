"""管理员 Web 在线上传更新包、备份回滚与服务重启引擎。"""

from __future__ import annotations

import ast
import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from . import config_store
from .release_lock import PublishLockTimeout, acquire_publish_lock
from .version import APP_VERSION

logger = logging.getLogger(__name__)

UPDATE_LOCK_KEY = "system:update"
DEFAULT_MAX_UPDATE_MB = 100
MAX_UNCOMPRESSED_BYTES = 300 * 1024 * 1024
MAX_ZIP_ENTRIES = 5000
MAX_BACKUPS_TO_KEEP = 5
STAGING_TTL_SECONDS = 3600

# 仅允许更新应用代码与静态资源，严禁触碰 .redmine-release-tool / .venv / logs / production.env
ALLOWED_ROOT_FILES = {
    "main.py",
    "requirements.txt",
    "README.md",
    "run.bat",
}
ALLOWED_ROOT_DIRS = {
    "release_tool",
    "frontend/dist",
    "scripts",
    "docs",
}
PROTECTED_REL_PATHS = {
    "scripts/production.env",
}
SYNC_CLEAN_DIRS = {
    "release_tool",
    "frontend/dist",
}

_VERSION_ASSIGN_RE = re.compile(r'^\s*APP_VERSION\s*=\s*["\']([^"\']+)["\']', re.M)
_TOKEN_RE = re.compile(r"^[a-f0-9]{32}$")
_BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9._-]{4,80}$")


class SystemUpdateError(Exception):
    """系统更新校验或执行失败。"""


def web_update_enabled() -> bool:
    raw = os.environ.get("RELEASE_TOOL_ALLOW_WEB_UPDATE", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def max_update_bytes() -> int:
    raw = os.environ.get("RELEASE_TOOL_MAX_UPDATE_MB", str(DEFAULT_MAX_UPDATE_MB)).strip()
    try:
        mb = int(raw)
    except ValueError:
        mb = DEFAULT_MAX_UPDATE_MB
    return max(1, mb) * 1024 * 1024


def _project_root() -> Path:
    return config_store.PROJECT_ROOT.resolve()


def _staging_root() -> Path:
    path = config_store.config_dir() / "update_staging"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _backups_root() -> Path:
    path = config_store.config_dir() / "update_backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _normalize_zip_member(raw_name: str) -> str:
    name = (raw_name or "").replace("\\", "/").strip()
    while name.startswith("./"):
        name = name[2:]
    return name.rstrip("/")


def _is_symlink_info(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return mode == stat.S_IFLNK


def _validate_member_path(name: str) -> List[str]:
    if not name:
        return []
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise SystemUpdateError(f"更新包包含非法绝对路径：{name}")
    parts = [part for part in name.split("/") if part not in {"", "."}]
    if any(part == ".." for part in parts):
        raise SystemUpdateError(f"更新包包含非法路径穿越：{name}")
    return parts


def _detect_strip_prefix(member_parts_list: List[List[str]]) -> Optional[str]:
    """如果压缩包内所有文件都位于单一顶层目录（如 GitHub archive），自动剥离该前缀。"""
    non_empty = [parts for parts in member_parts_list if parts]
    if not non_empty:
        return None
    top_levels = {parts[0] for parts in non_empty}
    if len(top_levels) != 1:
        return None
    sole_top = next(iter(top_levels))
    if sole_top in ALLOWED_ROOT_FILES or sole_top in {"release_tool", "frontend", "scripts", "docs"}:
        return None
    if any(len(parts) >= 2 and parts[1] == "main.py" for parts in non_empty):
        return sole_top
    if any(len(parts) >= 3 and parts[1] == "release_tool" and parts[2] == "version.py" for parts in non_empty):
        return sole_top
    return None


def _is_allowed_rel_path(rel_posix: str) -> bool:
    if not rel_posix or rel_posix in PROTECTED_REL_PATHS:
        return False
    if "__pycache__" in rel_posix.split("/") or rel_posix.endswith((".pyc", ".pyo")):
        return False
    if rel_posix in ALLOWED_ROOT_FILES:
        return True
    for allowed_dir in ALLOWED_ROOT_DIRS:
        if rel_posix == allowed_dir or rel_posix.startswith(f"{allowed_dir}/"):
            return True
    return False


def _extract_version_from_file(version_file: Path) -> str:
    if not version_file.is_file():
        raise SystemUpdateError("更新包缺少 release_tool/version.py，无法识别目标版本。")
    text = version_file.read_text(encoding="utf-8")
    match = _VERSION_ASSIGN_RE.search(text)
    if not match:
        raise SystemUpdateError("更新包中的 release_tool/version.py 未定义有效的 APP_VERSION。")
    return match.group(1).strip()


def _validate_python_syntax(extracted_root: Path) -> None:
    for py_file in extracted_root.rglob("*.py"):
        try:
            source = py_file.read_text(encoding="utf-8")
            ast.parse(source, filename=str(py_file.relative_to(extracted_root)))
        except (UnicodeDecodeError, SyntaxError) as exc:
            rel = py_file.relative_to(extracted_root).as_posix()
            raise SystemUpdateError(f"更新包中的 Python 文件存在语法错误：{rel}（{exc}）") from exc


def _cleanup_expired_staging() -> None:
    root = _staging_root()
    cutoff = time.time() - STAGING_TTL_SECONDS
    for child in root.iterdir():
        if not child.is_dir():
            continue
        try:
            if child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


def _prune_old_backups() -> None:
    root = _backups_root()
    backups = sorted(
        [item for item in root.iterdir() if item.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in backups[MAX_BACKUPS_TO_KEEP:]:
        shutil.rmtree(stale, ignore_errors=True)


def list_backups() -> List[Dict[str, Any]]:
    root = _backups_root()
    rows: List[Dict[str, Any]] = []
    for item in sorted([p for p in root.iterdir() if p.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True):
        version_file = item / "release_tool" / "version.py"
        version = ""
        if version_file.is_file():
            try:
                version = _extract_version_from_file(version_file)
            except SystemUpdateError:
                version = ""
        rows.append(
            {
                "backup_id": item.name,
                "version": version or "未知",
                "created_at": datetime.fromtimestamp(item.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    return rows


def get_update_status() -> Dict[str, Any]:
    return {
        "current_version": APP_VERSION,
        "web_update_enabled": web_update_enabled(),
        "max_update_mb": max_update_bytes() // (1024 * 1024),
        "backups": list_backups(),
    }


def stage_update_package(filename: str, stream: BinaryIO) -> Dict[str, Any]:
    """流式接收并校验 .zip 更新包，解压白名单文件至暂存目录并返回预览信息。"""
    if not web_update_enabled():
        raise SystemUpdateError("当前环境已通过 RELEASE_TOOL_ALLOW_WEB_UPDATE=0 禁用 Web 在线更新。")

    clean_name = Path(filename or "").name.strip()
    if not clean_name or not clean_name.lower().endswith(".zip"):
        raise SystemUpdateError("请上传 .zip 格式的更新包。")

    _cleanup_expired_staging()
    token = uuid.uuid4().hex
    stage_dir = _staging_root() / token
    extracted_dir = stage_dir / "extracted"
    package_path = stage_dir / "package.zip"
    stage_dir.mkdir(parents=True, exist_ok=True)
    extracted_dir.mkdir(parents=True, exist_ok=True)

    limit = max_update_bytes()
    hasher = hashlib.sha256()
    total_written = 0

    try:
        with package_path.open("wb") as out:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > limit:
                    raise SystemUpdateError(f"更新包大小超过上限（最大 {limit // (1024 * 1024)} MB）。")
                hasher.update(chunk)
                out.write(chunk)

        if total_written == 0:
            raise SystemUpdateError("上传的更新包为空文件。")

        try:
            zf = zipfile.ZipFile(package_path, "r")
        except zipfile.BadZipFile as exc:
            raise SystemUpdateError("上传的文件不是有效的 ZIP 压缩包。") from exc

        with zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise SystemUpdateError(f"更新包包含过多条目（超过 {MAX_ZIP_ENTRIES} 个）。")

            total_uncompressed = 0
            parsed_entries: List[Tuple[zipfile.ZipInfo, List[str]]] = []
            for info in infos:
                if _is_symlink_info(info):
                    raise SystemUpdateError(f"更新包不允许包含符号链接：{info.filename}")
                norm = _normalize_zip_member(info.filename)
                parts = _validate_member_path(norm)
                if not parts:
                    continue
                if not info.is_dir():
                    total_uncompressed += int(info.file_size or 0)
                    if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                        raise SystemUpdateError("更新包解压后体积过大（超过 300 MB），已拒绝。")
                    parsed_entries.append((info, parts))

            strip_prefix = _detect_strip_prefix([parts for _, parts in parsed_entries])
            extracted_files: List[str] = []
            skipped_count = 0

            for info, parts in parsed_entries:
                rel_parts = parts[1:] if strip_prefix and parts[0] == strip_prefix else parts
                if not rel_parts:
                    continue
                rel_posix = "/".join(rel_parts)
                if not _is_allowed_rel_path(rel_posix):
                    skipped_count += 1
                    continue
                target = (extracted_dir / Path(*rel_parts)).resolve()
                if not str(target).startswith(str(extracted_dir.resolve())):
                    raise SystemUpdateError(f"更新包路径越界：{rel_posix}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=65536)
                extracted_files.append(rel_posix)

        if not extracted_files:
            raise SystemUpdateError("更新包中未找到可更新的应用文件（需要包含 main.py 和 release_tool/）。")
        if not (extracted_dir / "main.py").is_file():
            raise SystemUpdateError("更新包缺少入口文件 main.py。")

        target_version = _extract_version_from_file(extracted_dir / "release_tool" / "version.py")
        _validate_python_syntax(extracted_dir)

        has_frontend_dist = (extracted_dir / "frontend" / "dist" / "index.html").is_file()
        staged_req = extracted_dir / "requirements.txt"
        live_req = _project_root() / "requirements.txt"
        requirements_changed = False
        if staged_req.is_file():
            live_text = live_req.read_text(encoding="utf-8") if live_req.is_file() else ""
            requirements_changed = staged_req.read_text(encoding="utf-8").strip() != live_text.strip()

        warnings: List[str] = []
        if target_version == APP_VERSION:
            warnings.append(f"目标版本号与当前运行版本相同（v{APP_VERSION}），仍可覆盖更新。")
        if not has_frontend_dist:
            warnings.append("更新包未包含 frontend/dist/index.html，本次仅更新后端代码，前端静态页面保持不变。")
        if requirements_changed:
            warnings.append("检测到 requirements.txt 有变更，应用更新时将尝试自动执行 pip install。")
        if skipped_count > 0:
            warnings.append(f"已自动忽略 {skipped_count} 个非应用目录或受保护文件（不会影响数据库、虚拟环境与生产配置）。")

        return {
            "token": token,
            "filename": clean_name,
            "sha256": hasher.hexdigest(),
            "size_bytes": total_written,
            "current_version": APP_VERSION,
            "target_version": target_version,
            "has_frontend_dist": has_frontend_dist,
            "requirements_changed": requirements_changed,
            "file_count": len(extracted_files),
            "changed_files_sample": sorted(extracted_files)[:30],
            "warnings": warnings,
        }
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise


def _copy_live_to_backup(root: Path, backup_dir: Path) -> None:
    backup_dir.mkdir(parents=True, exist_ok=True)
    for rel_file in ALLOWED_ROOT_FILES:
        src = root / rel_file
        if src.is_file():
            dst = backup_dir / rel_file
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    for rel_dir in ALLOWED_ROOT_DIRS:
        src_dir = root / Path(*rel_dir.split("/"))
        if not src_dir.is_dir():
            continue
        for item in src_dir.rglob("*"):
            if not item.is_file():
                continue
            rel_posix = item.relative_to(root).as_posix()
            if not _is_allowed_rel_path(rel_posix):
                continue
            dst = backup_dir / Path(*rel_posix.split("/"))
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dst)


def _sync_source_into_root(source_dir: Path, root: Path) -> List[str]:
    """将源目录中的允许文件同步至项目根目录，并对代码/静态资源目录清理已移除的旧文件。"""
    applied: List[str] = []
    source_files: Dict[str, Path] = {}
    for item in source_dir.rglob("*"):
        if not item.is_file():
            continue
        rel_posix = item.relative_to(source_dir).as_posix()
        if not _is_allowed_rel_path(rel_posix):
            continue
        source_files[rel_posix] = item

    # 先拷贝覆盖所有新文件
    for rel_posix, src in sorted(source_files.items()):
        dst = root / Path(*rel_posix.split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        applied.append(rel_posix)

    # 对本次更新中包含的 SYNC_CLEAN_DIRS 清理旧版残留文件
    for clean_dir in SYNC_CLEAN_DIRS:
        has_dir_in_source = any(rel.startswith(f"{clean_dir}/") for rel in source_files)
        if not has_dir_in_source:
            continue
        live_dir = root / Path(*clean_dir.split("/"))
        if not live_dir.is_dir():
            continue
        for existing in list(live_dir.rglob("*")):
            if not existing.is_file():
                continue
            rel_posix = existing.relative_to(root).as_posix()
            if not _is_allowed_rel_path(rel_posix):
                continue
            if rel_posix not in source_files:
                try:
                    existing.unlink()
                except OSError:
                    logger.warning("Failed to remove obsolete file during update: %s", rel_posix)
    return applied


def _install_requirements(root: Path, logs: List[str]) -> bool:
    req_file = root / "requirements.txt"
    if not req_file.is_file():
        return False
    logs.append("检测到依赖变化，开始执行 pip install -r requirements.txt ...")
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", str(req_file)],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-800:]
        raise SystemUpdateError(f"安装 Python 依赖失败（exit={proc.returncode}）：{detail}")
    logs.append("Python 依赖安装完成。")
    return True


def apply_staged_update(
    token: str,
    *,
    install_requirements: bool = True,
    actor: str = "",
) -> Dict[str, Any]:
    if not web_update_enabled():
        raise SystemUpdateError("当前环境已禁用 Web 在线更新。")
    if not _TOKEN_RE.fullmatch(token or ""):
        raise SystemUpdateError("更新会话令牌无效，请重新上传更新包。")

    stage_dir = _staging_root() / token
    extracted_dir = stage_dir / "extracted"
    if not extracted_dir.is_dir():
        raise SystemUpdateError("暂存的更新包不存在或已过期，请重新上传。")

    root = _project_root()
    logs: List[str] = []

    try:
        with acquire_publish_lock(UPDATE_LOCK_KEY, owner=f"{actor or 'admin'}:{uuid.uuid4().hex[:8]}", wait_seconds=5):
            target_version = _extract_version_from_file(extracted_dir / "release_tool" / "version.py")
            safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", APP_VERSION)
            backup_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_v{safe_ver}"
            backup_dir = _backups_root() / backup_id

            logs.append(f"开始备份当前版本 v{APP_VERSION} 至 {backup_id} ...")
            _copy_live_to_backup(root, backup_dir)
            logs.append("当前版本备份完成。")

            staged_req = extracted_dir / "requirements.txt"
            live_req = root / "requirements.txt"
            req_changed = False
            if staged_req.is_file():
                live_text = live_req.read_text(encoding="utf-8") if live_req.is_file() else ""
                req_changed = staged_req.read_text(encoding="utf-8").strip() != live_text.strip()

            requirements_installed = False
            try:
                logs.append(f"正在写入新版本 v{target_version} 文件 ...")
                applied = _sync_source_into_root(extracted_dir, root)
                logs.append(f"已更新 {len(applied)} 个应用文件。")
                if install_requirements and req_changed:
                    requirements_installed = _install_requirements(root, logs)
            except Exception as exc:
                logs.append(f"更新失败，正在自动回滚至备份 {backup_id}：{exc}")
                try:
                    _sync_source_into_root(backup_dir, root)
                    logs.append("自动回滚完成，已恢复原版本文件。")
                except Exception as rollback_exc:
                    logger.exception("Auto-rollback failed after update error")
                    raise SystemUpdateError(f"更新失败且自动回滚异常：{exc}；回滚错误：{rollback_exc}") from exc
                if isinstance(exc, SystemUpdateError):
                    raise
                raise SystemUpdateError(f"应用更新失败并已回滚：{exc}") from exc

            _prune_old_backups()
            shutil.rmtree(stage_dir, ignore_errors=True)
            logs.append(f"版本更新文件已就绪：v{APP_VERSION} -> v{target_version}。")

            return {
                "ok": True,
                "previous_version": APP_VERSION,
                "target_version": target_version,
                "backup_id": backup_id,
                "applied_count": len(applied),
                "requirements_installed": requirements_installed,
                "logs": logs,
            }
    except PublishLockTimeout as exc:
        raise SystemUpdateError("已有管理员正在执行系统更新，请稍后再试。") from exc


def rollback_update(backup_id: str, *, actor: str = "") -> Dict[str, Any]:
    if not web_update_enabled():
        raise SystemUpdateError("当前环境已禁用 Web 在线更新。")
    if not _BACKUP_ID_RE.fullmatch(backup_id or ""):
        raise SystemUpdateError("备份标识无效。")

    backup_dir = (_backups_root() / backup_id).resolve()
    if not str(backup_dir).startswith(str(_backups_root().resolve())) or not backup_dir.is_dir():
        raise SystemUpdateError("指定的备份不存在。")

    root = _project_root()
    logs: List[str] = []
    try:
        with acquire_publish_lock(UPDATE_LOCK_KEY, owner=f"{actor or 'admin'}:{uuid.uuid4().hex[:8]}", wait_seconds=5):
            target_version = _extract_version_from_file(backup_dir / "release_tool" / "version.py")
            logs.append(f"开始从备份 {backup_id}（v{target_version}）恢复文件 ...")
            applied = _sync_source_into_root(backup_dir, root)
            logs.append(f"已恢复 {len(applied)} 个文件至 v{target_version}。")
            return {
                "ok": True,
                "previous_version": APP_VERSION,
                "target_version": target_version,
                "backup_id": backup_id,
                "applied_count": len(applied),
                "logs": logs,
            }
    except PublishLockTimeout as exc:
        raise SystemUpdateError("已有管理员正在执行系统更新或回滚，请稍后再试。") from exc


def schedule_process_restart(delay_seconds: float = 1.5) -> None:
    """延迟退出当前进程，交由 NSSM / Windows 服务或守护进程自动拉起新版本。"""
    def _exit_worker() -> None:
        time.sleep(max(0.2, delay_seconds))
        logger.info("Exiting process for system update restart...")
        os._exit(0)

    thread = threading.Thread(target=_exit_worker, name="system-update-restart", daemon=True)
    thread.start()
