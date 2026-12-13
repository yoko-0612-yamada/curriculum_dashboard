"""Exercise isolated writes and preserve data when a proposed commit is rejected."""

from dataclasses import replace
import unittest

import pandas as pd
from pandas.testing import assert_frame_equal

from auth_access import AccessDenied
from auth_app_writes import SyntheticWriteCoordinator, WriteAction
from auth_permissions import Operation, Role
from classroom_access import ClassroomTable
from .test_auth_app_isolation import HANDLE, PASSWORD_A, WRITE_ACTION, IsolatedDashboardFixture


class IsolatedWriteTests(IsolatedDashboardFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.change_directory(
            policy={**self.directory.policy, Role.INSTRUCTOR: frozenset({
                Operation.READ, Operation.LIST, Operation.REGISTER,
            })},
            revision="registered-write-scope",
        )
        self.configure_tables({
            ClassroomTable.DEFAULT_SEATS: pd.DataFrame(
                [("002", "1", ""), ("2", "2", "保持する合成メモ")],
                columns=("student_id", "default_seat_no", "note"),
            ),
        }, enable_writes=True)

    def test_competing_open_forms_keep_the_first_committed_change(self):
        first = self.login(self.run_app(self.new_app()))
        second = self.login(self.run_app(self.new_app()))
        for app in (first, second):
            self.start_write(app, "出席", "attendance_register", "002")

        self.submit_write(first, day="2025-10-04", kind="授業")
        self.assertTrue(first.success)
        committed = self.stored_rows(ClassroomTable.ATTENDANCE)
        self.assertEqual(committed.iloc[-1][["student_id", "date"]].tolist(), ["002", "2025-10-04"])
        self.submit_write(second, day="2025-10-05", kind="自習")

        self.assertTrue(any("別の変更" in entry.value for entry in second.error))
        assert_frame_equal(self.stored_rows(ClassroomTable.ATTENDANCE), committed)

    def test_old_form_is_denied_after_permission_revision(self):
        app = self.login(self.run_app(self.new_app()))
        self.start_write(app, "出席", "attendance_register", "002")
        before = self.stored_rows(ClassroomTable.ATTENDANCE)
        form_day = next(widget for widget in app.text_input if (widget.key or "").endswith("_day"))
        form_day.set_value("2025-10-04")
        handle = app.session_state[HANDLE]
        self.button(app, "この内容で確定").click()
        self.change_directory(
            policy={**self.directory.policy, Role.INSTRUCTOR: frozenset({Operation.LIST, Operation.READ})},
            revision="register-removed",
        )

        self.run_app(app)
        self.assert_login_visible(app)
        self.assertIsNone(self.runtime.manager.resolve(handle))
        assert_frame_equal(self.stored_rows(ClassroomTable.ATTENDANCE), before)
        self.login(app)
        self.assertNotIn(WRITE_ACTION, {picker.key for picker in app.selectbox})

    def guarded_fixture(self, execute):
        runtime = self.runtime
        manager = runtime.manager
        ticket = manager.begin_login("Instructor", PASSWORD_A)
        handle = manager.issue(ticket)
        context = manager.access(handle).current_context()
        action = WriteAction(
            "出席", "synthetic_fixture", "合成検証", Operation.REGISTER, (),
            execute, table=ClassroomTable.ATTENDANCE,
        )
        writer = SyntheticWriteCoordinator(manager, runtime._tables, runtime.scoped_reader, (action,), enabled=True)
        return writer, handle, context

    def test_unowned_target_and_mixed_scope_replacement_are_denied(self):
        def attempt(_, _context, _reader, transaction, student_id, _fields):
            with transaction() as tx:
                rows = tx.read(ClassroomTable.ATTENDANCE)
                rows.loc[rows["student_id"].eq(student_id), "kind"] = "self"
                rows.loc[rows["student_id"].eq("2"), "kind"] = "lesson"
                tx.replace(ClassroomTable.ATTENDANCE, rows)

        before = self.stored_rows(ClassroomTable.ATTENDANCE)
        writer, handle, context = self.guarded_fixture(attempt)
        with self.assertRaises(AccessDenied):
            writer.begin(handle, context, "synthetic_fixture", "2")
        writer.begin(handle, context, "synthetic_fixture", "002")
        draft = writer.current_draft(handle)
        with self.assertRaises(AccessDenied):
            writer.submit(handle, draft.token, {})
        assert_frame_equal(self.stored_rows(ClassroomTable.ATTENDANCE), before)

    def test_second_table_or_changed_authority_rolls_back_a_valid_first_stage(self):
        def attempt(_, _context, _reader, transaction, student_id, _fields):
            with transaction() as tx:
                rows = tx.read(ClassroomTable.ATTENDANCE)
                rows.loc[rows["student_id"].eq(student_id), "kind"] = "self"
                tx.replace(ClassroomTable.ATTENDANCE, rows)
                if multiple_tables:
                    with self.assertRaises(AccessDenied):
                        tx.replace(ClassroomTable.DEFAULT_SEATS, tx.read(ClassroomTable.DEFAULT_SEATS))
                else:
                    directory = replace(self.directory, revision="changed-during-write")
                    self.runtime.replace_directory(directory)

        tables = (ClassroomTable.ATTENDANCE, ClassroomTable.DEFAULT_SEATS)
        original = {table: self.stored_rows(table) for table in tables}
        for multiple_tables in (True, False):
            with self.subTest(multiple_tables=multiple_tables):
                writer, handle, context = self.guarded_fixture(attempt)
                writer.begin(handle, context, "synthetic_fixture", "002")
                draft = writer.current_draft(handle)
                with self.assertRaises(AccessDenied):
                    writer.submit(handle, draft.token, {})
                for table in tables:
                    assert_frame_equal(self.stored_rows(table), original[table])
