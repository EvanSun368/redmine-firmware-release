"""Convert managed Release pages between page and inline detail modes."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from .index_sync import CategoryProfile, IndexSync, SYNC_BEGIN, SYNC_END, WikiProfile
from .publisher import ReleasePublisher
from .redmine_api import RELEASE_PAGE_RE, RedmineClient, RedmineError
from .release_page import (
    ReleaseForm,
    build_inline_release_block,
    build_release_markdown,
    parse_inline_ref,
    parse_release_page,
    normalize_inline_release_page,
    replace_inline_release_block,
)
from .wiki_config import CONFIG_BEGIN, CONFIG_END, CONFIG_PAGE_TITLE

VALID_TARGET_MODES = {"inline", "page"}


class ReleaseModeConverter:
    def __init__(self, client: RedmineClient, project_id: str):
        self.client = client
        self.project_id = project_id

    def preview(self, target_mode: str) -> dict[str, Any]:
        target_mode = self._normalize_target_mode(target_mode)
        sync = IndexSync(self.client, self.project_id)
        source = self._source_snapshot(sync, target_mode)
        return self._build_preview(sync, target_mode, source)

    def _build_preview(self, sync: IndexSync, target_mode: str, source: dict[str, Any]) -> dict[str, Any]:
        profile = source["profile"]
        current_mode = source["config_mode"]
        source_mode = source["source_mode"]
        items = source["items"]
        all_items = source["all_items"]
        unmatched_items = self._unmatched_multi_list_items(profile, items) if target_mode == "inline" else []
        pages_to_write = self._target_pages(sync, profile, items, target_mode)
        pages_to_delete = self._pages_to_delete_after_conversion(profile, all_items, source_mode, target_mode)
        for title in self._legacy_start_pages(profile):
            if title not in pages_to_delete:
                pages_to_delete.append(title)
        model_pages = [category.hub for category in profile.categories]
        index_pages = [profile.main_page, *model_pages]
        existing_pages = [title for title in pages_to_write if self.client.get_wiki_page(self.project_id, title)]
        config_will_change = source["config_missing"] or current_mode != target_mode or self._config_needs_hub_pages(profile)
        warnings: list[str] = list(source["warnings"])
        if unmatched_items:
            labels = ", ".join(str(item.get("page") or item.get("ver") or "unknown") for item in unmatched_items[:5])
            warnings.append(
                f"以下 Release 无法匹配到任何型号分类（共 {len(unmatched_items)} 个：{labels}），"
                "无法安全转换到 inline 模式；请先补充分类配置或调整页面归属。"
            )
        if source_mode == target_mode:
            warnings.append("当前可识别 Release 内容已经是目标版本模式，执行转换只会切换配置或重建索引。")
        if not items:
            warnings.append("当前模式下没有识别到可转换的 Release 记录。")
        if existing_pages and source_mode != target_mode:
            warnings.append(f"目标模式已有 {len(existing_pages)} 个页面，将用当前 Release 内容刷新这些页面。")
        return {
            "ok": True,
            "project_id": self.project_id,
            "current_mode": current_mode,
            "source_mode": source_mode,
            "target_mode": target_mode,
            "project_structure": "multi_model" if profile.mode == "multi_list" else "single_model",
            "model_count": len(profile.categories) if profile.mode == "multi_list" else 1,
            "model_pages": model_pages,
            "index_pages_to_write": index_pages,
            "release_count": len(items),
            "pages_to_write": pages_to_write,
            "pages_to_delete": pages_to_delete,
            "existing_pages": existing_pages,
            "config_will_change": config_will_change,
            "config_missing": source["config_missing"],
            "warnings": warnings,
            "message": self._message(current_mode, source_mode, target_mode, len(items)),
        }

    def convert(self, target_mode: str) -> dict[str, Any]:
        target_mode = self._normalize_target_mode(target_mode)
        sync = IndexSync(self.client, self.project_id)
        source = self._source_snapshot(sync, target_mode)
        preview = self._build_preview(sync, target_mode, source)
        profile = source["profile"]
        current_mode = source["config_mode"]
        source_mode = source["source_mode"]
        items = source["items"]
        all_items = source["all_items"]

        # 1) Write all target pages / inline blocks first (never delete obsolete pages yet).
        converted_count = 0
        delete_plan_args: tuple[list[dict[str, Any]], str, str] | None = None
        if source_mode != target_mode and items:
            if source_mode == "page" and target_mode == "inline":
                converted_count = self._page_to_inline(sync, profile, items)
                delete_plan_args = (items, "page", "inline")
            elif source_mode == "inline" and target_mode == "page":
                converted_count = self._inline_to_page(sync, profile, items)
                self._clean_legacy_model_pages(profile)
                delete_plan_args = (items, "inline", "page")
            elif source_mode == "mixed" and target_mode == "inline":
                inline_items = [item for item in items if item.get("_source_mode") == "inline"]
                page_items = [item for item in items if item.get("_source_mode") == "page"]
                self._require_matched_categories(profile, items)
                if inline_items:
                    if self._config_needs_hub_pages(profile):
                        converted_count += self._inline_list_to_hub(sync, profile, inline_items)
                    else:
                        converted_count += self._clean_existing_inline_containers(profile, inline_items)
                if page_items:
                    converted_count += self._page_to_inline(sync, profile, page_items)
                delete_plan_args = (all_items, "mixed", "inline")
            elif source_mode == "mixed" and target_mode == "page":
                inline_items = [item for item in items if item.get("_source_mode") == "inline"]
                converted_count = self._inline_to_page(sync, profile, inline_items)
                self._clean_legacy_model_pages(profile)
                delete_plan_args = (all_items, "mixed", "page")
            else:
                raise RedmineError(f"不支持的 Release 版本模式转换：{source_mode} -> {target_mode}")
        elif source_mode == target_mode == "inline" and items:
            if self._config_needs_hub_pages(profile):
                converted_count = self._inline_list_to_hub(sync, profile, items)
                delete_plan_args = (items, "inline", "inline")
            else:
                converted_count = self._clean_existing_inline_containers(profile, items)
                delete_plan_args = (items, "inline", "inline")
        elif source_mode == target_mode == "page" and items and self._config_needs_hub_pages(profile):
            converted_count = len(items)
            self._clean_legacy_model_pages(profile)
            delete_plan_args = (items, "page", "page")

        pending_delete_pages: list[str] = []
        if delete_plan_args is not None:
            plan_items, plan_source_mode, plan_target_mode = delete_plan_args
            pending_delete_pages = self._pages_to_delete_after_conversion(
                profile,
                plan_items,
                plan_source_mode,
                plan_target_mode,
            )

        # 2) Update Release_Tool_Config.
        config_updated = False
        if source["config_missing"] or current_mode != target_mode or self._config_needs_hub_pages(profile):
            self._save_config_mode(target_mode, profile)
            config_updated = True

        # 3) Rebuild indexes with the new configuration.
        refreshed_release_count = IndexSync(self.client, self.project_id).refresh_all()

        # 4) Only after all target writes, config save, and index sync succeed, delete obsolete pages.
        deleted_pages: list[str] = []
        for title in pending_delete_pages:
            if not self.client.get_wiki_page(self.project_id, title):
                continue
            self.client.delete_wiki_page(self.project_id, title)
            deleted_pages.append(title)

        legacy_start_pages = self._activate_main_page_and_delete_legacy_starts(profile)
        for title in legacy_start_pages:
            if title not in deleted_pages:
                deleted_pages.append(title)
        return {
            **preview,
            "ok": True,
            "converted_count": converted_count,
            "deleted_pages": deleted_pages,
            "config_updated": config_updated,
            "refreshed_release_count": refreshed_release_count,
            "message": (
                f"已完成 {source_mode} -> {target_mode} 转换：复制 Release {converted_count} 个，"
                f"重建索引 {refreshed_release_count} 个，并将 Wiki 默认页切换为 {profile.main_page}。"
            ),
        }

    def _legacy_start_pages(self, profile: WikiProfile) -> list[str]:
        if profile.main_page == "Wiki":
            return []
        page = self.client.get_wiki_page(self.project_id, "Wiki")
        if not page:
            return []
        text = str(page.get("text") or "")
        release_links = re.findall(r"Release_[A-Za-z0-9_+-]+(?:_NP500)?_FW_", text, re.I)
        if len(release_links) < 2 or not re.search(r"Release\s*Notes|版本列表", text, re.I):
            return []
        # Only auto-delete Wiki if every non-empty line is purely release-index boilerplate
        # so arbitrary user documentation on the Wiki home page is never destroyed.
        if not self._is_pure_release_index_boilerplate(text):
            return []
        return ["Wiki"]

    def _is_pure_release_index_boilerplate(self, text: str) -> bool:
        boilerplate_patterns = (
            re.compile(r"^#{1,6}\s*(?:Release\s*Notes|版本列表|Version\s+List)\s*$", re.I),
            re.compile(r"^h[1-6]\.\s*(?:Release\s*Notes|版本列表|Version\s+List)\s*$", re.I),
            re.compile(r"^\{\{>toc\}\}$", re.I),
            re.compile(r"^[-*_]{3,}$"),
            re.compile(r"^<!--\s*RELEASE_SYNC_(?:BEGIN|END)\s*-->$"),
            re.compile(r"^[-*]\s+\[\[Release_[A-Za-z0-9_+-]+(?:_NP500)?_FW_[^\]]+\]\](?:\s*-\s*.*)?$", re.I),
        )
        for raw_line in (text or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if not any(pattern.match(line) for pattern in boilerplate_patterns):
                return False
        return True

    def _unmatched_multi_list_items(self, profile: WikiProfile, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if profile.mode != "multi_list":
            return []
        categories = self._category_map(profile)
        return [item for item in items if not categories.get(item.get("cat") or "")]

    def _require_matched_categories(self, profile: WikiProfile, items: list[dict[str, Any]]) -> None:
        unmatched = self._unmatched_multi_list_items(profile, items)
        if unmatched:
            labels = ", ".join(str(item.get("page") or item.get("ver") or "unknown") for item in unmatched[:5])
            raise RedmineError(
                f"多型号项目存在无法匹配分类的 Release（{labels}），已中止转换以避免误写入主页面或丢失原页面。"
            )

    def _activate_main_page_and_delete_legacy_starts(self, profile: WikiProfile) -> list[str]:
        page = self.client.get_wiki_page(self.project_id, profile.main_page)
        if not page:
            raise RedmineError(f"转换后的主页面 {profile.main_page} 不存在，未切换 Wiki 默认页。")
        self.client.put_wiki_page(
            self.project_id,
            profile.main_page,
            page.get("text", ""),
            "set release notes as wiki start page",
            is_start_page=True,
            version=page.get("version"),
        )
        deleted: list[str] = []
        for title in self._legacy_start_pages(profile):
            self.client.delete_wiki_page(self.project_id, title)
            deleted.append(title)
        return deleted

    def _clean_existing_inline_containers(self, profile: WikiProfile, items: list[dict[str, Any]]) -> int:
        categories = self._category_map(profile)
        containers: dict[str, CategoryProfile | None] = {}
        for item in items:
            container_page = item.get("container_page") or self._inline_container(
                profile,
                categories.get(item.get("cat") or ""),
            )
            if container_page:
                containers.setdefault(container_page, categories.get(item.get("cat") or ""))

        cleaned = 0
        for container_page, category in containers.items():
            page = self.client.get_wiki_page(self.project_id, container_page)
            if not page:
                continue
            current_text = page.get("text", "")
            new_text = normalize_inline_release_page(self._clean_inline_container_text(current_text, profile, category))
            if new_text != current_text:
                self.client.put_wiki_page(
                    self.project_id,
                    container_page,
                    new_text,
                    "release mode inline cleanup",
                    parent_title=self._inline_parent_title(profile, container_page),
                    version=page.get("version"),
                )
                cleaned += 1
        return cleaned

    def _inline_list_to_hub(self, sync: IndexSync, profile: WikiProfile, items: list[dict[str, Any]]) -> int:
        self._require_matched_categories(profile, items)
        versions = self._version_ids()
        categories = self._category_map(profile)
        container_initial_texts: dict[str, str] = {}
        container_texts: dict[str, str] = {}
        container_versions: dict[str, int | None] = {}
        container_parents: dict[str, str | None] = {}
        source_texts: dict[str, str] = {}
        version_updates: list[tuple[int, str, str]] = []
        converted = 0
        for item in items:
            inline_target = parse_inline_ref(item.get("page") or "")
            if not inline_target:
                continue
            source_container, block_id = inline_target
            category = categories.get(item.get("cat") or "")
            target_container = self._inline_conversion_container(profile, category)
            if not target_container:
                continue
            if target_container not in container_texts:
                container = self.client.get_wiki_page(self.project_id, target_container)
                raw_text = (container or {}).get("text", "")
                container_initial_texts[target_container] = raw_text
                container_texts[target_container] = self._clean_inline_container_text(
                    raw_text,
                    profile,
                    category,
                )
                container_versions[target_container] = (container or {}).get("version")
                container_parents[target_container] = self._inline_conversion_parent_title(
                    profile,
                    target_container,
                    category,
                )
            if source_container not in source_texts:
                source = self.client.get_wiki_page(self.project_id, source_container)
                source_texts[source_container] = (source or {}).get("text", "")
            block = self._inline_full_block(source_texts[source_container], block_id)
            if not block:
                continue
            new_text = normalize_inline_release_page(
                replace_inline_release_block(container_texts[target_container], block_id, block)
            )
            container_texts[target_container] = new_text
            version_name = item.get("ver") or ""
            if versions.get(version_name):
                version_updates.append((int(versions[version_name]), target_container, item.get("date") or ""))
            converted += 1

        for target_container, new_text in container_texts.items():
            if container_versions[target_container] is None or new_text != container_initial_texts[target_container]:
                self.client.put_wiki_page(
                    self.project_id,
                    target_container,
                    new_text,
                    "release mode inline container migration",
                    parent_title=container_parents[target_container],
                    version=container_versions[target_container],
                )
        for version_id, target_container, due_date in version_updates:
            self.client.update_version(
                version_id,
                wiki_page_title=target_container,
                due_date=due_date,
            )
        return converted

    def _source_snapshot(self, sync: IndexSync, target_mode: str) -> dict[str, Any]:
        config_missing = not self.client.get_wiki_page(self.project_id, CONFIG_PAGE_TITLE)
        config_profile = self._infer_unconfigured_profile(sync) if config_missing else sync.discover_profile()
        config_mode = getattr(config_profile, "release_detail_mode", "inline")
        config_items = sync._build_items(config_profile)
        alternate_mode = "page" if config_mode == "inline" else "inline"
        alternate_profile = replace(config_profile, release_detail_mode=alternate_mode)
        alternate_items = sync._build_items(alternate_profile)
        if config_missing and config_profile.mode == "multi_list":
            self._assign_inferred_categories(config_profile, config_items)
            self._assign_inferred_categories(config_profile, alternate_items)

        source_profile = config_profile
        source_mode = config_mode
        source_items = config_items
        all_items = config_items
        warnings: list[str] = []
        if config_missing:
            warnings.append(
                "当前项目没有 Release_Tool_Config；已根据现有 Release 页面推断结构，"
                "确认转换时会自动创建配置页。"
            )

        if config_items and alternate_items:
            items_by_mode = {
                config_mode: config_items,
                alternate_mode: alternate_items,
            }
            source_mode = "mixed"
            source_items = self._merge_source_items(
                items_by_mode[target_mode],
                items_by_mode["page" if target_mode == "inline" else "inline"],
                target_mode,
            )
            all_items = [*config_items, *alternate_items]
            warnings.append(
                f"同时识别到 page 内容 {len(items_by_mode['page'])} 个和 inline 内容 "
                f"{len(items_by_mode['inline'])} 个；将合并后转换，重复版本优先保留目标模式内容。"
            )
        elif config_mode == target_mode and not config_items and alternate_items:
            source_profile = alternate_profile
            source_mode = alternate_mode
            source_items = alternate_items
            all_items = alternate_items
            warnings.append(
                f"Release_Tool_Config 当前是 {config_mode}，但该模式未识别到 Release；"
                f"已从现有 {alternate_mode} 内容识别到 {len(alternate_items)} 个 Release，将按实际内容转换。"
            )
        elif config_mode != target_mode and not config_items and alternate_items:
            source_profile = alternate_profile
            source_mode = alternate_mode
            source_items = alternate_items
            all_items = alternate_items
            warnings.append(
                f"Release_Tool_Config 当前是 {config_mode}，但该模式未识别到 Release；"
                f"已改用现有 {alternate_mode} 内容作为源。"
            )

        return {
            "profile": source_profile,
            "config_mode": config_mode,
            "source_mode": source_mode,
            "items": source_items,
            "all_items": all_items,
            "warnings": warnings,
            "config_missing": config_missing,
        }

    def _infer_unconfigured_profile(self, sync: IndexSync) -> WikiProfile:
        titles = sorted(sync._wiki_titles())
        if "Release_Notes" not in titles:
            raise RedmineError(
                "当前项目既没有 Release_Tool_Config，也没有 Release_Notes，无法自动识别版本结构。"
                "请使用旧项目升级扫描 Changelog，或先创建配置页。"
            )

        model_pages = [
            title
            for title in titles
            if title.startswith("Release_Notes_") and not title.endswith("_List")
        ]
        inline_model_pages = []
        for title in model_pages:
            page = self.client.get_wiki_page(self.project_id, title)
            if "RELEASE_INLINE_BEGIN:" in str((page or {}).get("text") or ""):
                inline_model_pages.append(title)

        is_multi = len(model_pages) > 1 or bool(inline_model_pages)
        categories = []
        if is_multi:
            for title in model_pages:
                key = title[len("Release_Notes_"):].strip()
                if key:
                    categories.append(CategoryProfile(key=key, title=key, hub=title, list_page=title))

        release_titles = [title for title in titles if RELEASE_PAGE_RE.match(title)]
        main_page = self.client.get_wiki_page(self.project_id, "Release_Notes")
        has_inline = "RELEASE_INLINE_BEGIN:" in str((main_page or {}).get("text") or "") or bool(inline_model_pages)
        detail_mode = "page" if release_titles else "inline" if has_inline else "page"
        prefix = "Release_{category}_FW_" if is_multi else self._infer_release_page_prefix(release_titles)
        return WikiProfile(
            mode="multi_list" if is_multi else "single_list",
            main_page="Release_Notes",
            categories=categories,
            release_page_prefix=prefix,
            release_detail_mode=detail_mode,
        )

    def _infer_release_page_prefix(self, release_titles: list[str]) -> str:
        for title in release_titles:
            match = re.match(r"^(Release_.+?_FW_)(?:V)?\d", title, re.I)
            if match:
                return match.group(1)
        return f"Release_{self.project_id.upper()}_FW_"

    def _assign_inferred_categories(self, profile: WikiProfile, items: list[dict[str, Any]]) -> None:
        if not profile.categories:
            return
        for item in items:
            if item.get("cat"):
                continue
            source_title = str(item.get("container_page") or item.get("page") or "")
            page = self.client.get_wiki_page(self.project_id, source_title)
            parent_title = str(((page or {}).get("parent") or {}).get("title") or "")
            normalized_title = re.sub(r"[^a-z0-9]+", "", source_title.lower())
            for category in profile.categories:
                normalized_key = re.sub(r"[^a-z0-9]+", "", category.key.lower())
                if source_title in {category.hub, category.list_page} or parent_title in {category.hub, category.list_page}:
                    item["cat"] = category.key
                    break
                if normalized_key and normalized_key in normalized_title:
                    item["cat"] = category.key
                    break

    def _merge_source_items(
        self,
        preferred_items: list[dict[str, Any]],
        fallback_items: list[dict[str, Any]],
        preferred_mode: str,
    ) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        fallback_mode = "page" if preferred_mode == "inline" else "inline"
        for source_mode, items in ((preferred_mode, preferred_items), (fallback_mode, fallback_items)):
            for item in items:
                key = (item.get("cat") or "", item.get("ver") or item.get("page") or "")
                if key in seen:
                    continue
                seen.add(key)
                result.append({**item, "_source_mode": source_mode})
        return result

    def _page_to_inline(self, sync: IndexSync, profile: WikiProfile, items: list[dict[str, Any]]) -> int:
        self._require_matched_categories(profile, items)
        versions = self._version_ids()
        categories = self._category_map(profile)
        container_initial_texts: dict[str, str] = {}
        container_texts: dict[str, str] = {}
        container_versions: dict[str, int | None] = {}
        container_parents: dict[str, str | None] = {}
        version_updates: list[tuple[int, str, str]] = []
        converted = 0
        for item in items:
            title = item.get("page") or ""
            page = self.client.get_wiki_page(self.project_id, title)
            if not page:
                continue
            text = page.get("text", "")
            parsed = parse_release_page(title, text)
            version_name = parsed.get("version_name") or item.get("ver") or ""
            category = categories.get(item.get("cat") or "")
            container_page = self._inline_conversion_container(profile, category)
            form = self._form_from_parsed(parsed, version_name, title, category)
            block = build_inline_release_block(
                form,
                versions.get(version_name),
                parsed.get("files") or [],
                source_page=title,
                block_id=title,
                display_version=version_name,
                container_page=container_page,
            )
            if container_page not in container_texts:
                container = self.client.get_wiki_page(self.project_id, container_page)
                raw_text = (container or {}).get("text", "")
                container_initial_texts[container_page] = raw_text
                container_texts[container_page] = self._clean_inline_container_text(
                    raw_text,
                    profile,
                    category,
                )
                container_versions[container_page] = (container or {}).get("version")
                container_parents[container_page] = self._inline_conversion_parent_title(
                    profile,
                    container_page,
                    category,
                )
            current_text = container_texts[container_page]
            new_text = replace_inline_release_block(current_text, title, block)
            container_texts[container_page] = new_text
            if versions.get(version_name):
                version_updates.append((int(versions[version_name]), container_page, parsed.get("release_date") or ""))
            converted += 1

        for container_page, new_text in container_texts.items():
            if container_versions[container_page] is None or new_text != container_initial_texts[container_page]:
                self.client.put_wiki_page(
                    self.project_id,
                    container_page,
                    new_text,
                    "release mode conversion to inline",
                    parent_title=container_parents[container_page],
                    version=container_versions[container_page],
                )
        for version_id, container_page, due_date in version_updates:
            self.client.update_version(
                version_id,
                wiki_page_title=container_page,
                due_date=due_date,
            )
        return converted

    def _clean_inline_container_text(
        self,
        text: str,
        profile: WikiProfile,
        category: CategoryProfile | None,
    ) -> str:
        title = category.title if category else "Release Notes"
        current = text or f"# {title}\n\n{{{{>toc}}}}\n"
        inline_match = re.search(r"<!-- RELEASE_INLINE_BEGIN:", current)
        prefix = current[: inline_match.start()] if inline_match else current
        suffix = current[inline_match.start() :] if inline_match else ""
        prefix = re.sub(rf"{re.escape(SYNC_BEGIN)}.*?{re.escape(SYNC_END)}", "", prefix, flags=re.S)
        prefix = re.sub(rf"(?m)^\s*\[\[{re.escape(profile.main_page)}\|[^\]]*Release Notes[^\]]*\]\]\s*$", "", prefix)
        prefix = re.sub(r"(?m)^\s*#{2,6}\s+版本列表\s*$", "", prefix)
        prefix = re.sub(r"(?im)^\s*#{2,6}\s+Version\s+List\s*$", "", prefix)
        prefix = re.sub(r"(?m)^\s*\{\{include\([^)]*_List\)\}\}\s*$", "", prefix)
        prefix = re.sub(r"(?m)^\s*-+\s*$", "", prefix)
        prefix = re.sub(r"(?m)^\s*-\s+\[\[Release_[^\]|]*_FW_[^\]]*(?:\|[^\]]*)?\]\].*$", "", prefix)
        prefix = re.sub(r"\n{3,}", "\n\n", prefix).strip()
        prefix = self._dedupe_toc(prefix)
        if not prefix:
            prefix = f"# {title}"
        if "{{>toc}}" not in prefix:
            heading = re.match(r"(?P<head>\s*#\s+[^\r\n]+)(?P<rest>.*)", prefix, re.S)
            if heading:
                prefix = f"{heading.group('head')}\n\n{{{{>toc}}}}\n{heading.group('rest').lstrip()}"
            else:
                prefix = f"{{{{>toc}}}}\n\n{prefix}"
        return (prefix.rstrip() + "\n\n" + suffix.lstrip()).rstrip() + "\n"

    def _dedupe_toc(self, text: str) -> str:
        seen = False

        def repl(match: re.Match[str]) -> str:
            nonlocal seen
            if seen:
                return ""
            seen = True
            return match.group(0).strip()

        return re.sub(r"(?m)^\s*\{\{>toc\}\}\s*$", repl, text or "")

    def _inline_to_page(self, sync: IndexSync, profile: WikiProfile, items: list[dict[str, Any]]) -> int:
        versions = self._version_ids()
        categories = self._category_map(profile)
        converted = 0
        for item in items:
            source_title = item.get("page") or ""
            inline_target = parse_inline_ref(source_title)
            if not inline_target:
                continue
            category = categories.get(item.get("cat") or "")
            parsed = parse_release_page(source_title, item.get("text") or self._inline_block_text(inline_target))
            version_name = parsed.get("version_name") or item.get("ver") or ""
            form = self._form_from_parsed(parsed, version_name, "", category)
            title = self._page_title_for_inline(sync, profile, form, inline_target[1])
            form.wiki_title = title
            markdown = build_release_markdown(
                form,
                versions.get(version_name),
                parsed.get("files") or [],
                main_page=profile.main_page,
            )
            existing = self.client.get_wiki_page(self.project_id, title)
            self.client.put_wiki_page(
                self.project_id,
                title,
                markdown,
                "release mode conversion to page",
                parent_title=self._page_parent_title(profile, category),
                version=(existing or {}).get("version"),
            )
            if versions.get(version_name):
                self.client.update_version(
                    int(versions[version_name]),
                    wiki_page_title=title,
                    due_date=parsed.get("release_date") or "",
                )
            converted += 1
        return converted

    def _target_pages(
        self,
        sync: IndexSync,
        profile: WikiProfile,
        items: list[dict[str, Any]],
        target_mode: str,
    ) -> list[str]:
        categories = self._category_map(profile)
        result: list[str] = []
        if target_mode == "inline":
            for item in items:
                category = categories.get(item.get("cat") or "")
                if profile.mode == "multi_list" and not category:
                    continue
                page = self._inline_conversion_container(profile, category)
                if page and page not in result:
                    result.append(page)
            return result

        for item in items:
            source_title = item.get("page") or ""
            inline_target = parse_inline_ref(source_title)
            category = categories.get(item.get("cat") or "")
            parsed = parse_release_page(source_title, item.get("text") or "")
            version_name = parsed.get("version_name") or item.get("ver") or ""
            form = self._form_from_parsed(parsed, version_name, "", category)
            title = self._page_title_for_inline(sync, profile, form, inline_target[1] if inline_target else "")
            if title and title not in result:
                result.append(title)
        return result

    def _pages_to_delete_after_conversion(
        self,
        profile: WikiProfile,
        items: list[dict[str, Any]],
        source_mode: str,
        target_mode: str,
    ) -> list[str]:
        result: list[str] = []
        if target_mode == "page":
            if profile.mode == "multi_list":
                result.extend(self._legacy_list_page_titles(profile))
            return result
        if source_mode == "page":
            if profile.mode == "multi_list":
                categories = self._category_map(profile)
                for item in items:
                    category = categories.get(item.get("cat") or "")
                    if category and category.list_page != category.hub and category.list_page not in result:
                        result.append(category.list_page)
            for item in items:
                self._append_release_detail_page(result, item.get("page") or "")
        elif source_mode == "inline":
            if profile.mode == "multi_list":
                result.extend(self._stale_inline_list_page_titles(profile, items))
            for item in items:
                self._append_release_detail_page(result, item.get("block_id") or "")
        elif source_mode == "mixed":
            if profile.mode == "multi_list":
                result.extend(self._stale_inline_list_page_titles(profile, items))
            for item in items:
                self._append_release_detail_page(result, item.get("page") or "")
                self._append_release_detail_page(result, item.get("block_id") or "")
        return result

    def _stale_inline_list_page_titles(self, profile: WikiProfile, items: list[dict[str, Any]]) -> list[str]:
        result: list[str] = []
        for category in profile.categories:
            if category.list_page != category.hub:
                if category.list_page not in result:
                    result.append(category.list_page)
                continue
            stale_title = f"{category.hub}_List"
            if stale_title == category.hub or stale_title in result:
                continue
            stale_page = self.client.get_wiki_page(self.project_id, stale_title)
            if not stale_page:
                continue
            hub_page = self.client.get_wiki_page(self.project_id, category.hub)
            stale_text = (stale_page or {}).get("text", "")
            hub_text = (hub_page or {}).get("text", "")
            if "RELEASE_INLINE_BEGIN:" in stale_text and "RELEASE_INLINE_BEGIN:" not in hub_text:
                continue
            if any(item.get("cat") == category.key for item in items):
                result.append(stale_title)
        return result

    def _delete_page_list_pages(self, profile: WikiProfile, items: list[dict[str, Any]]) -> list[str]:
        return self._delete_pages_after_inline_conversion(profile, items, "page")

    def _delete_pages_after_inline_conversion(
        self,
        profile: WikiProfile,
        items: list[dict[str, Any]],
        source_mode: str,
    ) -> list[str]:
        deleted: list[str] = []
        for title in self._pages_to_delete_after_conversion(profile, items, source_mode, "inline"):
            if not self.client.get_wiki_page(self.project_id, title):
                continue
            self.client.delete_wiki_page(self.project_id, title)
            deleted.append(title)
        return deleted

    def _delete_stale_inline_list_pages(self, profile: WikiProfile, items: list[dict[str, Any]]) -> list[str]:
        deleted: list[str] = []
        for stale_title in self._pages_to_delete_after_conversion(profile, items, "inline", "inline"):
            self.client.delete_wiki_page(self.project_id, stale_title)
            deleted.append(stale_title)
        return deleted

    def _delete_legacy_list_pages(self, profile: WikiProfile) -> list[str]:
        deleted: list[str] = []
        for title in self._legacy_list_page_titles(profile):
            if not self.client.get_wiki_page(self.project_id, title):
                continue
            self.client.delete_wiki_page(self.project_id, title)
            deleted.append(title)
        return deleted

    def _clean_legacy_model_pages(self, profile: WikiProfile) -> None:
        for category in profile.categories:
            if category.list_page == category.hub:
                continue
            page = self.client.get_wiki_page(self.project_id, category.hub)
            if not page:
                continue
            current_text = page.get("text", "")
            new_text = self._clean_inline_container_text(current_text, profile, category)
            if new_text == current_text:
                continue
            self.client.put_wiki_page(
                self.project_id,
                category.hub,
                new_text,
                "release model page normalization",
                parent_title=profile.main_page,
                version=page.get("version"),
            )

    def _legacy_list_page_titles(self, profile: WikiProfile) -> list[str]:
        return [
            category.list_page
            for category in profile.categories
            if category.list_page and category.list_page != category.hub
        ]

    def _append_release_detail_page(self, result: list[str], title: str) -> None:
        if self._is_release_detail_page(title) and title not in result:
            result.append(title)

    def _is_release_detail_page(self, title: str) -> bool:
        return bool(title and RELEASE_PAGE_RE.match(title) and self.client.get_wiki_page(self.project_id, title))

    def _form_from_parsed(
        self,
        parsed: dict[str, Any],
        version_name: str,
        wiki_title: str,
        category: CategoryProfile | None,
    ) -> ReleaseForm:
        changelog = [line.strip() for line in (parsed.get("changelog") or "").splitlines() if line.strip()]
        return ReleaseForm(
            project_id=self.project_id,
            proj_tag=self.project_id.upper(),
            version_name=version_name,
            release_date=parsed.get("release_date") or "",
            commit=parsed.get("commit") or "",
            product_line=(category.title if category else parsed.get("product_line") or ""),
            changelog_items=changelog,
            wiki_title=wiki_title or None,
        )

    def _page_title_for_inline(self, sync: IndexSync, profile: WikiProfile, form: ReleaseForm, block_id: str) -> str:
        if block_id.startswith("Release_") and "_FW_" in block_id:
            return block_id
        configured = ReleasePublisher(self.client)._configured_release_title(form, sync, profile)
        return configured or form.computed_title

    def _inline_block_text(self, inline_target: tuple[str, str]) -> str:
        container_page, block_id = inline_target
        page = self.client.get_wiki_page(self.project_id, container_page)
        text = (page or {}).get("text", "")
        pattern = re.compile(
            rf"<!-- RELEASE_INLINE_BEGIN:{re.escape(block_id)}\s*-->(.*?)<!-- RELEASE_INLINE_END:{re.escape(block_id)}\s*-->",
            re.S,
        )
        match = pattern.search(text)
        return match.group(1).strip() if match else ""

    def _inline_full_block(self, page_text: str, block_id: str) -> str:
        pattern = re.compile(
            rf"<!-- RELEASE_INLINE_BEGIN:{re.escape(block_id)}\s*-->.*?<!-- RELEASE_INLINE_END:{re.escape(block_id)}\s*-->",
            re.S,
        )
        match = pattern.search(page_text or "")
        return match.group(0).strip() if match else ""

    def _inline_container(self, profile: WikiProfile, category: CategoryProfile | None) -> str:
        if profile.mode == "multi_list" and category:
            return category.list_page
        return profile.main_page

    def _inline_conversion_container(self, profile: WikiProfile, category: CategoryProfile | None) -> str:
        if profile.mode == "multi_list" and category:
            return category.hub
        return profile.main_page

    def _inline_conversion_parent_title(
        self,
        profile: WikiProfile,
        container_page: str,
        category: CategoryProfile | None,
    ) -> str | None:
        if profile.mode != "multi_list":
            return None
        if category and container_page == category.hub:
            return profile.main_page
        return self._inline_parent_title(profile, container_page)

    def _inline_parent_title(self, profile: WikiProfile, container_page: str) -> str | None:
        if profile.mode != "multi_list":
            return None
        for category in profile.categories:
            if category.list_page == container_page:
                return category.hub if category.list_page != category.hub else profile.main_page
        return None

    def _page_parent_title(self, profile: WikiProfile, category: CategoryProfile | None) -> str | None:
        if profile.mode != "multi_list":
            return profile.main_page
        return category.hub if category else profile.main_page

    def _version_ids(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for item in self.client.list_versions(self.project_id):
            name = (item.get("name") or "").strip()
            if name and item.get("id"):
                result[name] = int(item["id"])
        return result

    def _category_map(self, profile: WikiProfile) -> dict[str, CategoryProfile]:
        return {category.key: category for category in profile.categories}

    def _config_needs_hub_pages(self, profile: WikiProfile) -> bool:
        return profile.mode == "multi_list" and any(category.list_page != category.hub for category in profile.categories)

    def _save_config_mode(self, target_mode: str, profile: WikiProfile) -> None:
        page = self.client.get_wiki_page(self.project_id, CONFIG_PAGE_TITLE)
        if not page:
            text = self._build_inferred_config(profile, target_mode)
        else:
            text = self._replace_config_mode(page.get("text", ""), target_mode)
        self.client.put_wiki_page(
            self.project_id,
            CONFIG_PAGE_TITLE,
            text,
            "release detail mode conversion",
            version=(page or {}).get("version"),
        )

    def _build_inferred_config(self, profile: WikiProfile, target_mode: str) -> str:
        lines = [
            "# Release Tool Config",
            "",
            "本页面由版本布局转换工具根据现有 Release 页面生成。",
            "",
            CONFIG_BEGIN,
            "```yaml",
            f"mode: {profile.mode}",
            "text_format: common_mark",
            f"main_page: {profile.main_page}",
            f"release_detail_mode: {target_mode}",
        ]
        if target_mode == "page" and profile.release_page_prefix:
            lines.append(f"release_page_prefix: {profile.release_page_prefix}")
        if profile.mode == "multi_list":
            lines.append("categories:")
            for category in profile.categories:
                lines.extend(
                    [
                        f"  - key: {category.key}",
                        f"    title: {category.title}",
                        f"    hub_page: {category.hub}",
                        f"    list_page: {category.hub}",
                    ]
                )
        lines.extend(["```", CONFIG_END, ""])
        return "\n".join(lines)

    def _replace_config_mode(self, text: str, target_mode: str) -> str:
        block_pattern = re.compile(rf"{re.escape(CONFIG_BEGIN)}(?P<body>.*?){re.escape(CONFIG_END)}", re.S)

        def update_body(body: str) -> str:
            mode_pattern = re.compile(r"(?m)^(?P<prefix>\s*release_detail_mode\s*:\s*).*$")
            if mode_pattern.search(body):
                body = mode_pattern.sub(lambda m: f"{m.group('prefix')}{target_mode}", body, count=1)
                return self._config_uses_hub_pages(body)
            main_pattern = re.compile(r"(?m)^(\s*main_page\s*:\s*.*)$")
            if main_pattern.search(body):
                body = main_pattern.sub(lambda m: f"{m.group(1)}\nrelease_detail_mode: {target_mode}", body, count=1)
                return self._config_uses_hub_pages(body)
            body = body.rstrip() + f"\nrelease_detail_mode: {target_mode}\n"
            return self._config_uses_hub_pages(body)

        match = block_pattern.search(text or "")
        if match:
            new_body = update_body(match.group("body"))
            return text[: match.start("body")] + new_body + text[match.end("body") :]
        return update_body(text or "")

    def _config_uses_hub_pages(self, body: str) -> str:
        lines = body.splitlines()
        result = list(lines)
        hub_re = re.compile(
            r"^(?P<prefix>\s*(?:-\s*)?(?:hub_page|hub)\s*:\s*)(?P<value>'[^']*'|\"[^\"]*\"|[^\s#]+)(?P<tail>.*)$"
        )
        list_re = re.compile(
            r"^(?P<prefix>\s*(?:-\s*)?(?:list_page|list)\s*:\s*)(?P<value>'[^']*'|\"[^\"]*\"|[^\s#]+)(?P<tail>.*)$"
        )
        in_categories = False
        item_start: int | None = None

        def flush_item(start_idx: int, end_idx: int) -> None:
            hub_raw = ""
            for idx in range(start_idx, end_idx):
                match = hub_re.match(result[idx])
                if match:
                    hub_raw = match.group("value").strip()
                    break
            if not hub_raw:
                return
            for idx in range(start_idx, end_idx):
                match = list_re.match(result[idx])
                if match:
                    result[idx] = f"{match.group('prefix')}{hub_raw}{match.group('tail')}"

        for idx, line in enumerate(lines):
            stripped = line.strip()
            if stripped == "categories:":
                if item_start is not None:
                    flush_item(item_start, idx)
                    item_start = None
                in_categories = True
                continue
            if not in_categories:
                continue
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("```") or (not line.startswith((" ", "\t")) and not stripped.startswith("- ")):
                if item_start is not None:
                    flush_item(item_start, idx)
                    item_start = None
                in_categories = False
                continue
            if stripped.startswith("- "):
                if item_start is not None:
                    flush_item(item_start, idx)
                item_start = idx
        if item_start is not None:
            flush_item(item_start, len(lines))
        return "\n".join(result)

    def _normalize_target_mode(self, target_mode: str) -> str:
        target_mode = (target_mode or "").strip().lower()
        if target_mode not in VALID_TARGET_MODES:
            raise RedmineError("目标版本模式必须是 inline 或 page。")
        return target_mode

    def _message(self, current_mode: str, source_mode: str, target_mode: str, count: int) -> str:
        if source_mode == target_mode:
            return f"当前可识别内容已经是 {target_mode} 模式，可重建索引确认状态；识别 Release {count} 个。"
        if current_mode != source_mode:
            return f"配置为 {current_mode}，实际按 {source_mode} 识别；准备执行 {source_mode} -> {target_mode} 转换，识别 Release {count} 个。"
        return f"准备执行 {source_mode} -> {target_mode} 转换；识别 Release {count} 个。"
