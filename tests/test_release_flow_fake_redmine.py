import unittest

from fake_redmine import FakeRedmineClient
from release_tool.index_sync import IndexSync
from release_tool.publisher import ReleasePublisher
from release_tool.redmine_api import RedmineError
from release_tool.release_page import ReleaseForm, build_inline_release_block, build_release_markdown, inline_ref
from release_tool.release_planner import ReleasePlanner


INLINE_CONFIG = """# Release Tool Config

<!-- RELEASE_CONFIG_BEGIN -->
```yaml
mode: multi_list
main_page: Release_Notes
release_detail_mode: inline
categories:
  - key: Regular
    title: 常规版本 (5X)
    hub_page: Release_Notes_Regular
    list_page: Release_Notes_Regular
```
<!-- RELEASE_CONFIG_END -->
"""

SINGLE_INLINE_CONFIG = """# Release Tool Config

<!-- RELEASE_CONFIG_BEGIN -->
```yaml
mode: single_list
main_page: Release_Notes
release_detail_mode: inline
```
<!-- RELEASE_CONFIG_END -->
"""

PAGE_CONFIG = """# Release Tool Config

<!-- RELEASE_CONFIG_BEGIN -->
```yaml
mode: multi_list
main_page: Release_Notes
release_detail_mode: page
release_page_prefix: Release_{category}_FW_
categories:
  - key: Regular
    title: 常规版本 (5X)
    hub_page: Release_Notes_Regular
    list_page: Release_Notes_Regular_List
```
<!-- RELEASE_CONFIG_END -->
"""

F103E_INLINE_CONFIG = """# Release Tool Config

<!-- RELEASE_CONFIG_BEGIN -->
```yaml
mode: multi_list
main_page: Release_Notes
release_detail_mode: inline
categories:
  - key: FM100B_V12
    title: FM100B_V12
    hub_page: Release_Notes_FM100B_V12
    list_page: Release_Notes_FM100B_V12
```
<!-- RELEASE_CONFIG_END -->
"""


def form(version="V1.0.0", *, wiki_title=None, files=None, replace=False):
    return ReleaseForm(
        project_id="dp5x",
        proj_tag="DP5X",
        version_name=version,
        release_date="2026-07-05",
        commit="abc123",
        product_line="常规版本 (5X)",
        changelog_items=["修复问题"],
        files=files or [],
        wiki_title=wiki_title,
        replace_attachments=replace,
    )


class ReleaseFlowFakeRedmineTest(unittest.TestCase):
    def seed_inline(self):
        client = FakeRedmineClient()
        client.seed_page("Release_Tool_Config", INLINE_CONFIG)
        client.seed_page("Release_Notes", "# Release Notes\n")
        client.seed_page("Release_Notes_Regular", "# 常规版本\n\n## 版本列表\n")
        client.seed_version("V1.0.0", 1)
        return client

    def seed_page(self):
        client = FakeRedmineClient()
        client.seed_page("Release_Tool_Config", PAGE_CONFIG)
        client.seed_page("Release_Notes", "# Release Notes\n")
        client.seed_page("Release_Notes_Regular", "# 常规版本\n")
        client.seed_page("Release_Notes_Regular_List", "# 常规版本列表\n")
        client.seed_version("V1.0.0", 1)
        return client

    def test_new_single_list_publish_sets_release_notes_as_wiki_start_page(self):
        client = FakeRedmineClient()
        client.seed_page("Release_Tool_Config", SINGLE_INLINE_CONFIG)
        client.seed_version("V1.0.0", 1)

        title = ReleasePublisher(client).publish(form())

        self.assertEqual(title, inline_ref("Release_Notes", "V1.0.0"))
        self.assertIn("Release_Notes", client.pages)
        self.assertEqual(client.wiki_start_page, "Release_Notes")

    def test_inline_new_publish_writes_container_block(self):
        client = self.seed_inline()
        title = ReleasePublisher(client).publish(form())
        self.assertEqual(title, inline_ref("Release_Notes_Regular", "V1.0.0"))
        container_text = client.pages["Release_Notes_Regular"]["text"]
        self.assertIn("<!-- RELEASE_INLINE_BEGIN:V1.0.0 -->", container_text)
        self.assertNotIn("## 版本列表", container_text)
        self.assertNotIn("**产品线:**", container_text)
        self.assertIn("[[Release_Notes_Regular|V1.0.0 (2026-07-05)]]", client.pages["Release_Notes"]["text"])
        self.assertEqual(client.wiki_start_page, "Release_Notes")

        rows = ReleasePublisher(client).list_releases("dp5x")
        self.assertEqual(rows[0]["product_line"], "常规版本 (5X)")

    def test_inline_edit_can_rename_display_version_block(self):
        client = self.seed_inline()
        block = build_inline_release_block(form("V1.0.0"), 1, [], block_id="V1.0.0")
        client.seed_page("Release_Notes_Regular", "# 常规版本\n\n" + block)
        title = ReleasePublisher(client).publish(form("V1.0.1", wiki_title=inline_ref("Release_Notes_Regular", "V1.0.0")))
        self.assertEqual(title, inline_ref("Release_Notes_Regular", "V1.0.1"))
        text = client.pages["Release_Notes_Regular"]["text"]
        self.assertNotIn("RELEASE_INLINE_BEGIN:V1.0.0", text)
        self.assertIn("RELEASE_INLINE_BEGIN:V1.0.1", text)

    def test_page_publish_uses_configured_release_title(self):
        client = self.seed_page()
        title = ReleasePublisher(client).publish(form())
        self.assertEqual(title, "Release_Regular_FW_V1_0_0")
        self.assertIn("# [V1.0.0](/versions/", client.pages[title]["text"])
        self.assertNotIn("**产品线:**", client.pages[title]["text"])
        self.assertIn("[[Release_Regular_FW_V1_0_0|V1.0.0 (2026-07-05)]]", client.pages["Release_Notes_Regular_List"]["text"])
        self.assertNotIn("## 版本列表", client.pages["Release_Notes_Regular_List"]["text"])
        self.assertEqual(client.wiki_start_page, "Release_Notes")

        rows = ReleasePublisher(client).list_releases("dp5x")
        self.assertEqual(rows[0]["product_line"], "常规版本 (5X)")

    def test_page_publish_writes_release_page_only_once(self):
        client = self.seed_page()

        title = ReleasePublisher(client).publish(form())

        self.assertEqual(client.wiki_puts.count(title), 1)
        self.assertEqual(client.pages[title]["parent"]["title"], "Release_Notes_Regular")

    def test_page_release_list_uses_generated_index_instead_of_detail_pages(self):
        client = self.seed_page()
        title = ReleasePublisher(client).publish(form())
        client.wiki_gets.clear()

        rows = ReleasePublisher(client).list_releases("dp5x")

        self.assertEqual(rows[0]["title"], title)
        self.assertNotIn(title, client.wiki_gets)

    def test_planner_reports_page_and_inline_targets(self):
        inline_client = self.seed_inline()
        inline_plan = ReleasePlanner(inline_client).build_plan(form())
        self.assertEqual(inline_plan["mode"], "inline")
        self.assertEqual(inline_plan["project_structure"], "multi_model")
        self.assertEqual(inline_plan["version_layout_label"], "所有版本一个页面")
        self.assertEqual(inline_plan["model"], "常规版本 (5X)")
        self.assertEqual(inline_plan["container_page"], "Release_Notes_Regular")
        self.assertEqual(inline_plan["block_id"], "V1.0.0")

        page_client = self.seed_page()
        page_plan = ReleasePlanner(page_client).build_plan(form())
        self.assertEqual(page_plan["mode"], "page")
        self.assertEqual(page_plan["project_structure_label"], "多型号项目")
        self.assertEqual(page_plan["version_layout_label"], "每个版本独立页面")
        self.assertEqual(page_plan["target_page"], "Release_Regular_FW_V1_0_0")

    def test_page_edit_attachment_append_and_replace(self):
        client = self.seed_page()
        old_text = build_release_markdown(
            form("V1.0.0"),
            1,
            [{"filename": "old.bin", "description": "", "url": "/files/old.bin"}],
        )
        client.seed_page("Release_Regular_FW_V1_0_0", old_text, parent_title="Release_Notes_Regular")

        ReleasePublisher(client).publish(
            form("V1.0.0", wiki_title="Release_Regular_FW_V1_0_0", files=[("new.bin", "", b"123")], replace=False)
        )
        appended = client.pages["Release_Regular_FW_V1_0_0"]["text"]
        self.assertIn("old.bin", appended)
        self.assertIn("new.bin", appended)

        ReleasePublisher(client).publish(
            form("V1.0.0", wiki_title="Release_Regular_FW_V1_0_0", files=[("only.bin", "", b"456")], replace=True)
        )
        replaced = client.pages["Release_Regular_FW_V1_0_0"]["text"]
        self.assertNotIn("old.bin", replaced)
        self.assertIn("only.bin", replaced)

    def test_inline_refresh_counts_existing_blocks_only(self):
        client = self.seed_inline()
        ReleasePublisher(client).publish(form())
        self.assertEqual(IndexSync(client, "dp5x").refresh_all(), 1)

    def test_ensure_structure_pages_creates_missing_multi_pages_once(self):
        client = FakeRedmineClient()
        client.seed_page("Release_Tool_Config", INLINE_CONFIG)

        created, linked = IndexSync(client, "dp5x").ensure_structure_pages()

        self.assertEqual(created, ["Release_Notes", "Release_Notes_Regular"])
        self.assertEqual(linked, [])
        self.assertEqual(client.wiki_puts, ["Release_Notes", "Release_Notes_Regular"])
        self.assertEqual(client.pages["Release_Notes_Regular"]["parent"]["title"], "Release_Notes")
        self.assertIn("常规版本 (5X)", client.pages["Release_Notes_Regular"]["text"])
        self.assertEqual(client.wiki_start_page, "Release_Notes")
        self.assertEqual(IndexSync(client, "dp5x").ensure_structure_pages(), ([], []))
        self.assertEqual(client.pages["Release_Notes"]["version"], 1)

    def test_ensure_structure_pages_keeps_existing_text_and_links_missing_parent(self):
        client = FakeRedmineClient()
        client.seed_page("Release_Tool_Config", INLINE_CONFIG)
        client.seed_page("Release_Notes", "keep main\n")
        client.seed_page("Release_Notes_Regular", "keep model\n")

        created, linked = IndexSync(client, "dp5x").ensure_structure_pages()

        self.assertEqual(created, [])
        self.assertEqual(linked, ["Release_Notes_Regular"])
        self.assertEqual(client.pages["Release_Notes"]["text"], "keep main\n")
        self.assertEqual(client.pages["Release_Notes_Regular"]["text"], "keep model\n")
        self.assertEqual(client.pages["Release_Notes_Regular"]["parent"]["title"], "Release_Notes")
        self.assertEqual(client.wiki_start_page, "Wiki")

    def test_ensure_split_pages_parent_model_list_under_hub(self):
        client = FakeRedmineClient()
        client.seed_page("Release_Tool_Config", PAGE_CONFIG)

        created, linked = IndexSync(client, "dp5x").ensure_structure_pages()

        self.assertEqual(created, ["Release_Notes", "Release_Notes_Regular", "Release_Notes_Regular_List"])
        self.assertEqual(linked, [])
        self.assertEqual(client.pages["Release_Notes_Regular"]["parent"]["title"], "Release_Notes")
        self.assertEqual(client.pages["Release_Notes_Regular_List"]["parent"]["title"], "Release_Notes_Regular")

    def test_ensure_rejects_invalid_page_title_before_writing(self):
        client = FakeRedmineClient()
        client.seed_page(
            "Release_Tool_Config",
            INLINE_CONFIG.replace("main_page: Release_Notes", "main_page: Release Notes"),
        )

        with self.assertRaises(RedmineError):
            IndexSync(client, "dp5x").ensure_structure_pages()

        self.assertEqual(list(client.pages), ["Release_Tool_Config"])

    def test_new_multi_publish_creates_parent_before_model_page(self):
        client = FakeRedmineClient()
        client.seed_page("Release_Tool_Config", INLINE_CONFIG)
        client.seed_version("V1.0.0", 1)
        logs: list[str] = []

        title = ReleasePublisher(client).publish(form(), logs)

        self.assertEqual(title, inline_ref("Release_Notes_Regular", "V1.0.0"))
        self.assertEqual(client.pages["Release_Notes_Regular"]["parent"]["title"], "Release_Notes")
        self.assertIn("<!-- RELEASE_INLINE_BEGIN:V1.0.0 -->", client.pages["Release_Notes_Regular"]["text"])
        self.assertTrue(any("已生成缺失的 Wiki 结构页面：Release_Notes、Release_Notes_Regular" in line for line in logs))

    def test_inline_list_uses_configured_category_for_underscored_models(self):
        client = FakeRedmineClient()
        client.seed_page("Release_Tool_Config", F103E_INLINE_CONFIG)
        client.seed_page("Release_Notes", "# Release Notes\n")
        block = build_inline_release_block(
            form("V1.2.5.3"),
            1,
            [],
            block_id="Release_FM100B_V12_FW_V1_2_5_3",
            container_page="Release_Notes_FM100B_V12",
        )
        client.seed_page("Release_Notes_FM100B_V12", "# FM100B_V12\n\n" + block)

        rows = ReleasePublisher(client).list_releases("dp5x")

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["product_line"], "FM100B_V12")


if __name__ == "__main__":
    unittest.main()
