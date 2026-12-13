"""Exercise authorized classroom writes through the isolated dashboard."""

import unittest

import pandas as pd

from auth_app_classroom_reads import ExamScheduleTable
from auth_permissions import Operation, Role
from classroom_access import ClassroomTable

from .test_auth_app_isolation import IsolatedDashboardFixture, WRITE_ACTION


_TRANSFER_COLUMNS = (
    "request_id", "created_at", "request_type", "student_id", "source_date",
    "source_slot", "requested_date", "slot", "session_type", "status", "approved_at", "note",
)


class IsolatedClassroomWriteTests(IsolatedDashboardFixture, unittest.TestCase):
    def allow_operations(self, *operations):
        self.change_directory(
            policy={**self.directory.policy, Role.INSTRUCTOR: frozenset({Operation.READ, Operation.LIST, *operations})},
            revision="classroom-" + "-".join(operation.value for operation in operations),
        )

    def test_attendance_registration_and_correction_preserve_existing_notes_and_exact_ids(self):
        table = ClassroomTable.ATTENDANCE
        self.configure_tables({}, enable_writes=True)
        self.allow_operations(Operation.REGISTER, Operation.CORRECT)
        before = self.stored_rows(table)
        app = self.login(self.run_app(self.new_app()))

        self.start_write(app, "出席", "attendance_register", "002")
        self.submit_write(app, day="2025-10-02", kind="自習")
        pd.testing.assert_frame_equal(self.stored_rows(table), before)

        self.start_write(app, "出席", "attendance_register", "002")
        self.submit_write(app, day="2025-10-04", kind="授業")
        self.start_write(app, "出席", "attendance_correct", "002")
        self.submit_write(app, day="2025-10-02", kind="自習")

        after = self.stored_rows(table)
        self.assertEqual(after.loc[after["student_id"].eq("002")].sort_values("date").values.tolist(), [
            ["2025-10-02", "002", "self", "合成の非公開メモA"],
            ["2025-10-04", "002", "lesson", ""],
        ])
        pd.testing.assert_frame_equal(
            before.loc[before["student_id"].eq("2")].reset_index(drop=True),
            after.loc[after["student_id"].eq("2")].reset_index(drop=True),
        )

    def test_basic_seat_save_and_delete_require_distinct_permissions(self):
        table = ClassroomTable.DEFAULT_SEATS
        self.configure_tables({
            table: pd.DataFrame(
                [("2", "3", "合成の別生徒メモ")],
                columns=("student_id", "default_seat_no", "note"),
            ),
            ClassroomTable.SEATS: pd.DataFrame(columns=("date", "slot", "seat_no", "student_id", "note")),
        }, enable_writes=True)
        self.allow_operations(Operation.REGISTER, Operation.SAVE)
        app = self.login(self.run_app(self.new_app()))
        self.start_write(app, "座席", "default_seat_register", "002")
        self.submit_write(app, seat_no="1")
        self.start_write(app, "座席", "default_seat_save", "002")
        self.assertTrue({"default_seat_delete", "メモのない基本席設定を削除"}.isdisjoint(
            app.selectbox(key=WRITE_ACTION).options,
        ))
        self.submit_write(app, seat_no="4")
        self.assertEqual(self.stored_rows(table).set_index("student_id").loc["002", "default_seat_no"], "4")

        self.allow_operations(Operation.DELETE)
        self.login(self.run_app(app))
        self.start_write(app, "座席", "default_seat_delete", "002")
        self.assertTrue({"default_seat_save", "基本席設定を変更"}.isdisjoint(app.selectbox(key=WRITE_ACTION).options))
        self.submit_write(app)
        self.assertEqual(self.stored_rows(table).values.tolist(), [["2", "3", "合成の別生徒メモ"]])
        self.assertTrue(self.stored_rows(ClassroomTable.SEATS).empty)

    def test_transfer_register_and_reject_keep_pending_requests_for_other_students(self):
        table = ClassroomTable.TRANSFERS
        outside = pd.DataFrame([(
            "synthetic-outside-request", "2025-10-05 09:00:00", "振替追加", "2", "", "",
            "2025-10-10", "3", "授業", "pending", "", "合成の別受付メモ",
        )], columns=_TRANSFER_COLUMNS)
        self.configure_tables({table: outside}, enable_writes=True)
        self.allow_operations(Operation.REGISTER, Operation.REJECT)
        app = self.login(self.run_app(self.new_app()))

        self.start_write(app, "振替", "transfer_register", "002")
        self.submit_write(
            app, request_type="振替追加", source_date="", source_slot="",
            requested_date="2025-10-09", slot="2", session_type="授業",
        )
        pending = self.stored_rows(table)
        own = pending.loc[pending["student_id"].eq("002")]
        self.assertEqual(own[["requested_date", "slot", "status"]].values.tolist(), [["2025-10-09", "2", "pending"]])

        self.start_write(app, "振替", "transfer_reject", "002")
        self.submit_write(app, request_type="振替追加", day="2025-10-10", slot="3")
        pd.testing.assert_frame_equal(self.stored_rows(table), pending)

        self.start_write(app, "振替", "transfer_reject", "002")
        self.submit_write(app, request_type="振替追加", day="2025-10-09", slot="2")
        final = self.stored_rows(table)
        self.assertEqual(
            final.loc[final["student_id"].eq("002"), ["request_id", "status", "approved_at"]].values.tolist(),
            [[own["request_id"].iat[0], "rejected", ""]],
        )
        pd.testing.assert_frame_equal(final.loc[final["student_id"].eq("2")].reset_index(drop=True), outside)

    def test_calendar_remains_read_only_even_with_classroom_write_permissions(self):
        exam = pd.DataFrame([("002", "2025-10-06", "3級")], columns=("student_id", "exam_date", "grade"))
        self.configure_tables({
            ClassroomTable.MONTHLY_SCHEDULE: pd.DataFrame(columns=("date", "student_id", "slot", "session_type")),
            ClassroomTable.SCHEDULE_OVERRIDES: pd.DataFrame(columns=(
                "student_id", "date", "slot", "action", "start", "end", "session_type",
            )),
            ExamScheduleTable.SCHEDULE: exam,
        }, enable_writes=True)
        self.allow_operations(Operation.REGISTER, Operation.SAVE, Operation.CORRECT, Operation.CANCEL, Operation.DELETE)
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "カレンダー")

        self.assertEqual({button.label for button in app.button}, {"ログアウト", "アカウント切替"})
        self.assertNotIn(WRITE_ACTION, {control.key for control in (*app.selectbox, *app.radio)})
        self.assertEqual(app.dataframe[2].value["exam_date"].tolist(), ["2025-10-06"])
        pd.testing.assert_frame_equal(self.stored_rows(ExamScheduleTable.SCHEDULE), exam)
