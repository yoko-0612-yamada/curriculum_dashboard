"""Exercise exam task insertion through the normal teacher-facing entry point."""

from pathlib import Path
import unittest
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest


class KenteiTaskInsertionTests(unittest.TestCase):
    def setUp(self):
        from .test_progress_ui import ProgressUiTests

        self.fixture = ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.write("students.csv", [
            dict(student_id="002", display_name="架空生徒A", is_active="true"),
            dict(student_id="2", display_name="架空生徒B", is_active="true"),
        ])
        self.fixture.write("kentei_tasks.csv", [
            dict(grade="4", task_id="LEFT", task_name="挿入前", order=6, student_id=""),
            dict(grade="4", task_id="002", task_name="完了済み共通", order=8, student_id=""),
            dict(grade="4", task_id="2", task_name="同順位の個別", order=8, student_id="002"),
            dict(grade="4", task_id="PRIVATE-B", task_name="別生徒の個別", order=10, student_id="2"),
            dict(grade="4", task_id="AFTER", task_name="欠番の後", order=12, student_id=""),
            dict(grade="3", task_id="k4_009", task_name="別級の課題", order=8, student_id=""),
        ])
        self.fixture.write("kentei_progress.csv", [
            dict(student_id="002", grade="4", task_id="002", is_done="true", done_date="2026-01-02"),
        ])
        self.fixture.write("kentei_results.csv", [
            dict(student_id="002", grade="3", result="不合格", score="30", pass_date="2026-01-02"),
        ])
        self.tasks_path = self.fixture.data / "kentei_tasks.csv"
        self.before = self.tasks()
        self.history = {
            self.fixture.data / name: (self.fixture.data / name).read_bytes()
            for name in ("kentei_progress.csv", "kentei_results.csv", "progress_log.csv")
        }

        self.app = AppTest.from_file(str(self.fixture.app), default_timeout=40)
        self.app.session_state["auth_ok"] = True
        self.app.run()
        self.app.sidebar.radio(key="page_widget").set_value("管理（入力）").run()
        self.app.selectbox(key="admin_section_selector").select("🎯 検定課題管理").run()
        self.check_app()

    def check_app(self):
        self.assertFalse(self.app.exception, [error.message for error in self.app.exception])

    def tasks(self):
        return pd.read_csv(self.tasks_path, dtype=str, keep_default_na=False)

    def set_insertion(self, names, order=8):
        self.app.number_input(key="kt_admin_insert_order").set_value(order)
        self.app.text_area(key="kt_admin_insert_names").set_value(names)

    def submit_insertion(self, label="途中に挿入して保存"):
        next(button for button in self.app.button if button.label == label).click().run()
        self.check_app()

    def assert_history_unchanged(self):
        self.assertEqual({path: path.read_bytes() for path in self.history}, self.history)

    def assert_existing_tasks(self, actual, shifted):
        expected = self.before.copy().set_index(["grade", "task_id"])
        for task_id, order in shifted.items():
            expected.loc[("4", task_id), "order"] = str(order)
        actual_by_id = actual.set_index(["grade", "task_id"])
        pd.testing.assert_frame_equal(actual_by_id.loc[expected.index], expected)

    def test_insert_one_at_a_gap(self):
        self.set_insertion("架空の途中課題", order=7)
        self.submit_insertion()

        actual = self.tasks()
        self.assertEqual(len(actual), len(self.before) + 1)
        new_task = actual.loc[actual["task_name"].eq("架空の途中課題")].iloc[0]
        self.assertEqual((new_task["grade"], new_task["order"], new_task["student_id"]), ("4", "7", ""))
        self.assert_existing_tasks(actual, {"002": 9, "2": 9, "PRIVATE-B": 11, "AFTER": 13})
        self.assert_history_unchanged()

    def test_insert_five_at_eight_keeps_order_ties_and_history(self):
        names = [f"架空の一括課題{i}" for i in range(1, 6)]
        self.app.selectbox(key="kt_admin_add_student").select("架空生徒A｜002").run()
        self.set_insertion("\n\n".join(names))
        self.submit_insertion()

        actual = self.tasks()
        self.assertEqual(len(actual), len(self.before) + len(names))
        self.assertFalse(actual.duplicated(["grade", "task_id"]).any())
        new_tasks = actual.loc[actual["task_name"].isin(names)].assign(
            order_num=lambda frame: frame["order"].astype(int)
        ).sort_values("order_num")
        self.assertEqual(new_tasks["task_name"].tolist(), names)
        self.assertEqual(new_tasks["order_num"].tolist(), list(range(8, 13)))
        self.assertEqual(new_tasks["grade"].tolist(), ["4"] * 5)
        self.assertEqual(new_tasks["student_id"].tolist(), ["002"] * 5)
        self.assertEqual(len(set(new_tasks["task_id"]) & set(self.before["task_id"])), 0)
        self.assert_existing_tasks(actual, {"002": 13, "2": 13, "PRIVATE-B": 15, "AFTER": 17})
        self.assert_history_unchanged()

        self.app.button(key="app_nav_進捗").click().run()
        self.app.sidebar.selectbox(key="sidebar_student").select("架空生徒A").run()
        self.app.radio(key="view_mode_trial").set_value("検定課題").run()
        self.check_app()
        self.assertEqual(self.app.selectbox(key="kentei_state_002_4_002").value, "完了")
        self.assertNotIn("kentei_state_002_4_PRIVATE-B", {widget.key for widget in self.app.selectbox})
        self.assert_history_unchanged()

    def test_cancel_insert_keeps_original_file(self):
        original = self.tasks_path.read_bytes()
        self.set_insertion("取り消す架空課題")
        self.submit_insertion("挿入の入力を取り消す")

        self.assertEqual(self.tasks_path.read_bytes(), original)
        self.assertEqual(self.app.text_area(key="kt_admin_insert_names").value, "")
        self.assert_history_unchanged()

    def test_replace_failure_keeps_original_file(self):
        original = self.tasks_path.read_bytes()
        previous_replace = Path.replace
        staged_frames = []

        def reject_task_replace(source, target):
            # AppTest resolves the script path, which can expand /var to /private/var on Mac.
            if Path(target).resolve() == self.tasks_path.resolve():
                staged_frames.append(pd.read_csv(source, dtype=str, keep_default_na=False))
                raise PermissionError("合成データの置換失敗")
            return previous_replace(source, target)

        self.set_insertion("保存できない架空課題A\n保存できない架空課題B")
        with patch.object(Path, "replace", reject_task_replace):
            self.submit_insertion()

        self.assertEqual(len(staged_frames), 1)
        self.assertEqual(len(staged_frames[0]), len(self.before) + 2)
        self.assert_existing_tasks(staged_frames[0], {"002": 10, "2": 10, "PRIVATE-B": 12, "AFTER": 14})
        self.assertTrue(self.app.error)
        self.assertEqual(self.tasks_path.read_bytes(), original)
        self.assertEqual(list(self.tasks_path.parent.glob(f"{self.tasks_path.name}.*.tmp")), [])
        self.assert_history_unchanged()

    def test_normal_add_defaults_to_end_and_allows_same_order(self):
        self.assertEqual(self.app.number_input(key="kt_admin_add_order").value, 13)
        self.app.text_input(key="kt_admin_add_task_name").set_value("通常の末尾追加")
        self.app.button(key="kt_admin_add_btn").click().run()
        self.check_app()
        self.assertEqual(self.tasks().loc[lambda rows: rows["task_name"].eq("通常の末尾追加"), "order"].tolist(), ["13"])

        self.app.number_input(key="kt_admin_add_order").set_value(8)
        self.app.text_input(key="kt_admin_add_task_name").set_value("通常の同順位追加")
        self.app.button(key="kt_admin_add_btn").click().run()
        self.check_app()

        actual = self.tasks()
        self.assertEqual(len(actual), len(self.before) + 2)
        self.assertEqual(actual.loc[actual["task_name"].eq("通常の同順位追加"), "order"].tolist(), ["8"])
        self.assertEqual(
            actual.set_index(["grade", "task_id"])["order"].loc[
                self.before.set_index(["grade", "task_id"]).index
            ].tolist(),
            self.before["order"].tolist(),
        )
        self.assert_history_unchanged()
