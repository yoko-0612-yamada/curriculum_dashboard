"""The admin entry displays offline guidance without executing the exporter."""
from hashlib import sha256
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from . import test_progress_ui


class HandoverGuidanceTests(unittest.TestCase):
    def setUp(self):
        fixture = test_progress_ui.ProgressUiTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture

    def starting_app(self, authenticated=True):
        at = AppTest.from_file(str(self.fixture.app), default_timeout=40)
        at.session_state["auth_ok"] = authenticated
        at.run()
        self.assertFalse(at.exception, [e.message for e in at.exception])
        return at

    def test_existing_admin_menu_only_shows_offline_guidance(self):
        at = self.starting_app()
        self.assertNotIn("教室引き継ぎ用Excel出力", [part.value for part in at.subheader])
        at.radio(key="page_widget").set_value("管理（入力）").run()
        menu = at.selectbox(key="admin_section_selector")
        self.assertIn("教室引き継ぎ用Excel出力", menu.options)
        self.assertIn("🗓️ 月スケジュール", menu.options)
        self.assertIn("👥 生徒管理", menu.options)

        files = lambda: {p.name: sha256(p.read_bytes()).hexdigest()
                         for p in self.fixture.data.iterdir() if p.is_file()}
        before = files()
        with patch("subprocess.Popen", side_effect=AssertionError("admin guidance must not start a program")):
            menu.set_value("教室引き継ぎ用Excel出力").run()
        self.assertFalse(at.exception, [e.message for e in at.exception])
        self.assertIn("教室引き継ぎ用Excel出力", [part.value for part in at.subheader])
        self.assertTrue(any("書込みをすべて終了" in part.value for part in at.warning))
        self.assertTrue(any("教室引き継ぎExcel出力.cmd" in part.value for part in at.markdown))
        self.assertTrue(any("ローカル出力フォルダ" in part.value for part in at.markdown))
        self.assertEqual(len(at.get("download_button")), 0)
        self.assertEqual(files(), before)
        self.assertFalse(list(self.fixture.root.rglob("*.zip")))
        at.selectbox(key="admin_section_selector").set_value("ℹ️ 運用メモ").run()
        self.assertIn("ℹ️ 運用メモ", [part.value for part in at.subheader])
        self.assertFalse(at.exception, [e.message for e in at.exception])

    def test_guidance_remains_behind_existing_login(self):
        with patch.dict("os.environ", {"DASHBOARD_PASSWORD": "phase114-test-only"}):
            at = self.starting_app(authenticated=False)
        self.assertIn("ログイン", [button.label for button in at.button])
        self.assertNotIn("admin_section_selector", [item.key for item in at.selectbox])
        self.assertNotIn("教室引き継ぎ用Excel出力", [part.value for part in at.subheader])
