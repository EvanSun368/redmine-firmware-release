"""Generic migration from legacy Changelog wiki pages to managed Release pages."""

from __future__ import annotations

import hashlib
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from .index_sync import IndexSync
from .redmine_api import RELEASE_PAGE_RE, RedmineClient, RedmineError
from .release_mode_converter import ReleaseModeConverter
from .release_page import (
    ReleaseForm,
    build_inline_release_block,
    build_release_markdown,
    extract_inline_release_block,
    replace_inline_release_block,
)
from .wiki_config import CONFIG_BEGIN, CONFIG_END, CONFIG_PAGE_TITLE, parse_release_wiki_config

DEFAULT_ENTRY_PAGES = ["Changelog"]
VERSION_HEADING_RE = re.compile(
    r"(?m)^(?:h[12]\.\s*|#{1,2}\s*)version\s*:?\s*(?P<version>[^\s(]+)\s*\((?P<date>\d{4}-\d{2}-\d{2})\)"
    r"[^\n]*\r?$",
    re.I,
)
CHANGELOG_TITLE_RE = re.compile(r"(?im)^(?:#|h1\.)\s*Changelog\s+for\s+(?P<model>[^\r\n]+?)\s*$")
SECTION_HEADING_RE = re.compile(r"(?m)^(?:#(?!#)|h1\.)\s*(?P<title>[^\r\n]+?)\s*$")
NON_VERSION_HEADING_RE = re.compile(r"(?im)^(?:#{1,2}|h[12]\.)\s*(?!version\b)[^\r\n]+?\s*$")
ATTACHMENT_RE = re.compile(r'attachment:(?:"([^"\r\n]+)"|([^\s;,，；]+))', re.I)


@dataclass
class LegacyAttachmentRef:
    filename: str
    attachment: Optional[Dict[str, Any]] = None


@dataclass
class LegacyRelease:
    model: str
    category_title: str
    source_page: str
    version: str
    date: str
    commit: str
    changelog_items: List[str]
    attachments: List[LegacyAttachmentRef] = field(default_factory=list)
    target_wiki_title: str = ""

    @property
    def version_name(self) -> str:
        return self.version

    @property
    def wiki_title(self) -> str:
        if self.target_wiki_title:
            return self.target_wiki_title
        suffix = self.version.replace(".", "_")
        return f"Release_{self.model}_FW_{suffix}"


@dataclass
class LegacySourcePage:
    title: str
    model: str
    release_count: int
    attachment_ref_count: int
    matched_attachment_count: int


class LegacyChangelogMigrator:
    def __init__(
        self,
        client: RedmineClient,
        project_id: str,
        entry_pages: Optional[List[str]] = None,
        log_callback: Optional[Callable[[str], None]] = None,
        release_detail_mode: str = "auto",
    ):
        self.client = client
        self.project_id = project_id
        self.entry_pages = [item.strip() for item in (entry_pages or DEFAULT_ENTRY_PAGES) if item.strip()]
        self._log_callback = log_callback
        self.release_detail_mode = self._normalize_detail_mode(release_detail_mode)
        self._wiki_index: Optional[List[Dict[str, Any]]] = None
        self._pages: Dict[str, Optional[Dict[str, Any]]] = {}

    def _log(self, message: str) -> None:
        if self._log_callback:
            self._log_callback(message)

    def _normalize_detail_mode(self, value: str | None) -> str:
        mode = (value or "auto").strip().lower()
        return mode if mode in {"auto", "inline", "page"} else "auto"

    def _selected_detail_mode(self) -> str:
        if self.release_detail_mode in {"inline", "page"}:
            return self.release_detail_mode
        page = self.client.get_wiki_page(self.project_id, CONFIG_PAGE_TITLE)
        if page:
            config = parse_release_wiki_config(page.get("text", ""))
            if config and config.release_detail_mode in {"inline", "page"}:
                return config.release_detail_mode
        if hasattr(self.client, "get_wiki_index"):
            titles = [str(item.get("title") or "") for item in self._get_wiki_index()]
            if any(RELEASE_PAGE_RE.match(title) for title in titles):
                return "page"
        return "inline"

    def preview(self) -> Dict[str, Any]:
        releases, sources, warnings = self.scan()
        categories = self._release_categories(releases)
        single_list = len(categories) <= 1
        detail_mode = self._selected_detail_mode()
        if not releases:
            adoption = self._existing_release_adoption_preview(detail_mode)
            if adoption:
                return adoption
        existing_versions = {item.get("name", ""): item for item in self.client.list_versions(self.project_id)}
        existing_titles = {item.get("title", "") for item in self._get_wiki_index()}
        project_files: List[Dict[str, Any]] = []
        can_read_project_files = True
        try:
            project_files = self.client.list_project_files(self.project_id)
        except RedmineError as exc:
            can_read_project_files = False
            warnings.append(f"无法读取项目文件列表：{exc}。预览无法判断项目文件是否已存在，执行带附件迁移前需要先开通项目文件权限。")

        version_names = {item.version_name for item in releases}
        release_titles = {item.wiki_title for item in releases}
        attachment_refs = [att for item in releases for att in item.attachments]
        matched_refs = [att for att in attachment_refs if att.attachment]
        unmatched_refs = [att for att in attachment_refs if not att.attachment]
        existing_file_keys = self._existing_file_keys(project_files)
        existing_file_count = 0
        upload_count = 0
        for release in releases:
            version = existing_versions.get(release.version_name)
            for att in release.attachments:
                if not att.attachment:
                    continue
                key = (int((version or {}).get("id") or 0), att.filename.lower())
                if can_read_project_files and version and key in existing_file_keys:
                    existing_file_count += 1
                else:
                    upload_count += 1

        problems: List[Dict[str, str]] = []
        duplicate_titles = {title: count for title, count in Counter(item.wiki_title for item in releases).items() if count > 1}
        for title, count in duplicate_titles.items():
            problems.append(
                {
                    "level": "error",
                    "source_page": "",
                    "version": "",
                    "message": f"目标 Release 页面重复 {count} 次：{title}",
                }
            )
        for release in releases:
            for att in release.attachments:
                if not att.attachment:
                    problems.append(
                        {
                            "level": "warning",
                            "source_page": release.source_page,
                            "version": release.version,
                            "message": f"附件未匹配：{att.filename}",
                        }
                    )
        if unmatched_refs:
            warnings.append(f"有 {len(unmatched_refs)} 个附件引用没有匹配到旧 Wiki 附件，执行时会跳过。")
        if duplicate_titles:
            warnings.append("存在重复目标 Release 页面，执行迁移前需要先处理冲突。")
        self._append_shared_version_warnings(releases, warnings)

        if detail_mode == "inline":
            new_release_pages, existing_release_pages = self._inline_preview_counts(releases, single_list=single_list)
        else:
            new_release_pages = len([title for title in release_titles if title not in existing_titles])
            existing_release_pages = len([title for title in release_titles if title in existing_titles])
        model_pages = [] if single_list else [f"Release_Notes_{item['key']}" for item in categories]

        return {
            "project_id": self.project_id,
            "entry_pages": self.entry_pages,
            "project_structure": "single_model" if single_list else "multi_model",
            "project_structure_label": "单型号项目" if single_list else "多型号项目",
            "release_detail_mode": detail_mode,
            "release_detail_mode_label": self._detail_mode_label(detail_mode),
            "requested_release_detail_mode": self.release_detail_mode,
            "target_page_label": "版本承载页" if detail_mode == "inline" else "独立版本页面",
            "model_pages": model_pages,
            "index_pages_to_write": ["Release_Notes", *model_pages],
            "source_page_count": len(sources),
            "model_count": len(categories),
            "release_count": len(releases),
            "attachment_ref_count": len(attachment_refs),
            "matched_attachment_count": len(matched_refs),
            "versions_to_create": len([name for name in version_names if name not in existing_versions]),
            "existing_versions": len([name for name in version_names if name in existing_versions]),
            "release_pages_to_create": new_release_pages,
            "existing_release_pages": existing_release_pages,
            "project_files_to_upload": upload_count,
            "existing_project_files": existing_file_count,
            "can_read_project_files": can_read_project_files,
            "source_pages": [source.__dict__ for source in sources],
            "warnings": warnings,
            "problems": problems,
        }

    def _existing_release_adoption_preview(self, detail_mode: str) -> Optional[Dict[str, Any]]:
        if detail_mode != "page":
            return None
        titles = [
            str(item.get("title") or "")
            for item in self._get_wiki_index()
            if RELEASE_PAGE_RE.match(str(item.get("title") or ""))
        ]
        if not titles or self.client.get_wiki_page(self.project_id, CONFIG_PAGE_TITLE):
            return None
        conversion = ReleaseModeConverter(self.client, self.project_id).preview("page")
        if not conversion.get("release_count"):
            return None
        structure = str(conversion.get("project_structure") or "single_model")
        return {
            "project_id": self.project_id,
            "entry_pages": self.entry_pages,
            "upgrade_strategy": "adopt_existing_release_pages",
            "project_structure": structure,
            "project_structure_label": "多型号项目" if structure == "multi_model" else "单型号项目",
            "release_detail_mode": "page",
            "release_detail_mode_label": self._detail_mode_label("page"),
            "requested_release_detail_mode": self.release_detail_mode,
            "target_page_label": "纳管现有独立版本页面",
            "model_pages": conversion.get("model_pages", []),
            "index_pages_to_write": conversion.get("index_pages_to_write", ["Release_Notes"]),
            "source_page_count": len(titles),
            "model_count": int(conversion.get("model_count") or 1),
            "release_count": int(conversion.get("release_count") or 0),
            "attachment_ref_count": 0,
            "matched_attachment_count": 0,
            "versions_to_create": 0,
            "existing_versions": int(conversion.get("release_count") or 0),
            "release_pages_to_create": 0,
            "existing_release_pages": int(conversion.get("release_count") or 0),
            "project_files_to_upload": 0,
            "existing_project_files": 0,
            "can_read_project_files": True,
            "source_pages": [
                {
                    "title": title,
                    "model": "",
                    "release_count": 1,
                    "attachment_ref_count": 0,
                    "matched_attachment_count": 0,
                }
                for title in titles
            ],
            "warnings": conversion.get("warnings", []),
            "problems": [],
        }

    def _inline_preview_counts(self, releases: List[LegacyRelease], *, single_list: bool) -> Tuple[int, int]:
        existing_blocks = 0
        new_blocks = 0
        page_cache: Dict[str, str] = {}
        for release in releases:
            container = self._legacy_inline_container(release, single_list=single_list)
            if container not in page_cache:
                page = self.client.get_wiki_page(self.project_id, container)
                page_cache[container] = (page or {}).get("text", "")
            if extract_inline_release_block(page_cache[container], release.wiki_title):
                existing_blocks += 1
            else:
                new_blocks += 1
        return new_blocks, existing_blocks

    def _detail_mode_label(self, detail_mode: str) -> str:
        return "所有版本一个页面" if detail_mode == "inline" else "每个版本独立页面"

    def execute(self) -> Dict[str, Any]:
        self._log("开始执行旧项目升级：预览并校验迁移计划")
        preview = self.preview()
        self._log(
            f"预览完成：源页面 {preview.get('source_page_count', 0)} 个，"
            f"历史版本 {preview.get('release_count', 0)} 个，附件引用 {preview.get('attachment_ref_count', 0)} 个"
        )
        blocking = [item for item in preview.get("problems", []) if item.get("level") == "error"]
        if blocking:
            raise RedmineError("迁移预览存在阻塞问题，请先处理重复目标页面或版本。")
        if preview.get("attachment_ref_count") and not preview.get("can_read_project_files"):
            raise RedmineError("当前账号无法读取项目文件列表，不能安全迁移旧附件到项目 Files。请先确认 Redmine 文件模块权限。")
        if preview.get("upgrade_strategy") == "adopt_existing_release_pages":
            self._log("检测到现有独立 Release 页面，创建配置并重建索引")
            conversion = ReleaseModeConverter(self.client, self.project_id).convert("page")
            refreshed = int(conversion.get("refreshed_release_count") or 0)
            self._log(f"现有 Release 页面纳管完成：重建索引 {refreshed} 个")
            return {
                "ok": True,
                "preview": preview,
                "created_versions": 0,
                "uploaded_files": 0,
                "updated_release_pages": 0,
                "refreshed_release_count": refreshed,
                "release_detail_mode": "page",
                "release_detail_mode_label": self._detail_mode_label("page"),
                "message": f"升级完成：已创建 Release_Tool_Config，并纳管 {refreshed} 个现有 Release 页面。",
            }
        self._log("重新扫描旧 Wiki 页面，准备写入 Redmine")
        releases, _sources, _warnings = self.scan()
        if not releases:
            self._log("没有可迁移的历史版本，执行结束")
            return {
                "ok": True,
                "preview": preview,
                "created_versions": 0,
                "uploaded_files": 0,
                "updated_release_pages": 0,
                "message": "没有可迁移的历史版本。",
            }

        categories = self._release_categories(releases)
        single_list = len(categories) == 1
        structure = "single_list" if single_list else "multi_list"
        detail_mode = self._selected_detail_mode()
        preview["release_detail_mode"] = detail_mode
        preview["release_detail_mode_label"] = self._detail_mode_label(detail_mode)
        self._log(f"写入 Release_Tool_Config，结构：{structure}，版本模式：{detail_mode}，分类：{', '.join(item['title'] for item in categories)}")
        self._save_release_tool_config(categories, single_list=single_list, detail_mode=detail_mode)
        self._log("创建 Release_Notes 索引结构")
        self._create_release_structure(categories, single_list=single_list, detail_mode=detail_mode)
        self._log("读取 Redmine Version 列表与项目文件缓存")
        versions = {item.get("name", ""): item for item in self.client.list_versions(self.project_id)}
        try:
            files_by_version = self._load_project_files_cache()
        except RedmineError as exc:
            raise RedmineError(f"读取项目文件列表失败；{exc}") from exc
        uploaded_meta: Dict[Tuple[int, str], Tuple[str, Optional[str]]] = {}
        shared_versions = self._shared_version_names(releases)
        uploaded_files = 0
        created_versions = 0
        updated_pages = 0

        for idx, release in enumerate(releases, 1):
            self._log(f"处理版本 {idx}/{len(releases)}：{release.version_name}，目标页面 {release.wiki_title}")
            version = versions.get(release.version_name)
            if not version:
                try:
                    self._log(f"创建 Redmine Version：{release.version_name}")
                    version = self.client.create_version(
                        self.project_id,
                        release.version_name,
                        release.date,
                        self._version_description(release),
                    )
                except RedmineError as exc:
                    raise RedmineError(f"创建 Redmine Version 失败：{release.version_name}；{exc}") from exc
                versions[release.version_name] = version
                created_versions += 1
            else:
                self._log(f"复用 Redmine Version：{release.version_name}")

            version_id = int(version["id"])
            existing_for_version = files_by_version.setdefault(version_id, {})
            linked_files: List[Dict[str, Optional[str]]] = []
            self._log(f"版本 {release.version_name} 已有项目文件 {len(existing_for_version)} 个，待处理附件 {len(release.attachments)} 个")
            is_shared_version = release.version_name in shared_versions
            for att_idx, att in enumerate(release.attachments, 1):
                if not att.attachment:
                    self._log(f"跳过未匹配附件 {att_idx}/{len(release.attachments)}：{att.filename}")
                    continue
                linked, uploaded = self._migrate_single_attachment(
                    release=release,
                    version_id=version_id,
                    att=att,
                    att_idx=att_idx,
                    total_atts=len(release.attachments),
                    existing_for_version=existing_for_version,
                    files_by_version=files_by_version,
                    uploaded_meta=uploaded_meta,
                    is_shared_version=is_shared_version,
                )
                linked_files.append(linked)
                if uploaded:
                    uploaded_files += 1

            self._log(f"生成 Release Wiki 内容：{release.wiki_title}")
            form = ReleaseForm(
                project_id=self.project_id,
                proj_tag=release.model,
                version_name=release.version,
                release_date=release.date,
                commit=release.commit,
                product_line=release.category_title or release.model,
                changelog_items=release.changelog_items,
                files=[],
                wiki_title=release.wiki_title,
                replace_attachments=True,
            )
            try:
                if detail_mode == "inline":
                    container = self._legacy_inline_container(release, single_list=single_list)
                    page = self.client.get_wiki_page(self.project_id, container)
                    current = (page or {}).get("text", "")
                    block = build_inline_release_block(
                        form,
                        int(version["id"]),
                        linked_files,
                        source_page=release.source_page,
                        block_id=release.wiki_title,
                        display_version=release.version,
                        container_page=container,
                    )
                    new_text = replace_inline_release_block(current, release.wiki_title, block)
                    self._log(f"写入内联 Release 块：{container} / {release.wiki_title}")
                    self.client.put_wiki_page(
                        self.project_id,
                        container,
                        new_text,
                        "legacy changelog inline migration",
                        version=(page or {}).get("version"),
                    )
                    self.client.update_version(int(version["id"]), wiki_page_title=container, due_date=release.date, description=self._version_description(release))
                else:
                    text = build_release_markdown(form, int(version["id"]), linked_files)
                    text = text.rstrip() + f"\n\n## 迁移来源\n\n- [[{release.source_page}]]\n"
                    parent_title = "Release_Notes" if single_list else f"Release_Notes_{release.model}"
                    self._log(f"写入 Release Wiki：{release.wiki_title}")
                    existing_page = self.client.get_wiki_page(self.project_id, release.wiki_title)
                    self.client.put_wiki_page(
                        self.project_id,
                        release.wiki_title,
                        text,
                        "legacy changelog migration",
                        parent_title=parent_title,
                        version=(existing_page or {}).get("version"),
                    )
                    self.client.update_version(int(version["id"]), wiki_page_title=release.wiki_title, due_date=release.date, description=self._version_description(release))
            except RedmineError as exc:
                raise RedmineError(f"写入 Release Wiki 失败：{release.wiki_title}；{exc}") from exc
            updated_pages += 1

        try:
            self._log("重建 Release 索引")
            refreshed = IndexSync(self.client, self.project_id).refresh_all()
        except RedmineError as exc:
            raise RedmineError(f"Release 索引重建失败；{exc}") from exc
        self._update_wiki_home_if_needed(releases)
        target_word = "处" if detail_mode == "inline" else "页"
        self._log(f"迁移完成：创建版本 {created_versions} 个，上传项目文件 {uploaded_files} 个，更新 Release Wiki {updated_pages} {target_word}")
        return {
            "ok": True,
            "preview": preview,
            "created_versions": created_versions,
            "uploaded_files": uploaded_files,
            "updated_release_pages": updated_pages,
            "refreshed_release_count": refreshed,
            "release_detail_mode": detail_mode,
            "release_detail_mode_label": self._detail_mode_label(detail_mode),
            "message": (
                f"迁移完成：创建版本 {created_versions} 个，上传项目文件 {uploaded_files} 个，"
                f"更新 Release Wiki {updated_pages} {target_word}，重建索引 {refreshed} 个 Release。"
            ),
        }

    def scan(self) -> Tuple[List[LegacyRelease], List[LegacySourcePage], List[str]]:
        warnings: List[str] = []
        source_titles = self._discover_source_titles(warnings)
        releases: List[LegacyRelease] = []
        sources: List[LegacySourcePage] = []

        for title in source_titles:
            page = self._get_page(title, include_attachments=True)
            if not page:
                warnings.append(f"源页面不存在：{title}")
                continue
            text = page.get("text", "") or ""
            model = self._model_for_page(title, text)
            if not model:
                continue
            attachments = self._attachments_by_name(page.get("attachments") or [])
            parsed = self._parse_releases(title, model, text, attachments)
            if not parsed:
                continue
            releases.extend(parsed)
            source_categories = []
            for item in parsed:
                title_value = item.category_title or item.model
                if title_value not in source_categories:
                    source_categories.append(title_value)
            ref_count = sum(len(item.attachments) for item in parsed)
            matched_count = sum(1 for item in parsed for att in item.attachments if att.attachment)
            sources.append(
                LegacySourcePage(
                    title=title,
                    model=", ".join(source_categories),
                    release_count=len(parsed),
                    attachment_ref_count=ref_count,
                    matched_attachment_count=matched_count,
                )
            )

        if not releases:
            warnings.append("没有识别到可迁移的 version 段。")
        self._assign_unique_targets(releases)
        return releases, sources, warnings

    def _assign_unique_targets(self, releases: List[LegacyRelease]) -> None:
        groups: Dict[Tuple[str, str], List[LegacyRelease]] = {}
        for release in releases:
            groups.setdefault((release.model, release.version), []).append(release)

        for (model, version), group in groups.items():
            if len(group) == 1:
                continue
            seen: Dict[str, int] = {}
            for release in group:
                date_key = release.date.replace("-", "")
                base_title = f"Release_{model}_FW_{version.replace('.', '_')}_{date_key}"
                count = seen.get(base_title, 0) + 1
                seen[base_title] = count
                suffix = f"_{count}" if count > 1 else ""
                release.target_wiki_title = f"{base_title}{suffix}"

    def _discover_source_titles(self, warnings: List[str]) -> List[str]:
        titles = [item.get("title", "") for item in self._get_wiki_index() if item.get("title")]
        title_by_key = {title.lower(): title for title in titles}
        entry_keys = {item.lower() for item in self.entry_pages}
        selected: List[str] = []
        selected_keys: set[str] = set()
        missing_entries: List[str] = []

        def add_selected(title: str) -> None:
            canonical = title_by_key.get(title.lower(), title)
            key = canonical.lower()
            if key.startswith("legacy_changelog") or canonical.startswith("Release_") or canonical == CONFIG_PAGE_TITLE:
                return
            if key in selected_keys:
                return
            selected_keys.add(key)
            selected.append(canonical)

        for entry in self.entry_pages:
            page = self._get_page(entry)
            if not page:
                missing_entries.append(entry)
                continue
            if self._page_has_versions(page.get("text", "") or ""):
                add_selected(str(page.get("title") or entry))
            for link in re.findall(r"\[\[([^\]|]+)", page.get("text", "") or ""):
                link_title = link.strip()
                if link_title.lower() in title_by_key and link_title.lower() not in entry_keys:
                    add_selected(link_title)

        # Only fall back to scanning other project wiki pages when explicit entry_pages
        # did not yield any versioned entry page or linked changelog pages.
        if not selected:
            for title in titles:
                if title.lower() in entry_keys:
                    continue
                if self._model_from_title(title):
                    add_selected(title)
        if not selected:
            warnings.extend(f"入口页不存在：{entry}" for entry in missing_entries)
        return selected

    def _page_has_versions(self, text: str) -> bool:
        return bool(VERSION_HEADING_RE.search(text or ""))

    def _parse_releases(
        self,
        source_page: str,
        model: str,
        text: str,
        attachments: Dict[str, Dict[str, Any]],
    ) -> List[LegacyRelease]:
        matches = list(VERSION_HEADING_RE.finditer(text))
        result: List[LegacyRelease] = []
        for idx, match in enumerate(matches):
            start = match.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
            section_match = NON_VERSION_HEADING_RE.search(text, start, end)
            if section_match:
                end = section_match.start()
            body = text[start:end].strip()
            attachment_names = self._attachment_names(body)
            category_key, category_title = self._category_for_position(text, match.start(), model)
            result.append(
                LegacyRelease(
                    model=category_key,
                    category_title=category_title,
                    source_page=source_page,
                    version=match.group("version").strip(),
                    date=match.group("date").strip(),
                    commit=self._extract_commit(body),
                    changelog_items=self._extract_changelog_items(body),
                    attachments=[
                        LegacyAttachmentRef(filename=name, attachment=attachments.get(name.lower()))
                        for name in attachment_names
                    ],
                )
            )
        return result

    def _extract_commit(self, body: str) -> str:
        match = re.search(r"commit\s*:\s*(?:commit:)?\s*([^\r\n]+)", body, re.I)
        return match.group(1).strip(" ;；") if match else ""

    def _extract_changelog_items(self, body: str) -> List[str]:
        items: List[str] = []
        for raw in body.splitlines():
            line = raw.strip()
            if not line:
                continue
            if re.match(r"^(?:[*#-]+|\d+[.、])?\s*(?:commit\s*:|attachment\s*:)", line, re.I):
                continue
            if set(line) <= {"*", "-", "_"}:
                continue
            line = re.sub(r"^(?:[*#]+|-|\d+[.、])\s*", "", line).strip()
            if line and not re.match(r"^(?:commit\s*:|attachment\s*:)", line, re.I):
                items.append(line)
        return items or ["历史版本迁移"]

    def _attachment_names(self, body: str) -> List[str]:
        result: List[str] = []
        seen = set()
        for match in ATTACHMENT_RE.finditer(body):
            quoted, unquoted = match.group(1), match.group(2)
            filename = quoted.strip() if quoted is not None else unquoted.strip().rstrip(")]）】》。")
            key = filename.lower()
            if filename and key not in seen:
                seen.add(key)
                result.append(filename)
        return result

    def _model_from_title(self, title: str) -> str:
        if title.lower().startswith("legacy_changelog"):
            return ""
        if title.startswith("Changelog_for_"):
            return self._clean_model(title[len("Changelog_for_"):])
        if title.startswith("Changelog_"):
            return self._clean_model(title[len("Changelog_"):])
        if title.startswith("Release_") or title == CONFIG_PAGE_TITLE:
            return ""
        if title in self.entry_pages:
            return ""
        if re.match(r"^[A-Za-z][A-Za-z0-9_+-]*$", title):
            return self._clean_model(title)
        return ""

    def _model_for_page(self, title: str, text: str) -> str:
        match = CHANGELOG_TITLE_RE.search(text or "")
        if match:
            return self._clean_category_key(match.group("model"))
        if title in self.entry_pages and self._page_has_versions(text):
            return self._clean_category_key(self.project_id)
        return self._model_from_title(title)

    def _clean_model(self, value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_+-]+", "_", value.strip()).strip("_")

    def _category_for_position(self, text: str, position: int, default_key: str) -> Tuple[str, str]:
        selected = ""
        for match in SECTION_HEADING_RE.finditer(text or ""):
            if match.start() >= position:
                break
            heading = match.group("title").strip()
            if heading.lower().startswith("version"):
                continue
            selected = heading
        if not selected:
            return default_key, default_key
        if CHANGELOG_TITLE_RE.match(f"# {selected}"):
            key = self._clean_category_key(selected.replace("Changelog for", "", 1))
            return key or default_key, key or default_key
        key = self._clean_category_key(selected)
        return key or default_key, selected

    def _clean_category_key(self, value: str) -> str:
        text = str(value or "").strip()
        text = re.sub(r"^Changelog\s+for\s+", "", text, flags=re.I).strip()
        if "模拟" in text and "信令" in text:
            return "Analog"
        base = re.split(r"[（(]", text, 1)[0].strip()
        cleaned = self._clean_model(base)
        if cleaned:
            return cleaned
        return self._clean_model(text)

    def _attachments_by_name(self, attachments: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {}
        for item in attachments:
            filename = item.get("filename") or ""
            if filename:
                result.setdefault(filename.lower(), item)
        return result

    def _release_categories(self, releases: List[LegacyRelease]) -> List[Dict[str, str]]:
        result: List[Dict[str, str]] = []
        seen = set()
        for release in releases:
            key = release.model
            if not key or key in seen:
                continue
            seen.add(key)
            result.append({"key": key, "title": release.category_title or key})
        return result

    def _save_release_tool_config(self, categories: List[Dict[str, str]], *, single_list: bool, detail_mode: str = "page") -> None:
        if single_list:
            self._save_single_list_config(categories[0], detail_mode=detail_mode)
        else:
            self._save_multi_list_config(categories, detail_mode=detail_mode)

    def _save_single_list_config(self, category: Dict[str, str], detail_mode: str = "page") -> None:
        lines = [
            "# Release Tool Config",
            "",
            "本页面由旧 Changelog 迁移工具生成，用于配置当前项目的 Release Wiki 管理结构。",
            "",
            CONFIG_BEGIN,
            "```yaml",
            "mode: single_list",
            "text_format: common_mark",
            "main_page: Release_Notes",
            f"release_detail_mode: {detail_mode}",
        ]
        if detail_mode == "page":
            lines.append(f"release_page_prefix: Release_{category['key']}_FW_")
        lines.extend(["```", CONFIG_END, ""])
        existing = self.client.get_wiki_page(self.project_id, CONFIG_PAGE_TITLE)
        self.client.put_wiki_page(
            self.project_id,
            CONFIG_PAGE_TITLE,
            "\n".join(lines),
            "legacy changelog migration config",
            version=(existing or {}).get("version"),
        )

    def _yaml_scalar(self, value: str) -> str:
        text = str(value or "")
        if not text:
            return '""'
        needs_quote = (
            any(ch in text for ch in (":", "#", '"', "'", "\n", "\r", "[", "]", "{", "}", ","))
            or text[0] in (" ", "-", "?", "*", "&", "!", "|", ">", "%", "@", "`")
            or text[-1] == " "
        )
        if needs_quote:
            escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
            return f'"{escaped}"'
        return text

    def _save_multi_list_config(self, categories: List[Dict[str, str]], detail_mode: str = "page") -> None:
        lines = [
            "# Release Tool Config",
            "",
            "本页面由旧 Changelog 迁移工具生成，用于配置当前项目的 Release Wiki 管理结构。",
            "",
            CONFIG_BEGIN,
            "```yaml",
            "mode: multi_list",
            "text_format: common_mark",
            "main_page: Release_Notes",
        ]
        lines.append(f"release_detail_mode: {detail_mode}")
        if detail_mode == "page":
            lines.append("release_page_prefix: Release_{category}_FW_")
        lines.append("categories:")
        for category in categories:
            key = category["key"]
            title = self._yaml_scalar(category["title"])
            list_page = f"Release_Notes_{key}"
            lines.extend(
                [
                    f"  - key: {key}",
                    f"    title: {title}",
                    f"    hub_page: Release_Notes_{key}",
                    f"    list_page: {list_page}",
                    "",
                ]
            )
        lines.extend(["```", CONFIG_END, ""])
        existing = self.client.get_wiki_page(self.project_id, CONFIG_PAGE_TITLE)
        self.client.put_wiki_page(
            self.project_id,
            CONFIG_PAGE_TITLE,
            "\n".join(lines),
            "legacy changelog migration config",
            version=(existing or {}).get("version"),
        )

    def _create_release_structure(self, categories: List[Dict[str, str]], *, single_list: bool, detail_mode: str = "page") -> None:
        if single_list:
            self._ensure_page(
                "Release_Notes",
                self._single_list_placeholder(categories[0]["title"]),
                "legacy changelog migration structure",
            )
            return

        main_lines = [
            "# Release Notes",
            "",
            f"固件 bin 存放在 [项目文件](/projects/{self.project_id}/files)，Wiki 记录版本变更和索引。",
            "",
            "## Product Lines",
            "",
        ]
        for category in categories:
            main_lines.append(f"- [[Release_Notes_{category['key']}|{category['title']}]]")
        self._ensure_page(
            "Release_Notes",
            "\n".join(main_lines).rstrip() + "\n",
            "legacy changelog migration structure",
        )
        for category in categories:
            key = category["key"]
            title = category["title"]
            hub = f"Release_Notes_{key}"
            self._ensure_page(
                hub,
                (
                    f"# {title}\n\n"
                    "[[Release_Notes|返回 Release Notes]]\n\n"
                    "## 版本列表\n\n"
                ),
                "legacy changelog migration structure",
                parent_title="Release_Notes",
            )

    def _ensure_page(
        self,
        title: str,
        text: str,
        comment: str,
        *,
        parent_title: str | None = None,
    ) -> None:
        current = self.client.get_wiki_page(self.project_id, title)
        if current:
            return
        self.client.put_wiki_page(
            self.project_id,
            title,
            text,
            comment,
            parent_title=parent_title,
            version=None,
        )

    def _legacy_inline_container(self, release: LegacyRelease, *, single_list: bool) -> str:
        return "Release_Notes" if single_list else f"Release_Notes_{release.model}"

    def _single_list_placeholder(self, model: str) -> str:
        return (
            "# Release Notes\n\n"
            f"{model} 固件版本发布记录。固件 bin 存放在 "
            f"[项目文件](/projects/{self.project_id}/files)，Wiki 记录版本变更。\n\n"
            "## 版本列表\n\n"
            "迁移完成后由工具自动生成。\n"
        )

    def _update_wiki_home_if_needed(self, releases: List[LegacyRelease]) -> None:
        # Keep legacy Changelog_* source pages intact; only switch Wiki start page
        # to Release_Notes after all versions, attachments, and index sync succeed.
        main_page = self.client.get_wiki_page(self.project_id, "Release_Notes")
        if not main_page:
            return
        self.client.put_wiki_page(
            self.project_id,
            "Release_Notes",
            main_page.get("text", "") or "",
            "set release notes as wiki start page",
            is_start_page=True,
            version=main_page.get("version"),
        )
        self._log("已保留旧 Changelog 页面，并将 Wiki 默认页切换为 Release_Notes")

    def _append_shared_version_warnings(self, releases: List[LegacyRelease], warnings: List[str]) -> None:
        models_by_version: Dict[str, List[str]] = {}
        releases_by_version: Dict[str, List[LegacyRelease]] = {}
        for release in releases:
            releases_by_version.setdefault(release.version_name, []).append(release)
            models = models_by_version.setdefault(release.version_name, [])
            if release.model not in models:
                models.append(release.model)

        shared_models = {ver: models for ver, models in models_by_version.items() if len(models) > 1}
        if shared_models:
            summary = ", ".join(f"{ver} ({'/'.join(models)})" for ver, models in sorted(shared_models.items()))
            warnings.append(
                f"以下版本号被多个型号共享：{summary}。迁移时将复用同一 Redmine Version；"
                "若存在同名但内容不同的附件，系统会自动按型号前缀区分文件名以避免串用。"
            )

        att_collisions: List[str] = []
        for ver, group in sorted(releases_by_version.items()):
            if len(group) <= 1:
                continue
            by_name: Dict[str, List[LegacyRelease]] = {}
            for release in group:
                for att in release.attachments:
                    by_name.setdefault(att.filename.lower(), []).append(release)
            for filename_lower, owners in sorted(by_name.items()):
                if len(owners) > 1:
                    att_collisions.append(f"{ver}/{filename_lower}")
        if att_collisions:
            warnings.append(
                f"检测到同版本号下存在同名附件引用（{', '.join(att_collisions[:5])}），"
                "执行时会校验内容并在不同固件间自动加前缀隔离。"
            )

    def _shared_version_names(self, releases: List[LegacyRelease]) -> set[str]:
        counts = Counter(release.version_name for release in releases)
        return {ver for ver, count in counts.items() if count > 1}

    def _load_project_files_cache(self) -> Dict[int, Dict[str, Dict[str, Any]]]:
        cache: Dict[int, Dict[str, Dict[str, Any]]] = {}
        for item in self.client.list_project_files(self.project_id):
            filename = item.get("filename") or ""
            version_id = int((item.get("version") or {}).get("id") or 0)
            if filename and version_id:
                cache.setdefault(version_id, {}).setdefault(filename.lower(), item)
        return cache

    def _remote_file_sha256(self, file_obj: Dict[str, Any]) -> Optional[str]:
        content_url = file_obj.get("content_url") or ""
        if not content_url:
            return None
        sha_fn = getattr(self.client, "sha256_content_url", None)
        if callable(sha_fn):
            try:
                return sha_fn(content_url)
            except RedmineError:
                return None
        dl_fn = getattr(self.client, "download_content_url", None)
        if callable(dl_fn):
            try:
                return hashlib.sha256(dl_fn(content_url)).hexdigest()
            except RedmineError:
                return None
        return None

    def _download_attachment_to_temp(self, content_url: str) -> Tuple[Path | bytes, str, Optional[Path]]:
        stream_fn = getattr(self.client, "download_content_to_file", None)
        if callable(stream_fn):
            tmp = tempfile.NamedTemporaryFile(prefix="redmine-migrate-", delete=False)
            tmp_path = Path(tmp.name)
            tmp.close()
            try:
                stream_fn(content_url, tmp_path)
                digest = hashlib.sha256()
                with tmp_path.open("rb") as handle:
                    while True:
                        chunk = handle.read(65536)
                        if not chunk:
                            break
                        digest.update(chunk)
                return tmp_path, digest.hexdigest(), tmp_path
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        content = self.client.download_content_url(content_url)
        return content, hashlib.sha256(content).hexdigest(), None

    def _disambiguated_filename(self, release: LegacyRelease, filename: str, existing_for_version: Dict[str, Dict[str, Any]]) -> str:
        prefix = self._clean_model(release.model) or "model"
        candidate = f"{prefix}_{filename}"
        if candidate.lower() not in existing_for_version:
            return candidate
        date_key = release.date.replace("-", "")
        dated = f"{prefix}_{date_key}_{filename}" if date_key else candidate
        if dated.lower() not in existing_for_version:
            return dated
        idx = 2
        while f"{prefix}_{idx}_{filename}".lower() in existing_for_version:
            idx += 1
        return f"{prefix}_{idx}_{filename}"

    def _migrate_single_attachment(
        self,
        *,
        release: LegacyRelease,
        version_id: int,
        att: LegacyAttachmentRef,
        att_idx: int,
        total_atts: int,
        existing_for_version: Dict[str, Dict[str, Any]],
        files_by_version: Dict[int, Dict[str, Dict[str, Any]]],
        uploaded_meta: Dict[Tuple[int, str], Tuple[str, Optional[str]]],
        is_shared_version: bool,
    ) -> Tuple[Dict[str, Optional[str]], bool]:
        assert att.attachment is not None
        target_filename = att.filename
        existing = existing_for_version.get(target_filename.lower())
        content_url = att.attachment.get("content_url") or ""
        downloaded_payload: Path | bytes | None = None
        downloaded_sha: Optional[str] = None
        temp_path: Optional[Path] = None

        try:
            if existing:
                meta = uploaded_meta.get((version_id, target_filename.lower()))
                other_model_owner = meta is not None and meta[0] != release.model
                existing_digest = str(existing.get("digest") or "").strip().lower()
                source_digest = str(att.attachment.get("digest") or "").strip().lower()
                can_reuse = False

                if existing_digest and source_digest:
                    can_reuse = existing_digest == source_digest
                elif not other_model_owner and not is_shared_version:
                    can_reuse = True
                else:
                    self._log(f"校验共享版本同名附件 {att_idx}/{total_atts}：{att.filename}")
                    downloaded_payload, downloaded_sha, temp_path = self._download_attachment_to_temp(content_url)
                    existing_sha = meta[1] if meta else self._remote_file_sha256(existing)
                    can_reuse = bool(existing_sha and existing_sha == downloaded_sha)

                if can_reuse:
                    self._log(f"复用项目文件 {att_idx}/{total_atts}：{target_filename}")
                    return self._linked_file(existing, target_filename), False

                # Collision with different binary under shared version: disambiguate filename.
                prefixed = f"{self._clean_model(release.model) or 'model'}_{att.filename}"
                prefixed_existing = existing_for_version.get(prefixed.lower())
                if prefixed_existing:
                    prefixed_digest = str(prefixed_existing.get("digest") or "").strip().lower()
                    if prefixed_digest and source_digest and prefixed_digest == source_digest:
                        self._log(f"复用隔离项目文件 {att_idx}/{total_atts}：{prefixed}")
                        return self._linked_file(prefixed_existing, prefixed), False
                    if downloaded_sha is not None:
                        prefixed_meta = uploaded_meta.get((version_id, prefixed.lower()))
                        prefixed_sha = prefixed_meta[1] if prefixed_meta else self._remote_file_sha256(prefixed_existing)
                        if prefixed_sha and prefixed_sha == downloaded_sha:
                            self._log(f"复用隔离项目文件 {att_idx}/{total_atts}：{prefixed}")
                            return self._linked_file(prefixed_existing, prefixed), False
                target_filename = self._disambiguated_filename(release, att.filename, existing_for_version)
                self._log(f"检测到同名附件冲突，改名上传：{att.filename} -> {target_filename}")

            if downloaded_payload is None:
                self._log(f"下载旧 Wiki 附件 {att_idx}/{total_atts}：{att.filename}")
                downloaded_payload, downloaded_sha, temp_path = self._download_attachment_to_temp(content_url)

            self._log(f"上传附件到 Redmine 临时区：{target_filename}")
            token = self.client.upload_file(target_filename, downloaded_payload)
            self._log(f"创建项目文件：{target_filename}")
            file_obj = self.client.create_project_file(self.project_id, version_id, target_filename, token)
            if not self._project_file_url(file_obj, target_filename):
                refreshed_cache = self._load_project_files_cache()
                files_by_version.clear()
                files_by_version.update(refreshed_cache)
                existing_for_version = files_by_version.setdefault(version_id, {})
                file_obj = existing_for_version.get(target_filename.lower(), file_obj)
            existing_for_version[target_filename.lower()] = file_obj
            uploaded_meta[(version_id, target_filename.lower())] = (release.model, downloaded_sha)
            return self._linked_file(file_obj, target_filename), True
        except RedmineError as exc:
            raise RedmineError(f"迁移附件失败：版本 {release.version_name}，附件 {att.filename}；{exc}") from exc
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _put_current_page(
        self,
        title: str,
        text: str,
        comment: str,
        *,
        parent_title: str | None = None,
    ) -> None:
        current = self.client.get_wiki_page(self.project_id, title)
        self.client.put_wiki_page(
            self.project_id,
            title,
            text,
            comment,
            parent_title=parent_title,
            version=(current or {}).get("version"),
        )

    def _legacy_backup_title(self, title: str) -> str:
        if title == "Wiki":
            return "Legacy_Changelog"
        suffix = self._clean_model(title)
        return f"Legacy_Changelog_{suffix}" if suffix else "Legacy_Changelog"

    def _version_description(self, release: LegacyRelease) -> str:
        first_change = (release.changelog_items[0] if release.changelog_items else "legacy changelog migration").strip()
        lines = [
            f"source: {release.source_page}",
            f"commit: {release.commit}",
            f"summary: {first_change}",
        ]
        return "\n".join(line for line in lines if not line.endswith(": ")).strip()

    def _existing_file_keys(self, project_files: List[Dict[str, Any]]) -> set[Tuple[int, str]]:
        result: set[Tuple[int, str]] = set()
        for item in project_files:
            filename = (item.get("filename") or "").lower()
            version_id = int((item.get("version") or {}).get("id") or 0)
            if filename and version_id:
                result.add((version_id, filename))
        return result

    def _project_files_by_name(self, version_id: int) -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {}
        for item in self.client.list_project_files(self.project_id):
            filename = item.get("filename") or ""
            if filename and int((item.get("version") or {}).get("id") or 0) == version_id:
                result.setdefault(filename.lower(), item)
        return result

    def _linked_file(self, file_obj: Dict[str, Any], filename: str) -> Dict[str, Optional[str]]:
        return {
            "filename": filename,
            "description": file_obj.get("description") or "",
            "url": self._project_file_url(file_obj, filename),
        }

    def _project_file_url(self, file_obj: Dict[str, Any], filename: str) -> Optional[str]:
        url = file_obj.get("content_url", "")
        if url and url.startswith("http"):
            return urlparse(url).path
        if url:
            return url
        if file_obj.get("id"):
            return f"/attachments/download/{file_obj['id']}/{filename}"
        return None

    def _get_wiki_index(self) -> List[Dict[str, Any]]:
        if self._wiki_index is None:
            self._wiki_index = self.client.get_wiki_index(self.project_id)
        return self._wiki_index

    def _get_page(self, title: str, *, include_attachments: bool = False) -> Optional[Dict[str, Any]]:
        key = f"{title}|attachments={include_attachments}"
        if key not in self._pages:
            self._pages[key] = self.client.get_wiki_page(
                self.project_id,
                title,
                include_attachments=include_attachments,
            )
        return self._pages[key]
