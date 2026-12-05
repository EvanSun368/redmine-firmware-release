import io
import stat
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from release_tool import config_store
from release_tool.app_factory import create_app
from release_tool.dependencies import SESSION_COOKIE, SESSION_STORE
from release_tool.system_update import (
    SystemUpdateError,
    apply_staged_update,
    rollback_update,
    stage_update_package,
)


def _make_zip(entries: dict[str, bytes | str], *, symlink_name: str = "") -> io.BytesIO:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, data)
        if symlink_name:
            info = zipfile.ZipInfo(symlink_name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, b"/etc/passwd")
    buf.seek(0)
    return buf


class SystemUpdateTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)
        self._orig_root = config_store.PROJECT_ROOT
        config_store.PROJECT_ROOT = self.root

        # 初始化模拟生产目录结构
        (self.root / "release_tool").mkdir(parents=True)
        (self.root / "frontend" / "dist").mkdir(parents=True)
        (self.root / "scripts").mkdir(parents=True)
        (self.root / ".redmine-release-tool").mkdir(parents=True)
        (self.root / "main.py").write_text("print('old')\n", encoding="utf-8")
        (self.root / "requirements.txt").write_text("fastapi>=0.115.0,<1.0\n", encoding="utf-8")
        (self.root / "release_tool" / "version.py").write_text('APP_VERSION = "2026.01.01.1"\n', encoding="utf-8")
        (self.root / "release_tool" / "obsolete.py").write_text("OLD = 1\n", encoding="utf-8")
        (self.root / "frontend" / "dist" / "index.html").write_text("<html>old</html>", encoding="utf-8")
        (self.root / "scripts" / "production.env").write_text("RELEASE_TOOL_HOST=0.0.0.0\n", encoding="utf-8")

        self._client_ctx = TestClient(create_app())
        self.client = self._client_ctx.__enter__()

    def tearDown(self):
        self.client.cookies.clear()
        self._client_ctx.__exit__(None, None, None)
        config_store.PROJECT_ROOT = self._orig_root
        self._tmpdir.cleanup()

    def _create_session(self, sid: str, *, is_admin: bool) -> None:
        now = time.time()
        SESSION_STORE.set(
            sid,
            {
                "base_url": "http://redmine.local",
                "connected": True,
                "auth_mode": "api_key",
                "username": "admin" if is_admin else "user1",
                "password": "",
                "api_key": "k",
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

    def test_non_admin_cannot_access_system_update_routes(self):
        self._create_session("sid-user-upd", is_admin=False)
        self.client.cookies.set(SESSION_COOKIE, "sid-user-upd")
        self.assertEqual(self.client.get("/api/system-update/status").status_code, 403)
        self.assertEqual(
            self.client.post("/api/system-update/apply", json={"token": "a" * 32, "restart": False}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/api/system-update/rollback", json={"backup_id": "20260101_v1", "restart": False}).status_code,
            403,
        )

    def test_rejects_zip_slip_symlink_and_syntax_error(self):
        with self.assertRaises(SystemUpdateError):
            stage_update_package("bad.zip", _make_zip({"../evil.py": "x = 1"}))

        with self.assertRaises(SystemUpdateError):
            stage_update_package("sym.zip", _make_zip({"main.py": "x = 1"}, symlink_name="release_tool/link.py"))

        with self.assertRaises(SystemUpdateError):
            stage_update_package(
                "syntax.zip",
                _make_zip(
                    {
                        "main.py": "def broken(:\n",
                        "release_tool/version.py": 'APP_VERSION = "2026.09.01.1"\n',
                    }
                ),
            )

    def test_stage_apply_preserves_protected_files_and_supports_rollback(self):
        # 模拟带顶层目录的压缩包，同时尝试夹带受保护文件 production.env
        pkg = _make_zip(
            {
                "release-pkg/main.py": "print('new')\n",
                "release-pkg/requirements.txt": "fastapi>=0.115.0,<1.0\n",
                "release-pkg/release_tool/version.py": 'APP_VERSION = "2026.09.01.1"\n',
                "release-pkg/frontend/dist/index.html": "<html>new</html>",
                "release-pkg/scripts/production.env": "HACKED=1\n",
            }
        )
        preview = stage_update_package("update-v2026.09.01.1.zip", pkg)
        self.assertEqual(preview["target_version"], "2026.09.01.1")
        self.assertTrue(preview["has_frontend_dist"])
        self.assertFalse(preview["requirements_changed"])

        applied = apply_staged_update(preview["token"], install_requirements=False, actor="admin")
        self.assertTrue(applied["ok"])
        self.assertEqual((self.root / "main.py").read_text(encoding="utf-8"), "print('new')\n")
        self.assertEqual((self.root / "frontend" / "dist" / "index.html").read_text(encoding="utf-8"), "<html>new</html>")
        # 旧的 obsolete.py 已被清理
        self.assertFalse((self.root / "release_tool" / "obsolete.py").exists())
        # 受保护的 production.env 未被覆盖
        self.assertEqual((self.root / "scripts" / "production.env").read_text(encoding="utf-8"), "RELEASE_TOOL_HOST=0.0.0.0\n")

        # 一键回滚验证
        rolled = rollback_update(applied["backup_id"], actor="admin")
        self.assertTrue(rolled["ok"])
        self.assertEqual(rolled["target_version"], "2026.01.01.1")
        self.assertEqual((self.root / "main.py").read_text(encoding="utf-8"), "print('old')\n")
        self.assertTrue((self.root / "release_tool" / "obsolete.py").exists())
        self.assertEqual((self.root / "frontend" / "dist" / "index.html").read_text(encoding="utf-8"), "<html>old</html>")

    def test_admin_http_upload_and_apply_without_restart(self):
        self._create_session("sid-admin-upd", is_admin=True)
        self.client.cookies.set(SESSION_COOKIE, "sid-admin-upd")

        status_resp = self.client.get("/api/system-update/status")
        self.assertEqual(status_resp.status_code, 200)
        self.assertTrue(status_resp.json()["web_update_enabled"])

        pkg = _make_zip(
            {
                "main.py": "print('v2')\n",
                "release_tool/version.py": 'APP_VERSION = "2026.10.01.1"\n',
                "frontend/dist/index.html": "<html>v2</html>",
            }
        )
        up_resp = self.client.post(
            "/api/system-update/upload",
            files={"file": ("update.zip", pkg.getvalue(), "application/zip")},
        )
        self.assertEqual(up_resp.status_code, 200)
        token = up_resp.json()["token"]

        apply_resp = self.client.post(
            "/api/system-update/apply",
            json={"token": token, "restart": False, "install_requirements": False},
        )
        self.assertEqual(apply_resp.status_code, 200)
        self.assertEqual(apply_resp.json()["target_version"], "2026.10.01.1")
        self.assertFalse(apply_resp.json()["restarting"])


if __name__ == "__main__":
    unittest.main()
