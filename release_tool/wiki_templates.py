"""Release_Tool_Config 页面模板。"""

from __future__ import annotations

from .wiki_config import (
    CONFIG_BEGIN,
    CONFIG_END,
    RELEASE_DETAIL_MODE_INLINE,
    RELEASE_DETAIL_MODE_PAGE,
    SUPPORTED_TEXT_FORMATS,
    is_valid_wiki_title,
    parse_release_wiki_config_raw,
)

TEMPLATE_CHOICES = [
    ("单型号 / 所有版本一个页面", "single_list"),
    ("单型号 / 每个版本独立页面", "single_list_page"),
    ("多型号 / 每个型号所有版本一个页面", "multi_list_direct"),
    ("多型号 / 每个版本独立页面", "multi_list_page"),
]


def build_config_template(template_key: str, project_id: str = "") -> str:
    tag = (project_id or "TP35").upper()
    if template_key == "single_list_page":
        return _single_list_template(tag, detail_mode="page")
    if template_key == "multi_list_page":
        return _multi_list_direct_template(detail_mode="page")
    # 兼容旧界面保存的模板 key；新配置统一不再创建额外的 *_List 页面。
    if template_key == "multi_list_include_page":
        return _multi_list_direct_template(detail_mode="page")
    if template_key == "multi_list_include":
        return _multi_list_direct_template(detail_mode="inline")
    if template_key == "multi_list_direct":
        return _multi_list_direct_template(detail_mode="inline")
    return _single_list_template(tag, detail_mode="inline")


def validate_config_text(text: str) -> tuple[bool, str]:
    config = parse_release_wiki_config_raw(text or "")
    if not config:
        return False, "配置无效：请检查 RELEASE_CONFIG_BEGIN / RELEASE_CONFIG_END 之间的内容。"
    if config.text_format not in SUPPORTED_TEXT_FORMATS:
        if config.text_format == "textile":
            return False, "配置无效：当前工具仅支持 common_mark / markdown 格式，不支持 text_format: textile。"
        return False, f"配置无效：不支持的 text_format（{config.text_format}），请使用 common_mark 或 markdown。"
    if config.mode not in {"single_list", "multi_list"}:
        return False, f"配置无效：mode 必须是 single_list 或 multi_list（当前：{config.mode or '空'}）。"
    if config.release_detail_mode not in {RELEASE_DETAIL_MODE_INLINE, RELEASE_DETAIL_MODE_PAGE}:
        return False, f"配置无效：release_detail_mode 必须是 inline 或 page（当前：{config.release_detail_mode}）。"
    if not is_valid_wiki_title(config.main_page):
        return False, f"配置无效：main_page 标题不合法（{config.main_page or '空'}），不能包含空格或 / ? # 等特殊字符。"
    if config.mode == "multi_list":
        if not config.categories:
            return False, "配置无效：multi_list 模式必须至少配置一个 categories 分类。"
        seen_keys: set[str] = set()
        seen_hubs: set[str] = set()
        for item in config.categories:
            key_lower = item.key.lower()
            if key_lower in seen_keys:
                return False, f"配置无效：存在重复的分类 key（{item.key}）。"
            seen_keys.add(key_lower)
            if not is_valid_wiki_title(item.hub_page):
                return False, f"配置无效：分类 {item.key} 的 hub_page 标题不合法（{item.hub_page or '空'}），不能包含空格或 / ? # 等特殊字符。"
            hub_lower = item.hub_page.lower()
            if hub_lower in seen_hubs:
                return False, f"配置无效：存在重复的 hub_page（{item.hub_page}）。"
            seen_hubs.add(hub_lower)
            if item.list_page and not is_valid_wiki_title(item.list_page):
                return False, f"配置无效：分类 {item.key} 的 list_page 标题不合法（{item.list_page}），不能包含空格或 / ? # 等特殊字符。"
    project_structure = "单型号" if config.mode == "single_list" else "多型号"
    detail = "所有版本一个页面" if config.release_detail_mode == "inline" else "每个版本独立页面"
    format_detail = f"页面格式 {config.text_format}"
    if config.mode == "single_list":
        return True, f"配置有效：{project_structure}，主页面 {config.main_page}，{detail}，{format_detail}。"
    lines = [f"配置有效：{project_structure}，主页面 {config.main_page}，{detail}，{format_detail}。", "型号："]
    for item in config.categories:
        list_page = item.list_page or item.hub_page
        lines.append(f"- {item.key}: {item.title or item.key}, hub={item.hub_page}, list={list_page}")
    return True, "\n".join(lines)


def _single_list_template(tag: str, detail_mode: str = "inline") -> str:
    if detail_mode == "page":
        structure = f"""Release_Notes
├── Release_{tag}_FW_V1_0_0_1
└── Release_{tag}_FW_V1_0_0_2"""
        rule = "Release 明细页会自动挂到 Release_Notes 父页面下。"
    else:
        structure = """Release_Notes
├── V1.0.0.1
└── V1.0.0.2"""
        rule = "版本明细直接写入 Release_Notes，不再单独创建 Release 明细页。"
    prefix_line = f"release_page_prefix: Release_{tag}_FW_\n" if detail_mode == "page" else ""
    return f"""# Release Tool Config

本页面用于配置当前项目的 Release Wiki 结构。

## Wiki 结构图

```text
{structure}
```

## 工具配置

请勿删除 RELEASE_CONFIG_BEGIN / RELEASE_CONFIG_END 之间的内容。

{CONFIG_BEGIN}
```yaml
mode: single_list
text_format: common_mark
main_page: Release_Notes
release_detail_mode: {detail_mode}
{prefix_line}```
{CONFIG_END}

## 页面生成规则

- Release_Notes 为主页面，工具自动维护完整版本列表。
- {rule}
"""


def _multi_list_direct_template(detail_mode: str = "inline") -> str:
    prefix_line = "release_page_prefix: Release_{category}_FW_\n" if detail_mode == "page" else ""
    detail_structure = "型号页内保存全部版本" if detail_mode == "inline" else "型号页列出版本，并链接到每个独立版本页"
    return f"""# Release Tool Config

本页面用于配置当前项目的 Release Wiki 结构。

## Wiki 结构图

```text
Release_Notes
├── Release_Notes_Regular
├── Release_Notes_Trunking
├── Release_Notes_Record
└── Release_Notes_NP500
```

## 工具配置

请勿删除 RELEASE_CONFIG_BEGIN / RELEASE_CONFIG_END 之间的内容。

{CONFIG_BEGIN}
```yaml
mode: multi_list
text_format: common_mark
main_page: Release_Notes
release_detail_mode: {detail_mode}
{prefix_line}categories:
  - key: Regular
    title: 常规版本 (5X)
    hub_page: Release_Notes_Regular
    list_page: Release_Notes_Regular

  - key: Trunking
    title: Trunking 集群
    hub_page: Release_Notes_Trunking
    list_page: Release_Notes_Trunking

  - key: Record
    title: Record 录音
    hub_page: Release_Notes_Record
    list_page: Release_Notes_Record

  - key: NP500
    title: NP500
    hub_page: Release_Notes_NP500
    list_page: Release_Notes_NP500
```
{CONFIG_END}

## 页面生成规则

- Changelog_for_5X 可以作为旧入口。
- Release_Notes 为主页面，工具自动生成型号入口。
- Release_Notes_xxx 为型号页；{detail_structure}。
"""
