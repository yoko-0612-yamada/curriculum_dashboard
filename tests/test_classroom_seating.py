"""Verify the classroom seat boundary with synthetic rows and the existing planner."""

from contextlib import contextmanager
from dataclasses import replace

import pandas as pd

from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from classroom_access import ClassroomTable
from classroom_seating import ClassroomSeating, SeatAssignment, SeatPlanInputs
from .support import RegressionCase


DAY = "2026-10-24"
OTHER_DAY = "2026-10-23"
STUDENT_NAMES = {"002": "生徒A", "2": "生徒B", "007": "生徒C"}
SEAT_COLUMNS = ("date", "slot", "seat_no", "student_id", "note")
REQUIRED_PERMISSIONS = frozenset({Operation.LIST, Operation.AUTO_ASSIGN, Operation.SAVE})


class MemoryTransaction:
    def __init__(self, tables):
        self.tables = tables.copy()

    def read(self, table):
        return self.tables[table].copy(deep=True)

    def replace(self, table, rows):
        self.tables[table] = rows.copy(deep=True)


class ClassroomSeatingTests(RegressionCase):
    def setUp(self):
        super().setUp()
        self.subject = AuthenticatedSubject("staff-a", "session-a")
        self.account = Account("staff-a", Role.INSTRUCTOR, True, StudentScope.ALL_STUDENTS)
        self.snapshot = PermissionSnapshot(
            self.account, {Role.INSTRUCTOR: REQUIRED_PERMISSIONS}, "revision-a",
        )
        self.access = AccessControl(lambda: self.subject, lambda account_id: self.snapshot)
        self.tables = {
            ClassroomTable.SEATS: pd.DataFrame(
                [
                    (DAY, "1", "3", "007", "保存済みの席メモ"),
                    (DAY, "1", "4", "__RESERVED__", "保存済みの予約"),
                    (OTHER_DAY, "1", "1", "002", "別日の席メモ"),
                ],
                columns=SEAT_COLUMNS,
            ),
            ClassroomTable.DEFAULT_SEATS: pd.DataFrame(
                [("002", "1", ""), ("2", "2", ""), ("007", "3", "")],
                columns=("student_id", "default_seat_no", "note"),
            ),
        }
        self.seating = ClassroomSeating(
            self.access, self.transaction, self.load_plan_inputs,
            self.ns["build_default_seat_auto_plan"],
        )

    @contextmanager
    def transaction(self):
        tx = MemoryTransaction(self.tables)
        yield tx
        self.tables = tx.tables

    def load_plan_inputs(self, transaction, day):
        self.assertEqual(day, DAY)
        rows = tuple({"student_id": sid, "コマ": "1", "状態": ""} for sid in STUDENT_NAMES)
        return SeatPlanInputs(rows, frozenset(), STUDENT_NAMES)

    def open_day(self):
        return self.seating.open_day(self.access.current_context(), DAY)

    def committed_rows(self):
        return {
            SeatAssignment(*row)
            for row in self.tables[ClassroomTable.SEATS][list(SEAT_COLUMNS)].itertuples(index=False, name=None)
        }

    def set_permissions(self, permissions, revision):
        self.snapshot = replace(self.snapshot, policy={Role.INSTRUCTOR: permissions}, revision=revision)

    def test_default_seats_auto_assign_manual_change_then_save(self):
        before = self.committed_rows()
        defaults_before = self.tables[ClassroomTable.DEFAULT_SEATS].copy(deep=True)
        draft = self.seating.auto_assign(self.open_day())
        self.assertIn(SeatAssignment(DAY, "1", "1", "002", "基本席から自動配置"), draft.assignments)
        self.assertIn(SeatAssignment(DAY, "1", "2", "2", "基本席から自動配置"), draft.assignments)

        draft = self.seating.change(draft, "1", "5", "002")
        self.assertEqual(self.committed_rows(), before)
        self.seating.save(draft)

        self.assertEqual(
            self.committed_rows(),
            before | {
                SeatAssignment(DAY, "1", "2", "2", "基本席から自動配置"),
                SeatAssignment(DAY, "1", "5", "002", "基本席から自動配置"),
            },
        )
        pd.testing.assert_frame_equal(self.tables[ClassroomTable.DEFAULT_SEATS], defaults_before)

    def test_direct_registration_and_removal_without_auto_assignment(self):
        before = self.committed_rows()
        self.seating.save(self.seating.change(self.open_day(), "1", "1", "2"))
        assigned = SeatAssignment(DAY, "1", "1", "2")
        self.assertEqual(self.committed_rows(), before | {assigned})

        self.seating.save(self.seating.change(self.open_day(), "1", "1", ""))
        self.assertEqual(self.committed_rows(), before)

    def test_moving_existing_student_preserves_the_saved_note(self):
        before = self.committed_rows()
        self.seating.save(self.seating.change(self.open_day(), "1", "5", "007"))
        old = SeatAssignment(DAY, "1", "3", "007", "保存済みの席メモ")
        new = replace(old, seat_no="5")
        self.assertEqual(self.committed_rows(), (before - {old}) | {new})

    def test_reserved_cells_and_another_students_cell_are_protected(self):
        before = self.committed_rows()
        draft = self.open_day()
        for seat_no, student_id in (("4", "002"), ("4", ""), ("1", "__RESERVED__"), ("3", "2")):
            with self.subTest(seat_no=seat_no, student_id=student_id), self.assertRaises(AccessDenied):
                self.seating.change(draft, "1", seat_no, student_id)
        self.assertEqual(self.committed_rows(), before)

    def test_unknown_or_nonliteral_student_ids_are_rejected(self):
        before = self.committed_rows()
        draft = self.open_day()
        for student_id in ("999", " 002", 2, None):
            with self.subTest(student_id=student_id), self.assertRaises(AccessDenied):
                self.seating.change(draft, "1", "1", student_id)
        self.assertEqual(self.committed_rows(), before)

    def test_selected_scope_cannot_open_the_shared_day_even_if_it_covers_the_roster(self):
        account = replace(
            self.account, student_scope=StudentScope.SELECTED_STUDENTS,
            student_ids=frozenset(STUDENT_NAMES),
        )
        self.snapshot = replace(self.snapshot, account=account, revision="selected")
        before = self.committed_rows()
        with self.assertRaises(AccessDenied):
            self.open_day()
        self.assertEqual(self.committed_rows(), before)

    def test_list_auto_assignment_and_save_require_their_own_permissions(self):
        before = self.committed_rows()
        self.set_permissions(frozenset({Operation.AUTO_ASSIGN, Operation.SAVE}), "no-list")
        with self.assertRaises(AccessDenied):
            self.open_day()

        self.set_permissions(frozenset({Operation.LIST}), "list-only")
        draft = self.open_day()
        with self.assertRaises(AccessDenied):
            self.seating.auto_assign(draft)
        with self.assertRaises(AccessDenied):
            self.seating.change(draft, "1", "1", "002")
        with self.assertRaises(AccessDenied):
            self.seating.save(draft)
        self.assertEqual(self.committed_rows(), before)

    def test_draft_cannot_be_saved_after_relogin_or_permission_revision(self):
        before = self.committed_rows()
        subject = self.subject
        snapshot = self.snapshot
        for change in ("relogin", "permissions"):
            with self.subTest(change=change):
                self.subject, self.snapshot = subject, snapshot
                draft = self.seating.change(self.open_day(), "1", "1", "002")
                if change == "relogin":
                    self.subject = replace(subject, session_generation="session-b")
                else:
                    self.snapshot = replace(snapshot, revision="revision-b")
                with self.assertRaises(AccessDenied):
                    self.seating.save(draft)
                self.assertEqual(self.committed_rows(), before)

    def test_a_saved_seat_changed_since_opening_cannot_be_overwritten(self):
        draft = self.seating.change(self.open_day(), "1", "1", "002")
        latest = self.tables[ClassroomTable.SEATS].copy(deep=True)
        latest.loc[len(latest)] = [DAY, "1", "1", "2", "別の保存で追加したメモ"]
        self.tables[ClassroomTable.SEATS] = latest
        before = self.committed_rows()

        with self.assertRaises(AccessDenied):
            self.seating.save(draft)
        self.assertEqual(self.committed_rows(), before)
