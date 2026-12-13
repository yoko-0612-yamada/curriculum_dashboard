"""Synthetic read and transaction checks shared by the learning workflows."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

import pandas as pd

from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningAccess, LearningChangeUnavailable, LearningTable
from .test_classroom_access import SyntheticTables


def frame(columns, *rows):
    return pd.DataFrame.from_records(rows, columns=columns)


class LearningAccessTests(TestCase):
    def setUp(self):
        self.subject = AuthenticatedSubject("synthetic-account", "synthetic-session")
        self.account = Account(
            "synthetic-account", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002", "NA"}),
        )
        self.permissions = PermissionSnapshot(
            self.account, {Role.INSTRUCTOR: frozenset(Operation)}, "scope-a",
        )
        self.auth = AccessControl(lambda: self.subject, lambda _account: self.permissions)
        self.store = SyntheticTables({
            LearningTable.STUDENTS: frame(("student_id", "display_name"), ("002", "Allowed"), ("2", "Outside"), ("NA", "NA")),
            LearningTable.COURSES: frame(
                ("course_id", "genre_id", "genre_name", "course_name", "course_order", "is_active", "note"),
                ("01", "G", "Shared", "Course", "1", "", "Omit this note"),
            ),
            LearningTable.CURRICULUM_TASKS: frame(
                ("course_id", "task_id", "task_name", "order", "is_active", "student_id", "note"),
                ("01", "001", "Shared", "1", "", "", "outside memo"),
                ("01", "002", "Owned", "2", "", "002", ""),
                ("01", "2", "Other student", "2", "", "2", ""),
                ("01", "03", "Literal NA", "3", "", "NA", ""),
            ),
            LearningTable.COURSE_HISTORY: frame(
                ("date", "student_id", "curriculum", "item", "status", "note"),
                ("2000-01-01", "002", "G", "Course", "done", "course_done"),
                ("2000-01-01", "002", "G", "Private text in individual log", "done", "free memo"),
                ("2000-01-01", "2", "G", "Outside course", "skip", "course_skip"),
            ),
        })
        self.reader = Mock(side_effect=self.store.read_table)
        self.access = LearningAccess(self.auth, self.reader, self.store.transaction)
        self.context = self.auth.current_context()

    def scope(self, scope, operations, ids=frozenset()):
        account = replace(self.account, student_scope=scope, student_ids=ids)
        self.permissions = PermissionSnapshot(account, {Role.INSTRUCTOR: frozenset(operations)}, "scope-b")
        self.context = self.auth.current_context()

    def test_mixed_catalog_projects_shared_and_in_scope_rows_before_search_and_count(self):
        table = LearningTable.CURRICULUM_TASKS
        rows = self.access.list_rows(self.context, table)
        self.assertEqual(rows["student_id"].tolist(), ["", "002", "NA"])
        self.assertNotIn("note", rows.columns)
        self.assertTrue(self.access.search_rows(self.context, table, "Other student").empty)
        self.assertEqual(self.access.search_rows(self.context, table, "literal na")["task_id"].tolist(), ["03"])
        self.assertEqual(self.access.count_rows(self.context, table), 3)
        self.assertEqual(self.access.read_student(self.context, table, "002")["task_id"].tolist(), ["001", "002"])

    def test_requested_read_batch_cannot_include_an_outside_or_nonliteral_id(self):
        table = LearningTable.CURRICULUM_TASKS
        for ids in (("002", "2"), ("002", 2), ("002", " 002"), ()):
            with self.subTest(ids=ids), self.assertRaises(AccessDenied):
                self.access.read_students(self.context, table, ids)
        self.reader.assert_not_called()

    def test_empty_selected_scope_does_not_publish_catalogs(self):
        self.scope(StudentScope.SELECTED_STUDENTS, {Operation.LIST})
        self.assertTrue(self.access.list_rows(self.context, LearningTable.COURSES).empty)
        self.assertTrue(self.access.list_rows(self.context, LearningTable.CURRICULUM_TASKS).empty)

    def test_list_read_and_aggregate_require_distinct_permissions(self):
        self.scope(StudentScope.SELECTED_STUDENTS, {Operation.AGGREGATE}, frozenset({"002"}))
        table = LearningTable.CURRICULUM_TASKS
        self.assertEqual(self.access.count_rows(self.context, table), 2)
        with self.assertRaises(AccessDenied):
            self.access.search_rows(self.context, table, "Owned")
        with self.assertRaises(AccessDenied):
            self.access.read_student(self.context, table, "002")

    def test_legacy_course_history_keeps_blank_id_and_excludes_other_log_entries(self):
        rows = self.access.list_rows(self.context, LearningTable.COURSE_HISTORY)
        self.assertEqual(rows[["student_id", "course_id", "item", "status"]].values.tolist(), [
            ["002", "", "Course", "done"],
        ])
        self.assertNotIn("note", rows.columns)

    def test_projection_drops_source_categorical_values_indexes_and_attrs(self):
        table = LearningTable.CURRICULUM_TASKS
        values = self.store.tables[table]
        values.index = [101, 103, 105, 107]
        values["task_name"] = pd.Categorical(values["task_name"])
        values.attrs["outside"] = "information unavailable in the authorized projection"
        projected = self.access.list_rows(self.context, table)
        self.assertNotIsInstance(projected["task_name"].dtype, pd.CategoricalDtype)
        self.assertEqual(projected.index.tolist(), [0, 1, 2])
        self.assertEqual(projected.attrs, {})
        self.assertNotIn("Other student", projected["task_name"].tolist())

    def test_bad_reader_yields_generic_failure_and_does_not_coerce_ids(self):
        table = LearningTable.CURRICULUM_TASKS
        values = self.store.tables[table]
        values["student_id"] = values["student_id"].astype(object)
        values.loc[1, "student_id"] = 2
        with self.assertRaises(LearningChangeUnavailable):
            self.access.list_rows(self.context, table)
        self.reader.side_effect = OSError("raw private path")
        with self.assertRaises(LearningChangeUnavailable) as failure:
            self.access.list_rows(self.context, table)
        self.assertNotIn("raw private path", str(failure.exception))

    def test_results_are_withheld_if_permissions_change_inside_reader(self):
        def read(table):
            self.permissions = replace(self.permissions, revision="scope-new")
            return self.store.read_table(table)

        self.reader.side_effect = read
        with self.assertRaises(AccessDenied):
            self.access.search_rows(self.context, LearningTable.CURRICULUM_TASKS, "Owned")

    def test_out_of_scope_write_batch_is_rejected_before_opening_transaction(self):
        transaction = Mock(side_effect=self.store.transaction)
        service = LearningAccess(self.auth, self.reader, transaction)
        plan = Mock()
        with self.assertRaises(AccessDenied):
            service.write_students(self.context, Operation.CORRECT, ("002", "2"), plan)
        plan.assert_not_called()
        transaction.assert_not_called()

    def test_personal_write_cannot_change_an_untargeted_or_shared_catalog_row(self):
        table = LearningTable.CURRICULUM_TASKS
        before = self.store.read_table(table)
        for sid in ("", "2", "NA"):
            def plan(reader):
                self.assertFalse(hasattr(reader, "replace"))
                updated = reader.read(table)
                updated.loc[updated["student_id"].eq(sid), "task_name"] = "Unexpected change"
                return table, updated

            with self.subTest(sid=sid), self.assertRaises(LearningChangeUnavailable):
                self.access.write_students(self.context, Operation.CORRECT, ("002",), plan)
        pd.testing.assert_frame_equal(self.store.read_table(table), before)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_shared_write_requires_all_scope_catalog_permission_and_both_operations(self):
        plan = Mock(return_value=None)
        for scope, rights, ids in (
            (StudentScope.SELECTED_STUDENTS, frozenset(Operation), frozenset({"002", "2", "NA"})),
            (StudentScope.ALL_STUDENTS, {Operation.REGISTER, Operation.CORRECT}, frozenset()),
            (StudentScope.ALL_STUDENTS, {Operation.MANAGE_EXAM_TASKS, Operation.REGISTER}, frozenset()),
        ):
            self.scope(scope, rights, ids)
            with self.subTest(scope=scope, rights=rights), self.assertRaises(AccessDenied):
                self.access.write_shared(
                    self.context, Operation.MANAGE_EXAM_TASKS, Operation.REGISTER, plan, also_require=Operation.CORRECT,
                )
        plan.assert_not_called()

    def test_personal_exam_task_write_cannot_omit_its_catalog_permission(self):
        plan = Mock(return_value=(LearningTable.EXAM_TASKS, pd.DataFrame()))
        with self.assertRaises(AccessDenied):
            self.access.write_students(self.context, Operation.REGISTER, ("002",), plan)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_logout_after_staging_aborts_personal_write(self):
        table = LearningTable.CURRICULUM_TASKS
        before = self.store.read_table(table)

        def plan(reader):
            updated = reader.read(table)
            updated.loc[updated["student_id"].eq("002"), "task_name"] = "Updated"
            return table, updated

        def logout():
            self.subject = None

        self.store.after_staging = logout
        with self.assertRaises(AccessDenied):
            self.access.write_students(self.context, Operation.CORRECT, ("002",), plan)
        self.assertEqual(self.store.replace_attempts, 1)
        pd.testing.assert_frame_equal(self.store.read_table(table), before)
