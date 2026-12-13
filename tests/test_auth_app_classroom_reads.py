"""Exercise classroom reads through the isolated dashboard entry."""

import unittest

import pandas as pd

from auth_app_classroom_reads import ExamScheduleTable
from auth_permissions import Operation, Role
from classroom_access import ClassroomTable

from .test_auth_app_isolation import IsolatedDashboardFixture, PASSWORD_B


_MEMO = "合成の表示対象外メモ"
_UNKNOWN = "合成の不明な入力値"


class IsolatedClassroomReadTests(IsolatedDashboardFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.configure_tables({
            ClassroomTable.DEFAULT_SEATS: pd.DataFrame(
                [("002", "4", _MEMO), ("2", "3", _MEMO), ("", "1", _MEMO)],
                columns=("student_id", "default_seat_no", "note"),
            ),
            ClassroomTable.SEATS: pd.DataFrame(
                [
                    ("2041-03-01", "1", "4", "002", _MEMO),
                    ("2041-03-02", "2", "3", "2", _MEMO),
                    ("2041-03-03", "3", "2", "__RESERVED__", _MEMO),
                    ("2041-03-04", "4", "1", 2, _MEMO),
                    ("2041-03-05", _UNKNOWN, _UNKNOWN, "002", _MEMO),
                ],
                columns=("date", "slot", "seat_no", "student_id", "note"),
            ),
            ClassroomTable.MONTHLY_SCHEDULE: pd.DataFrame(
                [
                    ("2041-05-01", "002", "1", "lesson", _MEMO),
                    ("2041-05-02", "2", "2", "自習", _MEMO),
                    ("2041-05-03", "", "3", "lesson", _MEMO),
                    ("2041-05-04", "002", "4", _UNKNOWN, _MEMO),
                ],
                columns=("date", "student_id", "slot", "session_type", "note"),
            ),
            ClassroomTable.SCHEDULE_OVERRIDES: pd.DataFrame(
                [
                    ("002", "2041-06-01", "1", "move", "13:30", "14:30", "self", _MEMO),
                    ("2", "2041-06-02", "2", "cancel", "14:30", "15:30", "自習", _MEMO),
                    ("", "2041-06-03", "3", "cancel", "15:30", "16:30", "授業", _MEMO),
                    ("002", "2041-06-04", "4", _UNKNOWN, _UNKNOWN, "17:30", "lesson", _MEMO),
                ],
                columns=("student_id", "date", "slot", "action", "start", "end", "session_type", "note"),
            ),
            ExamScheduleTable.SCHEDULE: pd.DataFrame(
                [
                    ("002", "2041-07-01", _MEMO, "準2級", _MEMO),
                    ("2", "2041-07-02", _MEMO, "3", _MEMO),
                    ("", "2041-07-03", _MEMO, "4", _MEMO),
                    ("002", "2041-07-04", _MEMO, _UNKNOWN, _MEMO),
                ],
                columns=("student_id", "exam_date", "exam_type", "grade", "note"),
            ),
            ClassroomTable.TRANSFERS: pd.DataFrame(
                [
                    (_MEMO, "2041-08-01T09:00", "振替", "002", "2041-08-01", "1",
                     "2041-08-08", "2", "授業", "approved", "2041-08-02T09:00", _MEMO),
                    (_MEMO, "2041-08-15T09:00", "欠席", "2", "2041-08-15", "1",
                     "", "", "", "pending", "", _MEMO),
                    (_MEMO, "2041-08-18T09:00", "振替", "", "2041-08-18", "1",
                     "2041-08-25", "2", "授業", "approved", "", _MEMO),
                    (_MEMO, "2041-08-22T09:00", _UNKNOWN, "002", "", "",
                     _UNKNOWN, "2", "self", _UNKNOWN, "", _MEMO),
                ],
                columns=(
                    "request_id", "created_at", "request_type", "student_id", "source_date",
                    "source_slot", "requested_date", "slot", "session_type", "status",
                    "approved_at", "note",
                ),
            ),
        })

    def _assert_only_scoped_read_views(self, app, student_id):
        self.assertEqual({button.label for button in app.button}, {"ログアウト", "アカウント切替"})
        self.assertFalse(app.warning)
        self.assertFalse(app.metric)
        self.assertFalse(app.get("download_button"))
        self.assertFalse(app.get("data_editor"))
        self.assertTrue(app.dataframe)
        self.assertEqual(list(self.read_ids), self.reads)
        for table, item in zip(self.reads, app.dataframe, strict=True):
            frame = item.value
            self.assertEqual(set(frame["student_id"]), {student_id})
            self.assertEqual(tuple(frame["student_id"]), self.read_ids[table])
            visible = frame.to_string(index=False)
            self.assertNotIn(_MEMO, visible)
            self.assertNotIn(_UNKNOWN, visible)

    def test_seats_show_only_personal_assignments_and_keep_zero_prefixed_id(self):
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "座席")
        self.assertEqual([item.value for item in app.subheader], ["基本席の記録", "保存済みの座席記録"])
        self.assertEqual(self.reads, [ClassroomTable.DEFAULT_SEATS, ClassroomTable.SEATS])
        self._assert_only_scoped_read_views(app, "002")
        self.assertEqual(app.dataframe[0].value["default_seat_no"].tolist(), ["4"])
        seats = app.dataframe[1].value
        self.assertEqual(seats["date"].tolist(), ["2041-03-01", "2041-03-05"])
        self.assertEqual(seats["slot"].tolist(), ["1", ""])
        self.assertEqual(seats["seat_no"].tolist(), ["4", ""])

        self.button(app, "アカウント切替").click()
        self.run_app(app)
        self.assertFalse(app.dataframe)
        self.assertEqual(self.reads, [])
        self.login(app, "Administrator", PASSWORD_B)
        self.open_page(app, "座席")
        self._assert_only_scoped_read_views(app, "2")
        self.assertEqual(app.dataframe[0].value["default_seat_no"].tolist(), ["3"])
        self.assertEqual(app.dataframe[1].value["date"].tolist(), ["2041-03-02"])

    def test_calendar_lists_only_scoped_lesson_changes_and_exam_dates(self):
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "カレンダー")
        self.assertEqual([item.value for item in app.subheader], ["保存済みの月予定", "日別の予定変更", "検定予定"])
        self.assertEqual(self.reads, [
            ClassroomTable.MONTHLY_SCHEDULE, ClassroomTable.SCHEDULE_OVERRIDES, ExamScheduleTable.SCHEDULE,
        ])
        self._assert_only_scoped_read_views(app, "002")
        lessons, overrides, exams = (item.value for item in app.dataframe)
        self.assertEqual(lessons["date"].tolist(), ["2041-05-01", "2041-05-04"])
        self.assertEqual(lessons["session_type"].tolist(), ["授業", ""])
        self.assertEqual(overrides["date"].tolist(), ["2041-06-01", "2041-06-04"])
        self.assertEqual(overrides["action"].tolist(), ["時間変更", ""])
        self.assertEqual(overrides["start"].tolist(), ["13:30", ""])
        self.assertEqual(exams["exam_date"].tolist(), ["2041-07-01", "2041-07-04"])
        self.assertEqual(exams["grade"].tolist(), ["準2級", ""])
        self.assertNotIn("exam_type", exams.columns)

    def test_transfer_requests_omit_other_students_and_free_text(self):
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "振替")
        self.assertEqual([item.value for item in app.subheader], ["振替の受付・予定"])
        self.assertEqual(self.reads, [ClassroomTable.TRANSFERS])
        self._assert_only_scoped_read_views(app, "002")
        requests = app.dataframe[0].value
        self.assertEqual(requests["requested_date"].tolist(), ["2041-08-08", ""])
        self.assertEqual(requests["request_type"].tolist(), ["振替", ""])
        self.assertEqual(requests["status"].tolist(), ["承認済み", ""])
        self.assertNotIn("request_id", requests.columns)

    def test_classroom_views_deny_without_both_permissions_before_source_reads(self):
        for operation in (Operation.LIST, Operation.READ):
            with self.subTest(operation=operation):
                self.change_directory(
                    policy={**self.directory.policy, Role.INSTRUCTOR: frozenset({operation})},
                    revision=f"classroom-{operation.value}-only",
                )
                app = self.login(self.run_app(self.new_app()))
                for page in ("座席", "カレンダー", "振替"):
                    with self.subTest(page=page):
                        self.open_page(app, page)
                        self.assertEqual(self.reads, [])
                        self.assertEqual(self.read_ids, {})
                        self.assertFalse(app.dataframe)
                        self.assertTrue(app.error)
