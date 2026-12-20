"""Use the selected student ID end to end when two students share a name."""
from datetime import date
import unittest
from unittest.mock import patch

import pandas as pd
from streamlit.delta_generator import DeltaGenerator
from streamlit.testing.v1 import AppTest


class SidebarStudentIdentityTests(unittest.TestCase):
    def setUp(self):
        from .test_progress_ui import ProgressUiTests

        self.fixture = ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.today = str(date.today())
        self.students = [
            dict(student_id=sid, display_name="同名生徒（架空）", is_active="true")
            for sid in ("002", "2")
        ]
        self.fixture.write("students.csv", self.students)
        self.fixture.write("monthly_schedule.csv", [
            dict(student_id=sid, date=self.today, slot="1", session_type="授業", reason="通常")
            for sid in ("002", "2")
        ])
        self.fixture.write("timeslots.csv", [dict(slot="1", start_time="15:00", end_time="16:00")])
        self.app = AppTest.from_file(str(self.fixture.app), default_timeout=60)
        self.app.session_state["auth_ok"] = True
        self.app.run()
        self.assert_no_exception()

    def assert_no_exception(self):
        self.assertFalse(self.app.exception, [error.message for error in self.app.exception])

    def test_attendance_jump_and_both_progress_saves_use_exact_id(self):
        selector = self.app.sidebar.selectbox(key="sidebar_student")
        self.assertIn("同名生徒（架空）（002）", selector.options)
        self.assertIn("同名生徒（架空）（2）", selector.options)

        self.app.checkbox(key=f"att_open_after_save_{self.today}").check().run()
        self.app.button(key=f"att_details_{self.today}_2").click().run()
        self.app.button(key=f"att_save_{self.today}_2").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.sidebar.selectbox(key="sidebar_student").value, "同名生徒（架空）（2）")
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], "2")
        attendance = pd.read_csv(self.fixture.data / "attendance_log.csv", dtype=str)
        self.assertEqual(attendance["student_id"].tolist(), ["2"])

        self.app.selectbox(key="curr_state_2_DEMO_C01_DEMO_T01").set_value("完了").run()
        next(button for button in self.app.button if button.label == "💾 保存して出席へ戻る（カリキュラム課題）").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.button(key="app_nav_出席").proto.type, "primary")
        curriculum = pd.read_csv(self.fixture.data / "curriculum_progress.csv", dtype=str)
        self.assertEqual(curriculum.loc[curriculum["is_done"] == "true", "student_id"].tolist(), ["2"])
        self.assertNotIn("002", curriculum["student_id"].tolist())

        self.app.button(key="app_nav_進捗").click().run()
        self.app.radio(key="view_mode_trial").set_value("検定課題").run()
        self.app.sidebar.selectbox(key="sidebar_student").set_value("同名生徒（架空）（002）").run()
        self.app.selectbox(key="kentei_state_002_4_DEMO_K01").set_value("完了").run()
        next(button for button in self.app.button if button.label == "💾 保存（検定課題）").click().run()
        self.assert_no_exception()
        exam = pd.read_csv(self.fixture.data / "kentei_progress.csv", dtype=str)
        self.assertEqual(exam.loc[exam["is_done"] == "true", "student_id"].tolist(), ["002"])
        self.assertNotIn("2", exam["student_id"].tolist())

    def test_when_selected_id_disappears_no_other_student_is_selected(self):
        self.app.sidebar.selectbox(key="sidebar_student").set_value("同名生徒（架空）（2）").run()
        self.fixture.write("students.csv", [self.students[0]])
        self.app.run()
        self.assert_no_exception()
        self.assertEqual(self.app.sidebar.selectbox(key="sidebar_student").value, "（全員）")
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], "")

    def attendance_header_details(self):
        nav = self.app.main.get_by_key("app_navigation")
        return nav.get_by_key("attendance_header_status").get("popover")

    def test_header_popovers_keep_the_summary_and_exact_missing_student(self):
        self.fixture.write("attendance_log.csv", [
            dict(student_id="2", date=self.today, kind="lesson"),
        ])
        self.app.run()
        self.assert_no_exception()

        missing, summary = self.attendance_header_details()
        self.assertEqual(missing.proto.popover.label, "進捗未登録 1件")
        self.assertEqual(summary.proto.popover.label, "今日の入力状況")
        self.assertEqual([button.key for button in missing.button], ["jump_missing_2"])
        self.assertIn("出欠 1 / 進捗 1 / サブ 0 / タイピング 1", summary.markdown[0].value)
        self.assertEqual(len([node for node in self.app.markdown if "最終確認｜今日の入力状況" in node.value]), 1)

        missing.button(key="jump_missing_2").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.button(key="app_nav_進捗").proto.type, "primary")
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], "2")
        for screen in ("進捗", "確認", "座席", "カレンダー"):
            with self.subTest(screen=screen):
                self.app.button(key=f"app_nav_{screen}").click().run()
                self.assert_no_exception()
                missing, summary = self.attendance_header_details()
                self.assertEqual(missing.proto.popover.label, "進捗未登録 1件")
                self.assertEqual(summary.proto.popover.label, "今日の入力状況")
                self.assertEqual([button.key for button in missing.button], ["jump_missing_2"])
                self.assertIn("出欠 1 / 進捗 1", summary.markdown[0].value)

    def test_header_opens_exact_students_and_refreshes_after_each_save(self):
        self.fixture.write("attendance_log.csv", [
            dict(student_id=sid, date=self.today, kind="lesson") for sid in ("002", "2")
        ])
        self.app.button(key="app_nav_座席").click().run()
        self.assert_no_exception()
        missing, _ = self.attendance_header_details()
        self.assertEqual(missing.proto.popover.label, "進捗未登録 2件")

        missing.button(key="jump_missing_2").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.button(key="app_nav_進捗").proto.type, "primary")
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], "2")
        self.app.selectbox(key="curr_state_2_DEMO_C01_DEMO_T01").set_value("完了").run()
        next(button for button in self.app.button if button.label == "💾 保存（カリキュラム課題）").click().run()
        self.assert_no_exception()
        missing, summary = self.attendance_header_details()
        self.assertEqual(missing.proto.popover.label, "進捗未登録 1件")
        self.assertEqual([button.key for button in missing.button], ["jump_missing_002"])
        self.assertIn("出欠 0 / 進捗 1", summary.markdown[0].value)

        missing.button(key="jump_missing_002").click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.session_state["_sidebar_selected_student_id"], "002")
        self.app.radio(key="view_mode_trial").set_value("検定課題").run()
        self.app.selectbox(key="kentei_state_002_4_DEMO_K01").set_value("完了").run()
        next(button for button in self.app.button if button.label == "💾 保存（検定課題）").click().run()
        self.assert_no_exception()
        missing, summary = self.attendance_header_details()
        self.assertEqual(missing.proto.popover.label, "進捗未登録 0件")
        self.assertFalse(missing.button)
        self.assertIn("出欠 0 / 進捗 0", summary.markdown[0].value)

        for path, expected in (("curriculum_progress.csv", "2"), ("kentei_progress.csv", "002")):
            saved = pd.read_csv(self.fixture.data / path, dtype=str)
            self.assertEqual(saved.loc[saved["is_done"].eq("true"), "student_id"].tolist(), [expected])

    def test_calendar_and_seating_use_saved_records_without_syncing_subtasks(self):
        self.fixture.write("attendance_log.csv", [
            dict(student_id="2", date=self.today, kind="lesson"),
        ])
        self.fixture.write("sub_curricula.csv", [dict(sub_id="S", sub_name="サブ", is_active="true")])
        self.fixture.write("sub_curriculum_items.csv", [
            dict(sub_id="S", item_id="I", item_name="項目", order=1, is_active="true"),
        ])
        self.fixture.write("student_sub_progress.csv", [
            dict(student_id="2", sub_id="S", current_item_id="I", is_active="true"),
        ])
        record = self.fixture.data / "sub_daily_check.csv"
        before = record.read_bytes()
        for screen in ("座席", "カレンダー"):
            self.app.button(key=f"app_nav_{screen}").click().run()
            self.assert_no_exception()
            missing, summary = self.attendance_header_details()
            self.assertEqual(missing.proto.popover.label, "進捗未登録 1件")
            self.assertIn("サブ 0", summary.markdown[0].value)
            self.assertEqual(record.read_bytes(), before)

        # The current calendar draft removes the only recorded lesson today.
        # The teacher's progress reminder remains based on the saved schedule.
        self.app.session_state["monthly_schedule_edit_dirty"] = True
        self.app.session_state["monthly_schedule_edit_df"] = pd.DataFrame(
            {"date": [self.today], "student_id": ["002"], "slot": ["1"], "session_type": ["授業"]}
        )
        self.app.run()
        self.assert_no_exception()
        missing, _ = self.attendance_header_details()
        self.assertEqual([button.key for button in missing.button], ["jump_missing_2"])
        self.assertEqual(record.read_bytes(), before)
        self.app.button(key="app_nav_進捗").click().run()
        self.assert_no_exception()
        _, summary = self.attendance_header_details()
        self.assertIn("サブ 1", summary.markdown[0].value)

        # A corrupt progress-only log should warn in the header without stopping seating.
        broken = b'date,student_id\n"broken'
        record.write_bytes(broken)
        self.app.button(key="app_nav_座席").click().run()
        self.assert_no_exception()
        missing, summary = self.attendance_header_details()
        self.assertEqual(missing.proto.popover.label, "進捗未登録 要確認")
        self.assertIn("今日の記録を読み込めません", summary.markdown[0].value)
        self.assertEqual(record.read_bytes(), broken)

    def test_header_popovers_work_with_the_older_streamlit_signature(self):
        render_popover = DeltaGenerator.popover

        def legacy_popover(column, label, *, use_container_width=False):
            return render_popover(column, label, use_container_width=use_container_width)

        with patch.object(DeltaGenerator, "popover", legacy_popover):
            self.app.run()

        self.assert_no_exception()
        missing, summary = self.attendance_header_details()
        self.assertEqual(missing.proto.popover.label, "進捗未登録 0件")
        self.assertEqual(summary.proto.popover.label, "今日の入力状況")

    def test_header_popovers_handle_an_empty_schedule_and_enrollment_error(self):
        self.fixture.write("monthly_schedule.csv", [])
        self.app.run()
        self.assert_no_exception()
        missing, summary = self.attendance_header_details()
        self.assertEqual(missing.proto.popover.label, "進捗未登録 0件")
        self.assertIn("今日の進捗未登録はありません", missing.info[0].value)
        self.assertIn("すべて入力済み", summary.markdown[0].value)

        self.fixture.write("students.csv", [dict(self.students[0], join_date="invalid"), self.students[1]])
        self.app.run()
        self.assert_no_exception()
        missing, summary = self.attendance_header_details()
        self.assertEqual(missing.proto.popover.label, "進捗未登録 要確認")
        self.assertTrue(missing.warning)
        self.assertIn("在籍日付エラー", summary.markdown[0].value)
