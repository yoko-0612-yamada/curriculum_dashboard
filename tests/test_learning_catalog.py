"""Exercise safe curriculum definition changes using explicit synthetic permissions."""

from dataclasses import replace
import unittest

import pandas as pd

from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningAccess, LearningChangeUnavailable, LearningTable
from learning_catalog import LearningCatalog
from .test_classroom_access import SyntheticTables, make_frame


COURSE_FIELDS = ("course_id", "genre_id", "genre_name", "course_name", "course_order", "is_active", "extra")
TASK_FIELDS = ("course_id", "task_id", "task_name", "order", "is_active", "student_id", "extra")
COURSE_HISTORY_FIELDS = ("date", "student_id", "curriculum", "item", "note", "course_id")
PROGRESS_FIELDS = ("student_id", "course_id", "task_id", "is_done", "is_skip", "done_date", "note")
CATALOG_OPERATIONS = frozenset({Operation.MANAGE_CURRICULUM, Operation.REGISTER, Operation.SAVE, Operation.DELETE})


class LearningCatalogTests(unittest.TestCase):
    def setUp(self):
        self.subject = AuthenticatedSubject("staff-a", "session-a")
        self.account = Account("staff-a", Role.INSTRUCTOR, True, StudentScope.ALL_STUDENTS)
        self.snapshot = PermissionSnapshot(self.account, {Role.INSTRUCTOR: CATALOG_OPERATIONS}, "revision-a")
        self.auth = AccessControl(lambda: self.subject, lambda _account_id: self.snapshot)
        self.store = SyntheticTables({
            LearningTable.STUDENTS: make_frame(("student_id", "display_name"), (("002", "A"), ("2", "B"))),
            LearningTable.COURSES: make_frame(COURSE_FIELDS, (
                ("C1", "G", "Genre", "Course", "001", "true", "existing course metadata"),
                ("C2", "G", "Genre", "Second course", "5.0", "true", "other course metadata"),
            )),
            LearningTable.CURRICULUM_TASKS: make_frame(TASK_FIELDS, (
                ("C1", "T", "Shared task", "1", "true", "", "shared metadata"),
                ("C1", "002", "Own task", "3", "true", "002", "own metadata"),
                ("C1", "2", "Outside task", "95", "true", "2", "outside metadata"),
                ("C2", "T2", "Other course task", "101", "true", "", "other metadata"),
            )),
            LearningTable.COURSE_HISTORY: make_frame(COURSE_HISTORY_FIELDS, (
                ("2026-10-01", "2", "LEGACY", "Legacy course", "course_done", ""),
                ("2026-10-02", "002", "G", "Course", "course_skip", "C1"),
            )),
            LearningTable.TASK_PROGRESS: make_frame(PROGRESS_FIELDS, (
                ("002", "C1", "002", "true", "false", "2026-10-02", "task history"),
                ("2", "C1", "2", "true", "false", "2026-10-03", "outside history"),
            )),
        })
        self.learning = LearningAccess(self.auth, self.store.read_table, self.store.transaction)
        self.catalog = LearningCatalog(self.learning)
        self.context = self.auth.current_context()
        self.assertIsNotNone(self.context)

    def allow(self, operations=CATALOG_OPERATIONS, *, scope=StudentScope.ALL_STUDENTS, ids=(), denied=()):
        account = replace(self.account, student_scope=scope, student_ids=frozenset(ids), denied_operations=frozenset(denied))
        self.snapshot = PermissionSnapshot(account, {Role.INSTRUCTOR: frozenset(operations)}, "changed-policy")
        self.context = self.auth.current_context()
        self.assertIsNotNone(self.context)

    def test_shared_course_creation_issues_id_preserves_rows_and_history(self):
        prior = self.store.read_table(LearningTable.COURSES)
        history = self.store.read_table(LearningTable.COURSE_HISTORY)
        course_id = self.catalog.add_course(self.context, genre_id="001", genre_name="Genre", course_name="New course")
        actual = self.store.read_table(LearningTable.COURSES)
        self.assertRegex(course_id, r"^C-[0-9a-f]{32}$")
        self.assertEqual(actual.columns.tolist(), list(COURSE_FIELDS))
        pd.testing.assert_frame_equal(actual.iloc[:-1], prior)
        self.assertEqual(actual.iloc[-1].tolist(), [course_id, "001", "Genre", "New course", "6", "true", ""])
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.COURSE_HISTORY), history)

    def test_course_cannot_claim_existing_or_unresolved_legacy_name(self):
        prior = self.store.read_table(LearningTable.COURSES)
        for genre_id, course_name in (("G", "Course"), ("LEGACY", "Legacy course")):
            with self.subTest(course_name=course_name), self.assertRaises(LearningChangeUnavailable):
                self.catalog.add_course(self.context, genre_id=genre_id, genre_name="Genre", course_name=course_name)
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.COURSES), prior)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_course_edit_changes_display_metadata_without_touching_ids_or_history(self):
        prior = self.store.read_table(LearningTable.COURSES)
        prior_history = self.store.read_table(LearningTable.COURSE_HISTORY)
        self.catalog.edit_course(self.context, "C1", is_active=False, genre_name="Display label")
        expected = prior.copy()
        expected.loc[0, ["genre_name", "is_active"]] = ["Display label", "false"]
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.COURSES), expected)
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.COURSE_HISTORY), prior_history)

    def test_shared_changes_require_explicit_all_scope_capability_and_operation(self):
        cases = (
            (CATALOG_OPERATIONS, StudentScope.SELECTED_STUDENTS, ("002", "2"), ()),
            ({Operation.REGISTER, Operation.SAVE}, StudentScope.ALL_STUDENTS, (), ()),
            ({Operation.MANAGE_CURRICULUM}, StudentScope.ALL_STUDENTS, (), ()),
            (CATALOG_OPERATIONS, StudentScope.ALL_STUDENTS, (), (Operation.MANAGE_CURRICULUM,)),
        )
        for operations, scope, ids, denied in cases:
            with self.subTest(operations=operations, scope=scope, denied=denied):
                self.allow(operations, scope=scope, ids=ids, denied=denied)
                with self.assertRaises(AccessDenied):
                    self.catalog.add_shared_task(self.context, "C1", task_name="New task")
                with self.assertRaises(AccessDenied):
                    self.catalog.edit_course(self.context, "C1", is_active=False)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_shared_task_appends_without_reordering_any_preserved_task(self):
        prior = self.store.read_table(LearningTable.CURRICULUM_TASKS)
        new_id = self.catalog.add_shared_task(self.context, "C1", task_name="New shared task")
        actual = self.store.read_table(LearningTable.CURRICULUM_TASKS)
        self.assertRegex(new_id, r"^T-[0-9a-f]{32}$")
        pd.testing.assert_frame_equal(actual.iloc[:-1], prior)
        self.assertEqual(actual.iloc[-1].tolist(), ["C1", new_id, "New shared task", "96", "true", "", ""])

    def test_personal_task_adds_only_exact_owner_and_ignores_other_student_order(self):
        self.allow({Operation.REGISTER}, scope=StudentScope.SELECTED_STUDENTS, ids=("002",))
        prior = self.store.read_table(LearningTable.CURRICULUM_TASKS)
        new_id = self.catalog.add_student_task(self.context, "002", "C1", task_name="New own task")
        actual = self.store.read_table(LearningTable.CURRICULUM_TASKS)
        pd.testing.assert_frame_equal(actual.iloc[:-1], prior)
        self.assertEqual(actual.iloc[-1].tolist(), ["C1", new_id, "New own task", "4", "true", "002", ""])
        for wrong_owner in ("2", 2, " 002", ""):
            with self.subTest(wrong_owner=wrong_owner), self.assertRaises(AccessDenied):
                self.catalog.add_student_task(self.context, wrong_owner, "C1", task_name="New task")
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.CURRICULUM_TASKS), actual)

    def test_personal_edit_protects_shared_or_other_student_rows_and_history(self):
        self.allow({Operation.SAVE}, scope=StudentScope.SELECTED_STUDENTS, ids=("002",))
        before = self.store.read_table(LearningTable.CURRICULUM_TASKS)
        history = self.store.read_table(LearningTable.TASK_PROGRESS)
        for task_id in ("2", "T", " 002", 2):
            with self.subTest(task_id=task_id), self.assertRaises(AccessDenied):
                self.catalog.edit_student_task(self.context, "002", "C1", task_id, is_active=False)
        self.catalog.edit_student_task(self.context, "002", "C1", "002", is_active=False)
        expected = before.copy()
        expected.loc[1, "is_active"] = "false"
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.CURRICULUM_TASKS), expected)
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.TASK_PROGRESS), history)

    def test_shared_edit_cannot_update_a_personal_task(self):
        before = self.store.read_table(LearningTable.CURRICULUM_TASKS)
        with self.assertRaises(AccessDenied):
            self.catalog.edit_shared_task(self.context, "C1", "002", is_active=False)
        self.catalog.edit_shared_task(self.context, "C1", "T", is_active=False)
        expected = before.copy()
        expected.loc[0, "is_active"] = "false"
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.CURRICULUM_TASKS), expected)

    def test_unsafe_moves_renames_order_changes_and_deletions_are_refused(self):
        actions = (
            lambda: self.catalog.edit_course(self.context, "C1", course_name="Renamed"),
            lambda: self.catalog.edit_course(self.context, "C1", genre_id="Different-G"),
            lambda: self.catalog.edit_course(self.context, "C1", course_order="100"),
            lambda: self.catalog.edit_shared_task(self.context, "C1", "T", is_active=True, task_name="Renamed"),
            lambda: self.catalog.edit_shared_task(self.context, "C1", "T", is_active=True, order="4"),
            lambda: self.catalog.edit_student_task(self.context, "002", "C1", "002", is_active=True, new_course_id="C2"),
            lambda: self.catalog.edit_student_task(self.context, "002", "C1", "002", is_active=True, new_student_id="2"),
            lambda: self.catalog.delete_course(self.context, "C1"),
            lambda: self.catalog.delete_shared_task(self.context, "C1", "T"),
            lambda: self.catalog.delete_student_task(self.context, "002", "C1", "002"),
        )
        for number, change in enumerate(actions):
            with self.subTest(change=number), self.assertRaises(LearningChangeUnavailable):
                change()
        self.assertEqual(self.store.replace_attempts, 0)

    def test_stale_session_and_permission_change_during_staging_are_refused(self):
        before = self.store.read_table(LearningTable.CURRICULUM_TASKS)
        self.subject = replace(self.subject, session_generation="session-b")
        with self.assertRaises(AccessDenied):
            self.catalog.edit_shared_task(self.context, "C1", "T", is_active=False)
        self.context = self.auth.current_context()
        self.store.after_staging = lambda: self.allow({Operation.REGISTER})
        with self.assertRaises(AccessDenied):
            self.catalog.edit_shared_task(self.context, "C1", "T", is_active=False)
        self.assertEqual(self.store.replace_attempts, 1)
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.CURRICULUM_TASKS), before)

    def test_missing_history_cannot_be_treated_as_no_legacy_course(self):
        before = self.store.read_table(LearningTable.COURSES)
        del self.store.tables[LearningTable.COURSE_HISTORY]
        with self.assertRaises(AccessDenied):
            self.catalog.add_course(self.context, genre_id="G", genre_name="Genre", course_name="New course")
        self.assertEqual(self.store.replace_attempts, 0)
        pd.testing.assert_frame_equal(self.store.read_table(LearningTable.COURSES), before)
