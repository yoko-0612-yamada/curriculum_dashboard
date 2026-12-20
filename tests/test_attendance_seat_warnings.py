"""Synthetic coverage for the attendance roster's seat summaries and fallback details."""

from datetime import date, timedelta
import unittest

from streamlit.testing.v1 import AppTest

from . import test_progress_ui as progress_fixtures


class AttendanceSeatWarningTests(unittest.TestCase):
    def setUp(self):
        self.fixture = progress_fixtures.ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.day = date.today().isoformat()
        self.yesterday = (date.today() - timedelta(days=1)).isoformat()

    def write_students(self, *ids, departed=()):
        self.fixture.write("students.csv", [
            dict(
                student_id=sid, display_name="同姓同名（架空）", is_active="true",
                leave_date=self.yesterday if sid in departed else "",
            )
            for sid in ids
        ])

    def write_plans(self, *positions):
        self.fixture.write("monthly_schedule.csv", [
            dict(student_id=sid, date=self.day, slot=slot, session_type="授業")
            for sid, slot in positions
        ])

    def launch_attendance(self):
        app = AppTest.from_file(str(self.fixture.app), default_timeout=50)
        app.session_state["auth_ok"] = True
        app.run()
        app.button(key="app_nav_出席").click().run()
        self.assertFalse(app.exception, [error.message for error in app.exception])
        return app

    def row(self, app, sid):
        return app.main.get_by_key(f"att_row_{self.day}_{sid}")

    def seat_warnings(self, app):
        return [
            item.value.removeprefix("⚠ ") for item in app.warning if "座席未登録の予定が" in item.value
        ]

    def fallback_tables(self, app):
        return [
            table.value for table in app.dataframe
            if list(table.value.columns) == ["コマ", "生徒", "状態"]
        ]

    def snapshot(self, *names):
        return {name: (self.fixture.data / name).read_bytes() for name in names}

    def test_visible_slots_keep_alert_count_without_repeating_the_roster(self):
        self.write_students("002", "2")
        self.write_plans(("002", "01"), ("002", "02"), ("2", "1"), ("2", "3"))
        self.fixture.write("schedule_overrides.csv", [
            dict(student_id="2", date=self.day, slot="03", action="キャンセル"),
        ])
        protected = self.snapshot("seat_assignments.csv", "monthly_schedule.csv", "schedule_overrides.csv")
        app = self.launch_attendance()

        self.assertEqual(self.seat_warnings(app), ["座席未登録の予定が 3 件あります。"])
        self.assertEqual(self.fallback_tables(app), [])
        first_summary = self.row(app, "002").markdown[0].value
        self.assertIn("同姓同名（架空）（002）", first_summary)
        self.assertIn("1コマ", first_summary)
        self.assertIn("2コマ", first_summary)
        self.assertEqual(first_summary.count("未配置"), 2)
        second_summary = self.row(app, "2").markdown[0].value
        self.assertIn("同姓同名（架空）（2）", second_summary)
        self.assertIn("1コマ", second_summary)
        self.assertNotIn("3コマ", second_summary)
        self.assertEqual(second_summary.count("未配置"), 1)
        self.assertTrue(any("今日の取消済み予定" in warning.value for warning in app.warning))
        self.assertEqual(self.snapshot(*protected), protected)

        self.fixture.write("seat_assignments.csv", [
            dict(student_id="002", date=self.day, slot="1", seat_no="1"),
            dict(student_id="002", date=self.day, slot="02", seat_no=""),
            dict(student_id="2", date=self.day, slot="01", seat_no="2"),
        ])
        current = self.snapshot(*protected)
        app.run()
        self.assertFalse(app.exception, [error.message for error in app.exception])
        self.assertEqual(self.seat_warnings(app), [])
        self.assertEqual(self.fallback_tables(app), [])
        first_summary = self.row(app, "002").markdown[0].value
        self.assertIn("席1", first_summary)
        self.assertEqual(first_summary.count("未配置"), 1)
        self.assertIn("席2", self.row(app, "2").markdown[0].value)
        self.assertEqual(self.snapshot(*current), current)

    def test_fallback_details_include_only_uncovered_exact_student_ids(self):
        self.write_students("002", "2", "A03", departed=("002", "2"))
        self.write_plans(("002", "01"), ("2", "1"), ("A03", "1"))
        protected = self.snapshot("seat_assignments.csv", "monthly_schedule.csv", "schedule_overrides.csv")
        app = self.launch_attendance()

        self.assertEqual(self.seat_warnings(app), ["座席未登録の予定が 3 件あります。"])
        fallback, = self.fallback_tables(app)
        self.assertTrue(any("生徒一覧に表示できない座席未登録" in item.value for item in app.caption))
        self.assertEqual(
            set(fallback[["コマ", "生徒"]].itertuples(index=False, name=None)),
            {("1", "同姓同名（架空）（002）"), ("1", "同姓同名（架空）（2）")},
        )
        self.assertEqual(len(fallback), 2)
        self.assertIn("未配置", self.row(app, "A03").markdown[0].value)
        for sid in ("002", "2"):
            with self.assertRaises(KeyError):
                self.row(app, sid)
        self.assertEqual(self.snapshot(*protected), protected)
