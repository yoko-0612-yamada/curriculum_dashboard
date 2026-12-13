"""Synthetic fixtures for the classroom data boundary and its write transactions."""

from contextlib import contextmanager
import csv
from dataclasses import replace
from datetime import date
from io import StringIO
import unittest

import pandas as pd

from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from classroom_access import ClassroomAccess, ClassroomTable, ClassroomUnavailable, TransferRequest


DAY = date(2032, 4, 3)
NEXT_DAY = date(2032, 4, 4)
ATTENDANCE_FIELDS = ("date", "student_id", "kind", "memo")
TRANSFER_FIELDS = (
    "request_id", "created_at", "request_type", "student_id", "source_date",
    "source_slot", "requested_date", "slot", "session_type", "note", "status", "approved_at",
)


def make_frame(fields, rows):
    return pd.DataFrame.from_records(rows, columns=fields)


def make_transfer(request_id, student_id, *, status="pending"):
    return (
        request_id, "2032-04-03 09:00:00", "振替追加", student_id, "", "",
        NEXT_DAY.isoformat(), "2", "授業", "private free text", status, "",
    )


class SyntheticTransaction:
    def __init__(self, store):
        self.store = store
        self.pending = {}

    def read(self, table):
        result = self.store.read_table(table)
        if self.store.after_transaction_read is not None:
            self.store.after_transaction_read()
        return result

    def replace(self, table, frame):
        self.store.replace_attempts += 1
        self.pending[table] = frame.copy(deep=True)
        if self.store.after_staging is not None:
            self.store.after_staging()
        if self.store.fail_on_replace:
            raise OSError("synthetic write failure")


class SyntheticTables:
    def __init__(self, tables):
        self.tables = tables
        self.after_read = None
        self.after_transaction_read = None
        self.after_staging = None
        self.fail_on_replace = False
        self.replace_attempts = 0

    def read_table(self, table):
        result = self.tables[table].copy(deep=True)
        if self.after_read is not None:
            self.after_read()
        return result

    @contextmanager
    def transaction(self):
        tx = SyntheticTransaction(self)
        yield tx
        self.tables.update(tx.pending)


class ClassroomAccessTests(unittest.TestCase):
    def setUp(self):
        day = DAY.isoformat()
        next_day = NEXT_DAY.isoformat()
        self.store = SyntheticTables({
            ClassroomTable.STUDENTS: make_frame(("student_id", "display_name"), (
                ("002", "Learner Zero"), ("2", "Learner Outside"), ("NA", "Learner NA"),
            )),
            ClassroomTable.ATTENDANCE: make_frame(ATTENDANCE_FIELDS, (
                (day, "002", "lesson", "private free text"),
                (day, "2", "lesson", "outside record"),
                (next_day, "002", "self", "keep another day"),
                (day, "NA", "lesson", "allowed by exact ID"),
            )),
            ClassroomTable.SEATS: make_frame(("date", "slot", "seat_no", "student_id", "note"), (
                (day, "1", "1", "002", "private free text"),
                (day, "1", "2", "2", "outside record"),
            )),
            ClassroomTable.DEFAULT_SEATS: make_frame(("student_id", "default_seat_no", "note"), (
                ("002", "1", "private free text"), ("2", "2", "outside record"),
            )),
            ClassroomTable.MONTHLY_SCHEDULE: make_frame(("date", "student_id", "slot", "session_type", "reason"), (
                (day, "002", "1", "授業", "private free text"),
                (day, "2", "1", "授業", "outside record"),
            )),
            ClassroomTable.SCHEDULE_OVERRIDES: make_frame(
                ("student_id", "date", "slot", "action", "start", "end", "session_type", "note"), (
                    ("002", day, "1", "追加", "", "", "授業", "private free text"),
                    ("2", day, "1", "追加", "", "", "授業", "outside record"),
                ),
            ),
            ClassroomTable.TRANSFERS: make_frame(TRANSFER_FIELDS, (
                make_transfer("TR00001", "002"), make_transfer("TR00002", "2"),
            )),
        })
        self.subject = AuthenticatedSubject("synthetic-staff", "session-one")
        self.account = Account(
            "synthetic-staff", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002", "NA"}),
        )
        self.permissions = PermissionSnapshot(
            self.account, {Role.INSTRUCTOR: frozenset(Operation)}, "revision-one",
        )
        self.auth = AccessControl(lambda: self.subject, lambda _account_id: self.permissions)
        self.access = ClassroomAccess(self.auth, self.store.read_table, self.store.transaction)
        self.context = self.auth.current_context()
        self.assertIsNotNone(self.context)

    def allow_operations(self, *operations):
        self.permissions = replace(
            self.permissions, policy={Role.INSTRUCTOR: frozenset(operations)}, revision="revision-limited",
        )
        self.context = self.auth.current_context()
        self.assertIsNotNone(self.context)

    def test_lists_only_include_authorized_rows_and_remove_free_text(self):
        for table in ClassroomTable:
            with self.subTest(table=table):
                frame = self.access.list_rows(self.context, table)
                expected = self.store.tables[table].student_id
                self.assertEqual(sorted(frame.student_id), sorted(value for value in expected if value != "2"))
                self.assertTrue({"memo", "note", "reason"}.isdisjoint(frame.columns))
        students = self.access.list_rows(self.context, ClassroomTable.STUDENTS)
        self.assertEqual(set(students.display_name), {"Learner Zero", "Learner NA"})

    def test_student_projection_does_not_retain_source_categories_or_attributes(self):
        table = ClassroomTable.STUDENTS
        source = self.store.tables[table]
        source["student_id"] = pd.Categorical(source["student_id"], categories=["002", "2", "NA", "Hidden ID"])
        source["display_name"] = pd.Categorical(
            source["display_name"], categories=["Learner Zero", "Learner Outside", "Learner NA", "Hidden Name"],
        )
        source.attrs["internal roster context"] = {"other student": "2"}

        projected = self.access.list_rows(self.context, table)
        self.assertEqual(projected.values.tolist(), [["002", "Learner Zero"], ["NA", "Learner NA"]])
        self.assertFalse(any(isinstance(dtype, pd.CategoricalDtype) for dtype in projected.dtypes))
        self.assertEqual(projected.attrs, {})

    def test_individual_read_keeps_leading_zero_and_na_as_literal_ids(self):
        for student_id in ("002", "NA"):
            frame = self.access.read_student(self.context, ClassroomTable.ATTENDANCE, student_id)
            self.assertGreater(len(frame.index), 0)
            self.assertEqual(set(frame.student_id), {student_id})
            self.assertNotIn("memo", frame.columns)
        for rejected_id in ("2", 2, " 002", ""):
            with self.subTest(student_id=rejected_id):
                with self.assertRaises(AccessDenied):
                    self.access.read_student(self.context, ClassroomTable.ATTENDANCE, rejected_id)

    def test_search_and_aggregate_exclude_out_of_scope_students(self):
        matches = self.access.search_students(self.context, "Learner")
        self.assertEqual(set(matches.student_id), {"002", "NA"})
        self.assertTrue(self.access.search_students(self.context, "Outside").empty)
        self.assertEqual(self.access.count_rows(self.context, ClassroomTable.ATTENDANCE), 3)

    def test_search_returns_no_students_when_scope_is_empty(self):
        self.permissions = replace(
            self.permissions, account=replace(self.account, student_ids=frozenset()), revision="empty-scope",
        )
        context = self.auth.current_context()
        self.assertIsNotNone(context)
        self.assertTrue(self.access.search_students(context, "Learner").empty)

    def test_read_withholds_results_if_permissions_change_in_the_reader(self):
        def change_revision():
            self.permissions = replace(self.permissions, revision="changed-while-reading")

        self.store.after_read = change_revision
        with self.assertRaises(AccessDenied):
            self.access.search_students(self.context, "Learner")

    def test_reads_and_csv_require_their_own_operations(self):
        table = ClassroomTable.ATTENDANCE
        self.allow_operations(Operation.LIST)
        self.assertEqual(len(self.access.list_rows(self.context, table)), 3)
        for action in (
            lambda: self.access.read_student(self.context, table, "002"),
            lambda: self.access.count_rows(self.context, table),
            lambda: self.access.export_csv(self.context, table),
        ):
            with self.assertRaises(AccessDenied):
                action()
        self.allow_operations(Operation.EXPORT_CSV)
        with self.assertRaises(AccessDenied):
            self.access.export_csv(self.context, table)

    def test_csv_is_scoped_and_preserves_structured_learner_values(self):
        payload = self.access.export_csv(self.context, ClassroomTable.ATTENDANCE)
        reader = csv.DictReader(StringIO(payload))
        rows = list(reader)
        self.assertEqual({row["student_id"] for row in rows}, {"002", "NA"})
        self.assertTrue({"date", "student_id", "kind"}.issubset(reader.fieldnames))
        self.assertNotIn("memo", reader.fieldnames)
        self.assertNotIn("private free text", payload)
        self.assertNotIn("outside record", payload)

    def test_scoped_read_rejects_stale_sessions_and_revisions(self):
        table = ClassroomTable.STUDENTS
        original_context = self.context
        original_subject = self.subject
        for state in (None, replace(original_subject, session_generation="session-new")):
            self.subject = state
            with self.assertRaises(AccessDenied):
                self.access.list_rows(original_context, table)
        self.subject = original_subject
        self.permissions = replace(self.permissions, revision="new-policy")
        with self.assertRaises(AccessDenied):
            self.access.list_rows(original_context, table)

    def test_attendance_correction_and_retry_preserve_unrelated_rows(self):
        table = ClassroomTable.ATTENDANCE
        self.allow_operations(Operation.CORRECT)
        before = self.store.tables[table].copy(deep=True)
        matching = before.student_id.eq("002") & before.date.eq(DAY.isoformat())
        for _ in range(2):
            self.access.save_attendance(self.context, "002", DAY, "lesson", "revised", count=2)
        after = self.store.tables[table]
        matching_after = after.student_id.eq("002") & after.date.eq(DAY.isoformat())
        self.assertEqual(after.loc[matching_after, ["kind", "memo"]].values.tolist(), [["lesson", "revised"]] * 2)
        pd.testing.assert_frame_equal(
            before.loc[~matching].reset_index(drop=True), after.loc[~matching_after].reset_index(drop=True),
        )

    def test_attendance_register_permission_cannot_correct_an_existing_record(self):
        table = ClassroomTable.ATTENDANCE
        self.allow_operations(Operation.REGISTER)
        before = self.store.tables[table].copy(deep=True)
        with self.assertRaises(AccessDenied):
            self.access.save_attendance(self.context, "002", DAY, "lesson")
        pd.testing.assert_frame_equal(self.store.tables[table], before)
        self.access.save_attendance(self.context, "NA", NEXT_DAY, "self")
        after = self.store.tables[table]
        inserted = after.student_id.eq("NA") & after.date.eq(NEXT_DAY.isoformat())
        self.assertEqual(after.loc[inserted, "kind"].tolist(), ["self"])

    def test_attendance_rejects_outside_scope_and_schedule_coupled_states(self):
        table = ClassroomTable.ATTENDANCE
        recorded = self.store.tables[table]
        recorded.loc[recorded.student_id.eq("NA"), "kind"] = "absence"
        before = recorded.copy(deep=True)
        for student_id, kind in (("2", "lesson"), ("002", "cancel"), ("NA", "lesson")):
            with self.subTest(student_id=student_id, kind=kind):
                with self.assertRaises(AccessDenied):
                    self.access.save_attendance(self.context, student_id, DAY, kind)
        pd.testing.assert_frame_equal(self.store.tables[table], before)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_default_seat_create_update_delete_only_change_owned_rows(self):
        table = ClassroomTable.DEFAULT_SEATS
        outside = self.store.tables[table].loc[lambda rows: rows.student_id.eq("2")].reset_index(drop=True)
        self.access.save_default_seat(self.context, "NA", "4")
        self.access.save_default_seat(self.context, "002", "3", note="changed")
        self.access.save_default_seat(self.context, "002", "")
        after = self.store.tables[table]
        pd.testing.assert_frame_equal(after.loc[after.student_id.eq("2")].reset_index(drop=True), outside)
        self.assertNotIn("002", after.student_id.tolist())
        self.assertEqual(after.loc[after.student_id.eq("NA"), "default_seat_no"].tolist(), ["4"])

    def test_default_seat_delete_cannot_use_save_permission(self):
        table = ClassroomTable.DEFAULT_SEATS
        self.allow_operations(Operation.SAVE)
        before = self.store.tables[table].copy(deep=True)
        with self.assertRaises(AccessDenied):
            self.access.save_default_seat(self.context, "002", "")
        pd.testing.assert_frame_equal(self.store.tables[table], before)

    def test_transfer_register_and_reject_keep_history_and_other_requests(self):
        table = ClassroomTable.TRANSFERS
        before = self.store.tables[table].copy(deep=True)
        request = TransferRequest("振替追加", requested_date=NEXT_DAY, slot="3", session_type="授業")
        request_id = self.access.register_transfer(self.context, "002", request)
        self.assertNotIn(request_id, before.request_id.tolist())
        added = self.store.tables[table].loc[lambda rows: rows.request_id.eq(request_id)]
        self.assertEqual(added[["student_id", "status"]].values.tolist(), [["002", "pending"]])
        self.access.reject_transfer(self.context, request_id)
        after = self.store.tables[table]
        self.assertEqual(after.loc[after.request_id.eq(request_id), "status"].tolist(), ["rejected"])
        pd.testing.assert_frame_equal(after.loc[after.request_id.ne(request_id)].reset_index(drop=True), before)
        with self.assertRaises(AccessDenied):
            self.access.reject_transfer(self.context, request_id)
        pd.testing.assert_frame_equal(self.store.tables[table], after)

    def test_transfer_reject_checks_current_scope_and_pending_uniqueness(self):
        table = ClassroomTable.TRANSFERS
        self.store.tables[table] = pd.concat((
            self.store.tables[table], make_frame(TRANSFER_FIELDS, (make_transfer("TR00001", "2"),)),
        ), ignore_index=True)
        before = self.store.tables[table].copy(deep=True)
        for request_id in ("TR00001", "TR00002", "TR99999"):
            with self.subTest(request_id=request_id):
                with self.assertRaises(AccessDenied):
                    self.access.reject_transfer(self.context, request_id)
        pd.testing.assert_frame_equal(self.store.tables[table], before)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_transfer_reject_requires_reject_permission(self):
        table = ClassroomTable.TRANSFERS
        self.allow_operations(Operation.SAVE, Operation.CANCEL, Operation.DELETE)
        before = self.store.tables[table].copy(deep=True)
        with self.assertRaises(AccessDenied):
            self.access.reject_transfer(self.context, "TR00001")
        pd.testing.assert_frame_equal(self.store.tables[table], before)

    def test_submit_accepts_scoped_save_and_rejects_unsupported_workflows_before_replace(self):
        unsupported = (
            (ClassroomTable.MONTHLY_SCHEDULE, "save"),
            (ClassroomTable.MONTHLY_SCHEDULE, "generate"),
            (ClassroomTable.MONTHLY_SCHEDULE, "finalize"),
            (ClassroomTable.SEATS, "auto_assign"),
            (ClassroomTable.SEATS, "save"),
            (ClassroomTable.TRANSFERS, "approve"),
            (ClassroomTable.TRANSFERS, "cancel"),
            (ClassroomTable.TRANSFERS, "restore"),
            (ClassroomTable.TRANSFERS, "import_csv"),
        )
        for table, action in unsupported:
            with self.subTest(table=table, action=action):
                with self.assertRaises(ClassroomUnavailable):
                    self.access.submit(self.context, table, action)
                self.assertEqual(self.store.replace_attempts, 0)

        table = ClassroomTable.ATTENDANCE
        self.access.submit(self.context, table, "save", student_id="002", day=DAY, kind="self")
        self.assertEqual(self.store.replace_attempts, 1)
        after = self.store.tables[table]
        matching = after.student_id.eq("002") & after.date.eq(DAY.isoformat())
        self.assertEqual(after.loc[matching, "kind"].tolist(), ["self"])

    def test_write_fails_closed_if_permissions_change_after_reading_the_latest_rows(self):
        table = ClassroomTable.ATTENDANCE
        before = self.store.tables[table].copy(deep=True)

        def change_revision():
            self.permissions = replace(self.permissions, revision="changed-during-read")

        self.store.after_transaction_read = change_revision
        with self.assertRaises(AccessDenied):
            self.access.save_attendance(self.context, "002", DAY, "lesson")
        pd.testing.assert_frame_equal(self.store.tables[table], before)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_write_requires_a_transaction_adapter_and_preserves_rows_on_failure(self):
        table = ClassroomTable.ATTENDANCE
        before = self.store.tables[table].copy(deep=True)
        read_only = ClassroomAccess(self.auth, self.store.read_table)
        with self.assertRaises(AccessDenied):
            read_only.save_attendance(self.context, "002", DAY, "lesson")
        self.store.fail_on_replace = True
        with self.assertRaises((AccessDenied, OSError)):
            self.access.save_attendance(self.context, "002", DAY, "lesson")
        pd.testing.assert_frame_equal(self.store.tables[table], before)

    def test_logout_after_staging_aborts_the_transaction(self):
        table = ClassroomTable.ATTENDANCE
        before = self.store.tables[table].copy(deep=True)

        def logout():
            self.subject = None

        self.store.after_staging = logout
        with self.assertRaises(AccessDenied):
            self.access.save_attendance(self.context, "002", DAY, "self")
        self.assertEqual(self.store.replace_attempts, 1)
        pd.testing.assert_frame_equal(self.store.tables[table], before)
