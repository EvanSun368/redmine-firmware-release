"""Redmine REST API 客户端。"""

from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import quote, urljoin, urlparse

import requests


class RedmineError(Exception):
    pass


class RedmineNotFound(RedmineError):
    pass


class RedmineConflict(RedmineError):
    pass


VERSION_DESCRIPTION_LIMIT = 255
RETRY_STATUS_CODES = {429, 502, 503, 504}


def _limit_version_description(value: str) -> str:
    text = (value or "").strip()
    if len(text) <= VERSION_DESCRIPTION_LIMIT:
        return text
    return text[: VERSION_DESCRIPTION_LIMIT - 3].rstrip() + "..."


class RedmineClient:
    def __init__(
        self,
        base_url: str,
        username: str = "",
        password: str = "",
        *,
        api_key: str = "",
        auth_mode: str = "password",
    ):
        self.base_url = base_url.rstrip("/")
        self.auth_mode = auth_mode
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json; charset=utf-8"})

        api_key = (api_key or "").strip()
        if auth_mode == "api_key" or api_key:
            if not api_key:
                raise RedmineError("请填写 Redmine API Key")
            self.session.headers.update({"X-Redmine-API-Key": api_key})
        else:
            self.session.auth = (username, password)

    def close(self) -> None:
        close_fn = getattr(self.session, "close", None)
        if callable(close_fn):
            close_fn()

    def __enter__(self) -> RedmineClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _effective_timeout(self, read_timeout: int) -> tuple[int, int] | int:
        if isinstance(self.session, requests.Session):
            return (min(10, read_timeout), read_timeout)
        return read_timeout

    def _validate_same_origin_url(self, url: str) -> str:
        raw = (url or "").strip()
        if not raw or raw.startswith("//"):
            raise RedmineError(f"拒绝访问非法或非同源地址：{url}")
        resolved = f"{self.base_url}{raw}" if raw.startswith("/") else raw
        base_parsed = urlparse(self.base_url)
        target_parsed = urlparse(resolved)
        if (
            target_parsed.scheme.lower() not in {"http", "https"}
            or target_parsed.scheme.lower() != base_parsed.scheme.lower()
            or target_parsed.netloc.lower() != base_parsed.netloc.lower()
        ):
            raise RedmineError(f"拒绝访问非同源附件地址：{url}")
        return resolved

    def _retry_count(self) -> int:
        try:
            return max(0, int(os.environ.get("RELEASE_TOOL_REDMINE_RETRIES", "2")))
        except ValueError:
            return 2

    def _retry_methods(self) -> set[str]:
        methods = {"GET", "PUT"}
        configured = os.environ.get("RELEASE_TOOL_REDMINE_RETRY_METHODS", "")
        if configured:
            methods = {item.strip().upper() for item in configured.split(",") if item.strip()}
        return methods

    def _timeout_seconds(self, env_name: str, default: int) -> int:
        try:
            return max(1, int(os.environ.get(env_name, str(default))))
        except ValueError:
            return default

    def _request_timeout(self) -> int:
        return self._timeout_seconds("RELEASE_TOOL_REDMINE_TIMEOUT", 60)

    def _file_timeout(self) -> int:
        return self._timeout_seconds("RELEASE_TOOL_REDMINE_FILE_TIMEOUT", 120)

    def _retry_delay(self, attempt: int, resp: requests.Response | None = None) -> float:
        retry_after = (resp.headers.get("Retry-After", "") if resp is not None else "").strip()
        if retry_after:
            try:
                return min(max(float(retry_after), 0.0), 5.0)
            except ValueError:
                pass
        return min(0.2 * attempt, 1.0)

    def _should_retry(self, method: str, path: str) -> bool:
        method = method.upper()
        if method == "POST" and path.endswith("/files.json"):
            return False
        return method in self._retry_methods()

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _request(self, method: str, path: str, **kwargs) -> Any:
        method = method.upper()
        wiki_payload = (kwargs.get("json") or {}).get("wiki_page", {})
        versioned_wiki_put = method == "PUT" and wiki_payload.get("version") is not None
        max_attempts = 1 + self._retry_count() if self._should_retry(method, path) and not versioned_wiki_put else 1
        last_error: requests.RequestException | None = None
        resp: requests.Response | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                resp = self.session.request(
                    method,
                    self._url(path),
                    timeout=self._effective_timeout(self._request_timeout()),
                    **kwargs,
                )
            except requests.RequestException as exc:
                last_error = exc
                if attempt < max_attempts:
                    time.sleep(self._retry_delay(attempt))
                    continue
                raise RedmineError(f"Redmine {method} {path} 请求失败：{exc}") from exc

            if resp.status_code in RETRY_STATUS_CODES and attempt < max_attempts:
                time.sleep(self._retry_delay(attempt, resp))
                continue
            break
        else:
            raise RedmineError(f"Redmine {method} {path} 请求失败：{last_error}")

        if resp is None:
            raise RedmineError(f"Redmine {method} {path} 请求失败：未收到响应")
        if resp.status_code == 401:
            raise RedmineError("登录失败：用户名密码或 API Key 错误，或无 API 访问权限")
        if resp.status_code == 403:
            raise RedmineError(f"权限不足：{path}")
        if resp.status_code == 404:
            raise RedmineNotFound(f"资源不存在：{path}")
        if resp.status_code == 409:
            raise RedmineConflict("Wiki 页面已被其他用户修改，请刷新后重试，避免覆盖他人改动")
        if resp.status_code >= 400:
            detail = resp.text[:500]
            raise RedmineError(f"Redmine {method} {path} 返回 HTTP {resp.status_code}: {detail}")
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            detail = resp.text[:500]
            raise RedmineError(f"Redmine {method} {path} 返回了无法解析的 JSON: {detail}") from exc

    def test_login(self) -> dict[str, Any]:
        return self._request("GET", "/my/account.json")

    def list_projects(self, *, membership: bool = False) -> list[dict[str, Any]]:
        projects: list[dict[str, Any]] = []
        offset = 0
        limit = 100
        membership_param = "&membership=true" if membership else ""
        while True:
            data = self._request("GET", f"/projects.json?limit={limit}&offset={offset}{membership_param}")
            if not isinstance(data, dict):
                break
            batch = data.get("projects") or []
            if not batch:
                break
            projects.extend(batch)
            total = data.get("total_count", len(projects))
            offset += len(batch)
            if offset >= int(total or 0):
                break
        return [p for p in projects if p.get("status") != 5]

    def get_wiki_index(self, project_id: str) -> list[dict[str, Any]]:
        data = self._request("GET", f"/projects/{quote(project_id, safe='')}/wiki/index.json")
        return data.get("wiki_pages", [])

    def get_wiki_page(self, project_id: str, title: str, *, include_attachments: bool = False) -> dict[str, Any] | None:
        suffix = "?include=attachments" if include_attachments else ""
        try:
            data = self._request(
                "GET",
                f"/projects/{quote(project_id, safe='')}/wiki/{quote(title, safe='')}.json{suffix}",
            )
            return data.get("wiki_page")
        except RedmineNotFound:
            return None

    def put_wiki_page(
        self,
        project_id: str,
        title: str,
        text: str,
        comment: str = "",
        parent_title: str | None = None,
        is_start_page: bool = False,
        version: int | None = None,
    ) -> None:
        payload: dict[str, Any] = {"wiki_page": {"text": text, "comments": comment}}
        if parent_title:
            payload["wiki_page"]["parent_title"] = parent_title
        if is_start_page:
            payload["wiki_page"]["is_start_page"] = True
        if version is not None:
            payload["wiki_page"]["version"] = int(version)
        self._request(
            "PUT",
            f"/projects/{quote(project_id, safe='')}/wiki/{quote(title, safe='')}.json",
            json=payload,
        )

    def delete_wiki_page(self, project_id: str, title: str) -> None:
        try:
            self._request(
                "DELETE",
                f"/projects/{quote(project_id, safe='')}/wiki/{quote(title, safe='')}.json",
            )
        except RedmineNotFound:
            return

    def list_versions(self, project_id: str) -> list[dict[str, Any]]:
        versions: list[dict[str, Any]] = []
        offset = 0
        limit = 100
        while True:
            data = self._request(
                "GET",
                f"/projects/{quote(project_id, safe='')}/versions.json?limit={limit}&offset={offset}",
            )
            if not isinstance(data, dict):
                break
            batch = data.get("versions") or []
            if not batch:
                break
            versions.extend(batch)
            total = data.get("total_count", len(versions))
            offset += len(batch)
            if offset >= int(total or 0):
                break
        return versions

    def create_version(
        self,
        project_id: str,
        name: str,
        due_date: str,
        description: str,
    ) -> dict[str, Any]:
        payload = {
            "version": {
                "name": name,
                "status": "open",
                "due_date": due_date,
                "description": _limit_version_description(description),
            }
        }
        data = self._request("POST", f"/projects/{quote(project_id, safe='')}/versions.json", json=payload)
        return data["version"]

    def update_version(self, version_id: int, **fields: Any) -> None:
        if "description" in fields:
            fields["description"] = _limit_version_description(str(fields.get("description") or ""))
        self._request("PUT", f"/versions/{version_id}.json", json={"version": fields})

    def upload_file(self, filename: str, content: Any) -> str:
        upload_url = f"{self.base_url}/uploads.json?filename={quote(filename, safe='')}"
        timeout = self._effective_timeout(self._file_timeout())
        try:
            if isinstance(content, Path):
                with content.open("rb") as stream:
                    resp = self.session.post(
                        upload_url,
                        data=stream,
                        headers={"Content-Type": "application/octet-stream"},
                        timeout=timeout,
                    )
            else:
                if hasattr(content, "seek"):
                    content.seek(0)
                resp = self.session.post(
                    upload_url,
                    data=content,
                    headers={"Content-Type": "application/octet-stream"},
                    timeout=timeout,
                )
                if hasattr(content, "seek"):
                    content.seek(0)
        except requests.RequestException as exc:
            raise RedmineError(f"上传失败 {filename}: {exc}") from exc
        if resp.status_code >= 400:
            raise RedmineError(f"上传失败 {filename}: HTTP {resp.status_code} {resp.text[:200]}")
        try:
            data = resp.json()
            token = data["upload"]["token"]
        except (ValueError, KeyError, TypeError) as exc:
            raise RedmineError(f"上传失败 {filename}: Redmine 返回内容无法解析") from exc
        return token

    def _open_download_stream(self, content_url: str) -> Any:
        current_url = self._validate_same_origin_url(content_url)
        timeout = self._effective_timeout(self._file_timeout())
        is_real_session = isinstance(self.session, requests.Session)
        for _ in range(6):
            try:
                if is_real_session:
                    resp = self.session.get(
                        current_url,
                        timeout=timeout,
                        stream=True,
                        allow_redirects=False,
                    )
                else:
                    resp = self.session.get(current_url, timeout=timeout)
            except requests.RequestException as exc:
                raise RedmineError(f"下载附件失败: {exc}") from exc

            if 300 <= resp.status_code < 400:
                location = (getattr(resp, "headers", {}) or {}).get("Location") or (getattr(resp, "headers", {}) or {}).get("location")
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    close_fn()
                if not location:
                    raise RedmineError(f"下载附件失败: HTTP {resp.status_code} 缺少重定向地址")
                current_url = self._validate_same_origin_url(urljoin(current_url, location))
                continue

            if resp.status_code >= 400:
                detail = resp.text[:200]
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    close_fn()
                raise RedmineError(f"下载附件失败: HTTP {resp.status_code} {detail}")
            return resp
        raise RedmineError("下载附件失败: 重定向次数过多")

    def _iter_download_chunks(self, resp: Any) -> Iterator[bytes]:
        iter_content = getattr(resp, "iter_content", None)
        if callable(iter_content):
            for chunk in iter_content(chunk_size=65536):
                if chunk:
                    yield chunk
        else:
            data = getattr(resp, "content", b"")
            if data:
                yield data

    def download_content_url(self, content_url: str, max_bytes: Optional[int] = None) -> bytes:
        resp = self._open_download_stream(content_url)
        buf = bytearray()
        try:
            for chunk in self._iter_download_chunks(resp):
                if max_bytes is not None and len(buf) + len(chunk) > max_bytes:
                    raise RedmineError(f"下载附件大小超过限制（最大 {max_bytes} 字节）")
                buf.extend(chunk)
        except requests.RequestException as exc:
            raise RedmineError(f"下载附件失败: {exc}") from exc
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()
        return bytes(buf)

    def download_content_to_file(
        self,
        content_url: str,
        dest_path: Path,
        max_bytes: Optional[int] = None,
    ) -> int:
        resp = self._open_download_stream(content_url)
        total = 0
        try:
            with Path(dest_path).open("wb") as handle:
                for chunk in self._iter_download_chunks(resp):
                    total += len(chunk)
                    if max_bytes is not None and total > max_bytes:
                        raise RedmineError(f"下载附件大小超过限制（最大 {max_bytes} 字节）")
                    handle.write(chunk)
        except Exception:
            try:
                Path(dest_path).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()
        return total

    def sha256_content_url(self, content_url: str, max_bytes: Optional[int] = None) -> str:
        resp = self._open_download_stream(content_url)
        digest = hashlib.sha256()
        total = 0
        try:
            for chunk in self._iter_download_chunks(resp):
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise RedmineError(f"下载附件大小超过限制（最大 {max_bytes} 字节）")
                digest.update(chunk)
        except requests.RequestException as exc:
            raise RedmineError(f"下载附件失败: {exc}") from exc
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()
        return digest.hexdigest()

    def list_project_files(self, project_id: str) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        offset = 0
        limit = 100
        while True:
            data = self._request(
                "GET",
                f"/projects/{quote(project_id, safe='')}/files.json?limit={limit}&offset={offset}",
            )
            if not isinstance(data, dict):
                return files
            batch = data.get("files", [])
            files.extend(batch)
            total = data.get("total_count")
            if total is None:
                break
            if not batch:
                break
            offset += limit
            if len(files) >= int(total or 0):
                break
        return files

    def create_project_file(
        self,
        project_id: str,
        version_id: int,
        filename: str,
        token: str,
        description: str = "",
    ) -> dict[str, Any]:
        file_payload: dict[str, Any] = {
            "token": token,
            "filename": filename,
            "content_type": "application/octet-stream",
            "version_id": version_id,
        }
        if (description or "").strip():
            file_payload["description"] = description.strip()
        payload = {"file": file_payload}
        data = self._request("POST", f"/projects/{quote(project_id, safe='')}/files.json", json=payload)
        return data.get("file", {}) if isinstance(data, dict) else {}

    def get_project(self, project_id: str, include: str = "") -> dict[str, Any]:
        suffix = f"?include={quote(include, safe='')}" if include else ""
        data = self._request("GET", f"/projects/{quote(project_id, safe='')}.json{suffix}")
        if isinstance(data, dict) and isinstance(data.get("project"), dict):
            return data["project"]
        return data if isinstance(data, dict) else {}

    def list_memberships(self, project_id: str) -> list[dict[str, Any]]:
        return self._collect_pages(
            f"/projects/{quote(project_id, safe='')}/memberships.json",
            "memberships",
        )

    def list_users(self) -> list[dict[str, Any]]:
        return self._collect_pages("/users.json?status=1", "users")

    def list_issue_priorities(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/enumerations/issue_priorities.json")
        if not isinstance(data, dict):
            return []
        return list(data.get("issue_priorities") or [])

    def list_issues(self, project_id: str, *, limit_cap: int = 5000) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        offset = 0
        limit = 100
        while len(issues) < limit_cap:
            data = self._request(
                "GET",
                f"/issues.json?project_id={quote(project_id, safe='')}&status_id=*&limit={limit}&offset={offset}",
            )
            if not isinstance(data, dict):
                break
            batch = data.get("issues") or []
            issues.extend(batch)
            total = int(data.get("total_count") or len(issues))
            offset += limit
            if not batch or offset >= total:
                break
        return issues[:limit_cap]

    def create_issue(self, project_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        payload = {"issue": {"project_id": project_id, **fields}}
        data = self._request("POST", "/issues.json", json=payload)
        if not isinstance(data, dict) or not isinstance(data.get("issue"), dict):
            raise RedmineError("Redmine 创建问题成功，但返回内容无法解析")
        return data["issue"]

    def _collect_pages(self, path: str, collection_key: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        offset = 0
        limit = 100
        separator = "&" if "?" in path else "?"
        while True:
            data = self._request("GET", f"{path}{separator}limit={limit}&offset={offset}")
            if not isinstance(data, dict):
                return items
            batch = data.get(collection_key) or []
            items.extend(batch)
            total = data.get("total_count")
            if total is None or not batch:
                break
            offset += limit
            if len(items) >= int(total):
                break
        return items


RELEASE_PAGE_RE = re.compile(r"^Release_[A-Za-z0-9_+-]+(?:_NP500)?_FW_", re.I)
