"""Synthetic UI checks for returning to attendance after saving progress."""

from datetime import date, timedelta
from pathlib import Path
import unittest
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from . import test_progress_ui as progress_fixtures
from . import test_separate_input_screens as screen_fixtures


SAVE_CURRICULUM = "💾 保存（カリキュラム課題）"
SAVE_CURRICULUM_AND_RETURN = "💾 保存して出席へ戻る（カリキュラム課題）"


def progress_marks(app, day, student_id):
    row = app.main.get_by_key(f"att_row_{day}_{student_id}")
    return [item.value for item in row.markdown if "進捗確認済み" in item.value]


def scroll_targets(tree):
    return [node for node in tree if getattr(node, "key", None) == "attendance_return_scroll"]


def assert_scroll_target(test, app, day, student_id):
    row = app.main.get_by_key(f"att_row_{day}_{student_id}")
    targets = scroll_targets(app)
    test.assertEqual(len(targets), 1)
    test.assertEqual(scroll_targets(row), targets)
    scripts = [node for node in targets[0].get("html") if node.proto.unsafe_allow_javascript]
    test.assertEqual(len(scripts), 1)


class AttendanceCurriculumReturnTests(unittest.TestCase):
    def setUp(self):
        self.fixture = progress_fixtures.ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.today = date.today().isoformat()
        self.yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.fixture.write("students.csv", [
            dict(student_id=sid, display_name="同名の生徒（架空）", is_active="true")
            for sid in ("002", "2")
        ])
        self.fixture.write("monthly_schedule.csv", [
            dict(student_id=sid, date=self.today, slot=slot, session_type="授業", reason="通常")
            for sid, slot in (("002", "1"), ("002", "2"), ("2", "1"))
        ])
        self.attendance = [
            dict(student_id=sid, date=self.today, kind="lesson", memo="架空の出席")
            for sid in ("002", "002", "2")
        ]

    def launch(self, attendance):
        self.fixture.write("attendance_log.csv", attendance)
        self.app = AppTest.from_file(str(self.fixture.app), default_timeout=60)
        self.app.session_state["auth_ok"] = True
        self.app.run()
        self.assert_no_exception()
        self.navigate("出席")

    def assert_no_exception(self):
        self.assertFalse(self.app.exception, [error.message for error in self.app.exception])

    def navigate(self, page):
        self.app.button(key=f"app_nav_{page}").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.button(key=f"app_nav_{page}").proto.type, "primary")

    def open_progress(self, sid):
        self.app.button(key=f"att_progress_open_{self.today}_{sid}").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.button(key="app_nav_進捗").proto.type, "primary")
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], sid)

    def assert_daily_summary(self, count, attendance, progress):
        summaries = [
            message.value
            for group in (self.app.warning, self.app.info, self.app.success, self.app.error)
            for message in group
            if "今日の未完了タスク" in message.value
        ]
        self.assertEqual(len(summaries), 1, summaries)
        self.assertIn(f"今日の未完了タスク：{count}件", summaries[0])
        self.assertIn(f"出欠 {attendance}", summaries[0])
        self.assertIn(f"進捗 {progress}", summaries[0])
        self.assertFalse(any(
            "進捗登録がまだです" in warning.value for warning in self.app.warning
        ))
        self.assertFalse(any(
            "出欠未登録：" in error.value for error in self.app.error
        ))
        self.assertFalse(any(
            info.value.startswith("未完了：") and "出欠 " in info.value for info in self.app.info
        ))

    def complete_curriculum_task(self, sid, save_label):
        self.app.selectbox(key=f"curr_state_{sid}_DEMO_C01_DEMO_T01").set_value("完了").run()
        self.assert_no_exception()
        next(button for button in self.app.button if button.label == save_label).click().run()
        self.assert_no_exception()

    def test_completed_curriculum_returns_to_today_with_one_exact_student_mark(self):
        self.fixture.write("curriculum_progress.csv", [
            dict(student_id="2", course_id="DEMO_C01", task_id="DEMO_T02",
                 is_done="true", is_skip="false", done_date=self.yesterday, note="保持する架空メモ"),
        ])
        self.launch(self.attendance)
        protected = {
            name: (self.fixture.data / name).read_bytes()
            for name in ("attendance_log.csv", "monthly_schedule.csv", "kentei_progress.csv")
        }
        self.assertTrue({
            f"att_details_{self.today}_002", f"att_details_{self.today}_2",
        }.issubset({button.key for button in self.app.button}))
        self.assertFalse(any(str(button.key).startswith("att_save_") for button in self.app.button))
        for sid in ("002", "2"):
            self.assertEqual(progress_marks(self.app, self.today, sid), [])

        self.open_progress("002")
        task_key = "curr_state_002_DEMO_C01_DEMO_T01"
        self.app.selectbox(key=task_key).set_value("完了").run()
        path = (self.fixture.data / "curriculum_progress.csv").resolve()
        before = path.read_bytes()
        original_replace = Path.replace

        def fail_curriculum_replace(source, target):
            if Path(target).resolve() == path:
                raise OSError("synthetic curriculum progress write failure")
            return original_replace(source, target)

        with patch.object(Path, "replace", fail_curriculum_replace):
            next(button for button in self.app.button if button.label == SAVE_CURRICULUM_AND_RETURN).click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.button(key="app_nav_進捗").proto.type, "primary")
        self.assertEqual(self.app.selectbox(key=task_key).value, "完了")
        self.assertTrue(any("進捗を保存できませんでした" in error.value for error in self.app.error))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(scroll_targets(self.app))

        next(button for button in self.app.button if button.label == SAVE_CURRICULUM_AND_RETURN).click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.button(key="app_nav_出席").proto.type, "primary")
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], "")
        self.assertTrue({
            f"att_details_{self.today}_002", f"att_details_{self.today}_2",
        }.issubset({button.key for button in self.app.button}))
        self.assertFalse(any(str(button.key).startswith("att_save_") for button in self.app.button))
        self.assertEqual(len(progress_marks(self.app, self.today, "002")), 1)
        self.assertEqual(progress_marks(self.app, self.today, "2"), [])
        assert_scroll_target(self, self.app, self.today, "002")
        self.assertEqual(
            {name: (self.fixture.data / name).read_bytes() for name in protected}, protected,
        )

        saved = pd.read_csv(
            self.fixture.data / "curriculum_progress.csv", dtype=str, keep_default_na=False,
        ).set_index(["student_id", "task_id"])
        self.assertEqual(saved.loc[("002", "DEMO_T01"), "done_date"], self.today)
        self.assertEqual(saved.loc[("002", "DEMO_T01"), "is_done"], "true")
        self.assertEqual(saved.loc[("2", "DEMO_T02"), "done_date"], self.yesterday)
        self.assertEqual(saved.loc[("2", "DEMO_T02"), "note"], "保持する架空メモ")

    def test_only_the_selected_student_has_an_attendance_editor(self):
        self.launch(self.attendance)
        path = self.fixture.data / "attendance_log.csv"
        before = path.read_bytes()
        for sid in ("002", "2"):
            self.app.button(key=f"att_details_{self.today}_{sid}").click().run()
            self.assert_no_exception()
            saves = [button.key for button in self.app.button if str(button.key).startswith("att_save_")]
            self.assertEqual(saves, [f"att_save_{self.today}_{sid}"])
        self.app.button(key=f"att_details_{self.today}_2").click().run()
        self.assert_no_exception()
        self.assertFalse(any(str(button.key).startswith("att_save_") for button in self.app.button))
        self.assertEqual(path.read_bytes(), before)

    def test_selfstudy_badge_appears_on_the_closed_row_only_after_attendance_save(self):
        self.fixture.write("monthly_schedule.csv", [
            dict(student_id=sid, date=self.today, slot="1", session_type=kind, reason="通常")
            for sid, kind in (("002", "自習"), ("2", "授業"))
        ])
        self.launch(self.attendance[-1:])
        day = self.today
        badge = "✅ 自習・出席済み"
        selfstudy_row = self.app.main.get_by_key(f"att_row_{day}_002")
        self.assertTrue(any("出欠未登録" in item.value for item in selfstudy_row.markdown))
        self.assertFalse(any(badge in item.value for item in selfstudy_row.markdown))
        self.assertNotIn(f"att_progress_open_{day}_002", {button.key for button in selfstudy_row.button})

        self.app.button(key=f"att_details_{day}_002").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.selectbox(key=f"att_kind_{day}_002").value, "自習")
        self.app.button(key=f"att_save_{day}_002").click().run()
        self.assert_no_exception()
        self.app.run()
        self.assert_no_exception()

        selfstudy_row = self.app.main.get_by_key(f"att_row_{day}_002")
        self.assertEqual(sum(badge in item.value for item in selfstudy_row.markdown), 1)
        self.assertFalse(any("出欠未登録" in item.value for item in selfstudy_row.markdown))
        self.assertEqual(selfstudy_row.button(key=f"att_details_{day}_002").label, "準備・出欠を開く")
        self.assertNotIn(f"att_save_{day}_002", {button.key for button in selfstudy_row.button})
        self.assertNotIn(f"att_progress_open_{day}_002", {button.key for button in selfstudy_row.button})

        lesson_row = self.app.main.get_by_key(f"att_row_{day}_2")
        self.assertFalse(any(badge in item.value for item in lesson_row.markdown))
        self.assertEqual(lesson_row.button(key=f"att_progress_open_{day}_2").label, "進捗を登録")
        saved = pd.read_csv(self.fixture.data / "attendance_log.csv", dtype=str, keep_default_na=False)
        self.assertEqual(
            saved.loc[saved["date"].eq(day)].set_index("student_id")["kind"].to_dict(),
            {"002": "selfstudy", "2": "lesson"},
        )

    def test_manual_progress_navigation_always_uses_normal_save(self):
        self.launch(self.attendance)
        self.open_progress("002")
        self.assertIn(SAVE_CURRICULUM_AND_RETURN, {button.label for button in self.app.button})
        self.app.sidebar.radio(key="page_widget").set_value("管理（入力）").run()
        self.assert_no_exception()
        self.app.sidebar.radio(key="page_widget").set_value("閲覧").run()
        self.assert_no_exception()
        self.assertNotIn("attendance_progress_entry", self.app.session_state)
        self.navigate("進捗")
        self.assertNotIn(SAVE_CURRICULUM_AND_RETURN, {button.label for button in self.app.button})

        self.complete_curriculum_task("002", SAVE_CURRICULUM)

        self.assertEqual(self.app.button(key="app_nav_進捗").proto.type, "primary")
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], "002")
        self.assertFalse(scroll_targets(self.app))

    def test_attendance_optional_jump_supports_contextual_curriculum_save(self):
        self.launch(self.attendance[:2])
        self.assert_daily_summary(count=2, attendance=1, progress=1)
        pending_row = self.app.main.get_by_key(f"att_row_{self.today}_2")
        self.assertEqual(pending_row.button(key=f"att_details_{self.today}_2").label, "準備・出欠を記録")
        self.assertTrue(any("出欠未登録" in item.value for item in pending_row.markdown))
        self.assertFalse(any(str(button.key).startswith("att_progress_open_") for button in pending_row.button))
        lesson_row = self.app.main.get_by_key(f"att_row_{self.today}_002")
        self.assertEqual(lesson_row.button(key=f"att_details_{self.today}_002").label, "準備・出欠を開く")
        self.assertEqual(lesson_row.button(key=f"att_progress_open_{self.today}_002").label, "進捗を登録")
        self.assertEqual(sum("進捗未登録" in item.value for item in lesson_row.markdown), 1)
        self.app.checkbox(key=f"att_open_after_save_{self.today}").check().run()
        self.app.button(key=f"att_details_{self.today}_2").click().run()
        self.app.button(key=f"att_save_{self.today}_2").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.button(key="app_nav_進捗").proto.type, "primary")
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], "2")

        self.complete_curriculum_task("2", SAVE_CURRICULUM_AND_RETURN)

        self.assertEqual(self.app.button(key="app_nav_出席").proto.type, "primary")
        self.assertIn(f"att_details_{self.today}_002", {button.key for button in self.app.button})
        self.assertTrue(self.app.checkbox(key=f"att_open_after_save_{self.today}").value)
        self.assertEqual(len(progress_marks(self.app, self.today, "2")), 1)
        self.assertEqual(progress_marks(self.app, self.today, "002"), [])
        assert_scroll_target(self, self.app, self.today, "2")
        self.assert_daily_summary(count=1, attendance=0, progress=1)
        completed_row = self.app.main.get_by_key(f"att_row_{self.today}_2")
        self.assertEqual(completed_row.button(key=f"att_progress_open_{self.today}_2").label, "進捗を開く")
        self.assertFalse(any("進捗未登録" in item.value for item in completed_row.markdown))
        lesson_row = self.app.main.get_by_key(f"att_row_{self.today}_002")
        self.assertEqual(lesson_row.button(key=f"att_progress_open_{self.today}_002").label, "進捗を登録")


class AttendanceProgressReturnExamTests(unittest.TestCase):
    def setUp(self):
        self.fixture = screen_fixtures.SeparateInputScreensTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = self.fixture.at
        self.data = self.fixture.f.data
        self.day = self.fixture.day
        self.sid = self.fixture.sid

    def write(self, name, rows):
        self.fixture.f.write(name, rows)

    def snapshot(self, name):
        path = self.data / name
        return path.read_bytes(), path.stat().st_mtime_ns

    def assert_page(self, page):
        self.assertFalse(self.app.exception, [error.message for error in self.app.exception])
        self.assertEqual(self.app.button(key=f"app_nav_{page}").proto.type, "primary")

    def button_with_label(self, label):
        buttons = [button for button in self.app.button if button.label == label]
        self.assertEqual(len(buttons), 1, [button.label for button in self.app.button])
        return buttons[0]

    def open_key(self, sid=None):
        return f"att_progress_open_{self.day}_{sid or self.sid}"

    def assert_confirmation(self, *, visible, sid=None):
        self.assertEqual(len(progress_marks(self.app, self.day, sid or self.sid)), int(visible))

    def launch_for_saved_lesson(self):
        self.write("attendance_log.csv", [dict(student_id=self.sid, date=self.day, kind="lesson")])
        self.fixture.run_view()
        self.assert_page("出席")
        self.assert_confirmation(visible=False)
        self.app.button(key=self.open_key()).click().run()
        self.assert_page("進捗")

    def test_exam_write_failure_retains_input_then_retry_returns_and_marks(self):
        self.launch_for_saved_lesson()
        self.app.radio(key="view_mode_trial").set_value("検定課題").run()
        self.assert_page("進捗")
        key = f"kentei_state_{self.sid}_4_DEMO_K01"
        self.app.selectbox(key=key).set_value("完了").run()
        self.assert_page("進捗")

        files = ("attendance_log.csv", "curriculum_progress.csv", "kentei_progress.csv")
        before = {name: self.snapshot(name) for name in files}
        replace = Path.replace
        exam_path = (self.data / "kentei_progress.csv").resolve()
        attempted = []

        def fail_exam_replace(source, target):
            if Path(target).resolve() == exam_path:
                attempted.append(True)
                raise OSError("synthetic exam progress write failure")
            return replace(source, target)

        save_label = "💾 保存して出席へ戻る（検定課題）"
        with patch.object(Path, "replace", fail_exam_replace):
            self.button_with_label(save_label).click().run()

        self.assertEqual(attempted, [True])
        self.assert_page("進捗")
        self.assertEqual(self.app.selectbox(key=key).value, "完了")
        self.assertTrue(any("進捗を保存できませんでした" in entry.value for entry in self.app.error))
        self.assertEqual({name: self.snapshot(name) for name in files}, before)
        self.assertFalse(scroll_targets(self.app))

        self.button_with_label(save_label).click().run()
        self.assert_page("出席")
        self.assert_confirmation(visible=True)
        assert_scroll_target(self, self.app, self.day, self.sid)
        saved = pd.read_csv(exam_path, dtype=str, keep_default_na=False)
        self.assertEqual(
            saved[["student_id", "task_id", "is_done", "done_date"]].to_dict("records"),
            [dict(student_id=self.sid, task_id="DEMO_K01", is_done="true", done_date=self.day)],
        )
        for name in files[:2]:
            self.assertEqual(self.snapshot(name), before[name])

    def test_explicit_no_progress_returns_and_keeps_task_records(self):
        self.launch_for_saved_lesson()
        files = ("attendance_log.csv", "curriculum_progress.csv", "kentei_progress.csv")
        before = {name: self.snapshot(name) for name in files}
        no_progress = self.app.button(key=f"today_no_progress_{self.day}_{self.sid}")
        self.assertEqual(no_progress.label, "進捗なしで完了して出席へ戻る")
        no_progress.click().run()
        self.assert_page("出席")
        self.assert_confirmation(visible=True)
        assert_scroll_target(self, self.app, self.day, self.sid)
        saved = pd.read_csv(self.data / "progress_skip_ok.csv", dtype=str, keep_default_na=False)
        self.assertEqual(
            saved[["date", "student_id"]].to_dict("records"),
            [dict(date=self.day, student_id=self.sid)],
        )
        self.assertEqual({name: self.snapshot(name) for name in files}, before)

        self.app.run()
        self.assert_page("出席")
        self.assert_confirmation(visible=True)
        self.assertFalse(scroll_targets(self.app))

        self.app.button(key=self.open_key()).click().run()
        self.assert_page("進捗")
        self.app.button(key=f"today_no_progress_cancel_{self.day}_{self.sid}").click().run()
        self.assert_page("進捗")
        self.fixture.nav("出席")
        self.assert_confirmation(visible=False)
        self.assertEqual({name: self.snapshot(name) for name in files}, before)

    def test_past_completion_skip_only_and_selfstudy_do_not_confirm(self):
        past = (date.fromisoformat(self.day) - timedelta(days=1)).isoformat()
        students = {
            self.sid: ("過去に完了", "lesson", "授業"),
            "DEMO002": ("課題をスキップ", "lesson", "授業"),
            "DEMO003": ("自習で出席", "selfstudy", "自習"),
        }
        self.write("students.csv", [
            dict(student_id=sid, display_name=name, is_active="true", join_date="2020-01-01")
            for sid, (name, _, _) in students.items()
        ])
        self.write("attendance_log.csv", [
            dict(student_id=sid, date=self.day, kind=kind)
            for sid, (_, kind, _) in students.items()
        ])
        self.write("monthly_schedule.csv", [
            dict(student_id=sid, date=self.day, slot="1", session_type=session_type)
            for sid, (_, _, session_type) in students.items()
        ])
        self.write("curriculum_progress.csv", [
            dict(student_id=self.sid, course_id="DEMO_C01", task_id="DEMO_T01",
                 is_done="true", done_date=past),
            dict(student_id="DEMO003", course_id="DEMO_C01", task_id="DEMO_T01",
                 is_done="true", done_date=self.day),
        ])
        self.write("kentei_progress.csv", [
            dict(student_id="DEMO002", grade="4", task_id="DEMO_K01",
                 is_done="false", is_skip="true", done_date=self.day),
        ])
        self.fixture.run_view()
        self.assert_page("出席")
        self.assert_confirmation(visible=False)
        self.assert_confirmation(visible=False, sid="DEMO002")
        self.assertNotIn(self.open_key("DEMO003"), [button.key for button in self.app.button])
