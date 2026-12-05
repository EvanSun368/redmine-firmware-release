"""项目 Release Wiki 结构配置页解析。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

CONFIG_PAGE_TITLE = "Release_Tool_Config"
CONFIG_BEGIN = "<!-- RELEASE_CONFIG_BEGIN -->"
CONFIG_END = "<!-- RELEASE_CONFIG_END -->"
RELEASE_DETAIL_MODE_INLINE = "inline"
RELEASE_DETAIL_MODE_PAGE = "page"
SUPPORTED_TEXT_FORMATS = {"common_mark", "markdown"}
INVALID_WIKI_TITLE_RE = re.compile(r'[\s/\\?#%:*"<>|;]')


def is_valid_wiki_title(title: str) -> bool:
    value = (title or "").strip()
    if not value or value != (title or ""):
        return False
    return not bool(INVALID_WIKI_TITLE_RE.search(value))


@dataclass
class ConfigCategory:
    key: str
    title: str = ""
    hub_page: str = ""
    list_page: str = ""


@dataclass
class ReleaseWikiConfig:
    mode: str = ""
    main_page: str = ""
    release_page_prefix: str = ""
    release_detail_mode: str = RELEASE_DETAIL_MODE_INLINE
    text_format: str = "common_mark"
    categories: list[ConfigCategory] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        if self.mode not in {"single_list", "multi_list"}:
            return False
        if self.release_detail_mode not in {RELEASE_DETAIL_MODE_INLINE, RELEASE_DETAIL_MODE_PAGE}:
            return False
        if self.text_format not in SUPPORTED_TEXT_FORMATS:
            return False
        if not is_valid_wiki_title(self.main_page):
            return False
        if self.mode == "multi_list":
            if not self.categories:
                return False
            seen_keys: set[str] = set()
            seen_hubs: set[str] = set()
            for cat in self.categories:
                key_lower = cat.key.lower()
                if key_lower in seen_keys:
                    return False
                seen_keys.add(key_lower)
                if cat.hub_page:
                    if not is_valid_wiki_title(cat.hub_page):
                        return False
                    hub_lower = cat.hub_page.lower()
                    if hub_lower in seen_hubs:
                        return False
                    seen_hubs.add(hub_lower)
                if cat.list_page and not is_valid_wiki_title(cat.list_page):
                    return False
        return True


def parse_release_wiki_config_raw(text: str) -> ReleaseWikiConfig | None:
    """解析 Release_Tool_Config 页面原始配置（不做有效性过滤）。"""
    block = _extract_config_block(text)
    if not block:
        return None

    lines = [_strip_comment(line.rstrip()) for line in block.splitlines()]
    config = ReleaseWikiConfig()
    current_category: ConfigCategory | None = None
    in_categories = False

    for raw in lines:
        if not raw.strip():
            continue
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith("```"):
            continue

        if stripped == "categories:":
            in_categories = True
            current_category = None
            continue

        if stripped.startswith("- ") and in_categories:
            current_category = ConfigCategory(key="")
            config.categories.append(current_category)
            rest = stripped[2:].strip()
            if rest:
                key, value = _split_key_value(rest)
                if key:
                    _assign_category(current_category, key, value)
            continue

        key, value = _split_key_value(stripped)
        if not key:
            continue

        if in_categories and current_category is not None and raw.startswith((" ", "\t")):
            _assign_category(current_category, key, value)
        else:
            in_categories = False
            if key == "mode":
                config.mode = value
            elif key == "main_page":
                config.main_page = value
            elif key == "release_page_prefix":
                config.release_page_prefix = value
            elif key == "release_detail_mode":
                config.release_detail_mode = value or RELEASE_DETAIL_MODE_INLINE
            elif key == "text_format":
                config.text_format = (value or "common_mark").lower()

    config.categories = [c for c in config.categories if c.key]
    return config


def parse_release_wiki_config(text: str) -> ReleaseWikiConfig | None:
    """从 Release_Tool_Config 页面解析工具配置。

    这里故意不依赖 PyYAML，避免额外安装依赖；只解析模板中用到的简单 YAML 子集。
    """
    config = parse_release_wiki_config_raw(text)
    return config if config and config.is_valid else None


def _extract_config_block(text: str) -> str:
    marker = re.search(
        rf"{re.escape(CONFIG_BEGIN)}(.*?){re.escape(CONFIG_END)}",
        text,
        flags=re.S,
    )
    if marker:
        return _strip_fence(marker.group(1).strip())

    # 兼容只放一个 yaml 代码块的页面。
    fence = re.search(r"```(?:yaml|yml)?\s*(.*?)```", text, flags=re.S | re.I)
    return _strip_fence(fence.group(1).strip()) if fence else ""


def _strip_fence(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:yaml|yml)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _strip_comment(line: str) -> str:
    if "#" not in line:
        return line
    if line.lstrip().startswith("#"):
        return ""
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line


def _split_key_value(line: str) -> tuple[str, str]:
    if ":" not in line:
        return "", ""
    key, value = line.split(":", 1)
    return key.strip(), _unquote(value.strip())


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return value


def _assign_category(category: ConfigCategory, key: str, value: str) -> None:
    if key == "key":
        category.key = value
    elif key == "title":
        category.title = value
    elif key in {"hub_page", "hub"}:
        category.hub_page = value
    elif key in {"list_page", "list"}:
        category.list_page = value
