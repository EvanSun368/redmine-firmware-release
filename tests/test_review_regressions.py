import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from release_tool import config_store
from release_tool.app_factory import create_app
from release_tool.dependencies import SESSION_COOKIE, SESSION_STORE
from release_tool.email_sender import EmailSendError, EmailSettings, send_release_email
from release_tool.index_sync import IndexSync, SYNC_BEGIN, SYNC_END
from release_tool.issue_import import project_import_options
from release_tool.mail_delivery_helpers import _redmine_attachment_path
from release_tool.redmine_api import RedmineClient, RedmineError
from release_tool.release_page import parse_release_files
from release_tool.wiki_templates import validate_config_text


class ReviewRegressionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_root = config_store.PROJECT_ROOT
        config_store.PROJECT_ROOT = Path(cls._tmpdir.name)
        cls._client_ctx = TestClient(create_app())
        cls.client = cls._client_ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._client_ctx.__exit__(None, None, None)
        config_store.PROJECT_ROOT = cls._orig_root
        cls._tmpdir.cleanup()

    def _create_session(self, sid: str, *, is_admin: bool = False) -> None:
        now = time.time()
        SESSION_STORE.set(
            sid,
            {
                "base_url": "http://redmine.local",
                "connected": True,
                "auth_mode": "api_key",
                "username": "admin" if is_admin else "user1",
                "password": "",
                "api_key": "fake-key",
                "user_login": "admin" if is_admin else "user1",
                "user_key": "admin" if is_admin else "user1",
                "is_admin": is_admin,
                "remember": False,
                "projects": [],
                "visible_project_ids": [],
                "created_at": now,
                "last_seen_at": now,
                "projects_checked_at": now,
            },
        )

    def tearDown(self):
        self.client.cookies.clear()

    def test_legacy_migration_preview_requires_admin(self):
        self._create_session("sid-normal-user", is_admin=False)
        self.client.cookies.set(SESSION_COOKIE, "sid-normal-user")
        resp = self.client.post(
            "/api/legacy-migration/preview",
            json={"project_id": "demo"},
        )
        self.assertEqual(resp.status_code, 403)

    def test_logout_does_not_re_set_session_cookie(self):
        self._create_session("sid-logout-test", is_admin=True)
        self.client.cookies.set(SESSION_COOKIE, "sid-logout-test")
        resp = self.client.post("/api/auth/logout")
        self.assertEqual(resp.status_code, 200)
        set_cookies = [v for k, v in resp.headers.multi_items() if k.lower() == "set-cookie"]
        self.assertFalse(
            any(f"{SESSION_COOKIE}=sid-logout-test" in c for c in set_cookies),
            f"Logout response re-set session cookie: {set_cookies}",
        )
        self.assertIsNone(SESSION_STORE.get("sid-logout-test"))

    def test_csrf_rejects_cross_origin_post(self):
        resp = self.client.post(
            "/api/auth/logout",
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(resp.status_code, 403)

    def test_security_headers_present_on_api_response(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(resp.headers.get("x-frame-options"), "DENY")
        self.assertIn("no-store", resp.headers.get("cache-control", ""))

    def test_download_content_url_rejects_cross_origin_and_protocol_relative(self):
        client = RedmineClient("http://redmine.local", api_key="k")
        try:
            with self.assertRaises(RedmineError):
                client.download_content_url("https://evil.example.com/attachments/download/1/a.bin")
            with self.assertRaises(RedmineError):
                client.download_content_url("//evil.example.com/attachments/download/1/a.bin")
        finally:
            client.close()

    def test_redmine_attachment_path_rejects_non_attachment_endpoints(self):
        self.assertEqual(
            _redmine_attachment_path("http://redmine.local", "http://redmine.local/attachments/download/42/fw.bin", "fw.bin"),
            "/attachments/download/42/fw.bin",
        )
        with self.assertRaises(EmailSendError):
            _redmine_attachment_path("http://redmine.local", "/users.json", "users.json")
        with self.assertRaises(EmailSendError):
            _redmine_attachment_path("http://redmine.local", "http://redmine.local/my/account.json", "account.json")

    def test_index_sync_handles_windows_backslashes_in_summary(self):
        sync = IndexSync(Mock(), "demo")
        original = f"Intro\n\n{SYNC_BEGIN}\nold\n{SYNC_END}\n\nFooter"
        generated = "- V1.0.0: 修复 C:\\Users\\build\\fw.bin 路径与 \\1 转义"
        updated = sync._replace_generated_region(original, generated, "Releases")
        self.assertIn("C:\\Users\\build\\fw.bin", updated)
        self.assertIn("\\1 转义", updated)
        self.assertIn("Footer", updated)

    def test_parse_release_files_keeps_triple_dash_and_header_word_in_rows(self):
        text = (
            "## 固件文件\n\n"
            "| 文件名 | 大小 | SHA256 | 说明 |\n"
            "| --- | --- | --- | --- |\n"
            "| [FW---V1.0.bin](/attachments/download/1/FW---V1.0.bin) | 1.0 MB | `abc` | 按新文件名规则命名 |\n"
        )
        files = parse_release_files(text)
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["filename"], "FW---V1.0.bin")

    def test_email_sender_wraps_header_newline_as_email_send_error(self):
        settings = EmailSettings(
            smtp_host="smtp.example.com",
            smtp_port=25,
            smtp_user="u",
            smtp_password="p",
            smtp_from="u@example.com",
            use_tls=False,
        )
        with self.assertRaises(EmailSendError):
            send_release_email(
                settings,
                to_addrs=["a@example.com"],
                cc_addrs=[],
                subject="Release\r\nBcc: evil@example.com",
                body="hello",
                attachments=[],
            )

    def test_validate_config_text_rejects_textile_bad_title_and_duplicate_keys(self):
        ok, msg = validate_config_text("```yaml\nmode: single_list\nmain_page: Release_Notes\ntext_format: textile\n```")
        self.assertFalse(ok)
        self.assertIn("textile", msg.lower())

        ok2, _ = validate_config_text("```yaml\nmode: single_list\nmain_page: Release Notes\n```")
        self.assertFalse(ok2)

        ok3, _ = validate_config_text(
            "```yaml\nmode: multi_list\nmain_page: Release_Notes\ncategories:\n"
            "  - key: A\n    title: A\n    hub_page: Release_Notes_A\n"
            "  - key: A\n    title: B\n    hub_page: Release_Notes_B\n```"
        )
        self.assertFalse(ok3)

    def test_project_import_options_does_not_fetch_all_issues(self):
        client = Mock()
        client.list_versions.return_value = [{"id": 1, "name": "V1.0"}]
        client.list_memberships.return_value = []
        client.list_users.return_value = []
        result = project_import_options(client, "demo")
        self.assertEqual(len(result["versions"]), 1)
        client.list_issues.assert_not_called()

    def test_admin_mail_save_preserves_contacts_cc_from_removal(self):
        config_store.store_internal_contact_settings(
            contacts_to=["to@example.com"],
            contacts_cc=["cc@example.com"],
        )
        self._create_session("sid-admin-cc", is_admin=True)
        self.client.cookies.set(SESSION_COOKIE, "sid-admin-cc")
        with patch("release_tool.mail_settings_api.remove_contact_emails") as mock_remove:
            resp = self.client.put(
                "/api/mail/admin-settings",
                json={
                    "internal_server": {"smtp_host": "mail.local", "smtp_port": 25, "smtp_from": "a@local", "use_tls": False},
                    "external_server": {"smtp_host": "smtp.ext", "smtp_port": 465, "smtp_from": "", "use_tls": True},
                    "internal_contacts": {
                        "contacts": ["to@example.com"],
                        "contacts_to": ["to@example.com"],
                        "contacts_cc": ["cc@example.com"],
                        "contacts_people": [{"name": "To", "email": "to@example.com"}],
                    },
                },
            )
        self.assertEqual(resp.status_code, 200)
        removed_arg = mock_remove.call_args[0][0]
        self.assertNotIn("cc@example.com", removed_arg)


if __name__ == "__main__":
    unittest.main()
