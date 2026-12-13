"""Synthetic tests for scoped learning changes and their explicit exclusions."""

from contextlib import contextmanager
from dataclasses import replace
import unittest

import pandas as pd

from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningAccess, LearningChangeUnavailable, LearningTable
from learning_records import LearningRecords, TaskStatusChange


_PROGRESS = LearningTable.TASK_PROGRESS
_HISTORY = LearningTable.COURSE_HISTORY
_SUB = LearningTable.SUB_ASSIGNMENTS


def frame(columns, *rows):
    return pd.DataFrame.from_records(rows, columns=columns)


def progress(student_id, task_id, status, *, note="", extra=""):
    completed = status == "done"
    return (
        student_id, "C01", task_id, "true" if completed else "false",
        "true" if status == "skip" else "false", "2030-04-03" if completed else "",
        "2030-04-05 08:00:00" if completed else "", note, extra,
    )


class SyntheticTransaction:
    def __init__(self, store):
        self.store = store
        self.staged = {}

    def read(self, table):
        return self.store.read(table)

    def replace(self, table, rows):
        self.staged[table] = rows.copy(deep=True)
        self.store.stage_calls.append(table)
        if self.store.after_stage is not None:
            self.store.after_stage()


class SyntheticStore:
    def __init__(self, tables):
        self.tables = tables
        self.stage_calls = []
        self.after_stage = None

    def read(self, table):
        return self.tables[table].copy(deep=True)

    @contextmanager
    def transaction(self):
        transaction = SyntheticTransaction(self)
        yield transaction
        self.tables.update(transaction.staged)


class LearningRecordTests(unittest.TestCase):
    def setUp(self):
        self.store = SyntheticStore({
            LearningTable.STUDENTS: frame(("student_id", "display_name"), ("002", "A"), ("2", "B"), ("NA", "C")),
            LearningTable.COURSES: frame(
                ("course_id", "genre_id", "course_name", "is_active"),
                ("C01", "G1", "Course One", "true"), ("C02", "G2", "Course Two", "true"),
            ),
            LearningTable.CURRICULUM_TASKS: frame(
                ("course_id", "task_id", "task_name", "order", "student_id", "is_active"),
                ("C01", "T1", "Shared One", "1", "", "true"),
                ("C01", "T2", "Learner Two", "2", "2", "true"),
                ("C01", "T3", "Hidden", "3", "", "false"),
                ("C01", "T4", "Learner Zero", "4", "002", "true"),
                ("C01", "T5", "Shared Two", "5", "", ""),
            ),
            _PROGRESS: frame(
                ("student_id", "course_id", "task_id", "is_done", "is_skip", "done_date", "recorded_at", "note", "extra"),
                progress("2", "T1", "skip", note="Outside progress", extra="outside extra"),
                progress("002", "T1", "done", note="Original completion", extra="done extra"),
                progress("002", "T3", "skip", note="Hidden history"),
                progress("002", "T4", "skip", note="Current record", extra="current extra"),
            ),
            _HISTORY: frame(
                ("date", "student_id", "curriculum", "item", "status", "note", "course_id", "extra"),
                ("2030-04-03", "2", "G1", "Course One", "done", "course_done", "C01", "outside"),
                ("2030-04-04", "002", "G2", "Course Two old name", "skip", "course_skip", "C02", "current"),
                ("2030-04-05", "002", "G2", "Individual task", "done", "ordinary note", "C02", "keep"),
            ),
            LearningTable.SUB_CURRICULA: frame(
                ("sub_id", "sub_name", "main_course_id", "is_active"),
                ("S1", "Unlinked", "", "true"), ("S2", "Linked", "C01", "true"),
            ),
            LearningTable.SUB_ITEMS: frame(
                ("sub_id", "item_id", "item_name", "order", "is_active"),
                ("S1", "I1", "First", "1", "true"), ("S1", "I2", "Second", "2", "true"),
                ("S2", "I3", "Linked first", "1", "true"),
            ),
            _SUB: frame(
                ("student_id", "sub_id", "current_item_id", "is_active", "updated_at", "note"),
                ("2", "S1", "I2", "true", "2030-04-03 08:00:00", "Keep"),
                ("002", "S1", "I1", "true", "2030-04-04 08:00:00", "Keep current"),
            ),
        })
        self.subject = AuthenticatedSubject("test-instructor", "test-session")
        policy = {Role.INSTRUCTOR: frozenset(Operation)}
        self.account = Account(
            "test-instructor", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002", "NA"}),
        )
        self.permissions = PermissionSnapshot(self.account, policy, "test-revision")
        self.access = AccessControl(lambda: self.subject, lambda _account_id: self.permissions)
        self.records = LearningRecords(LearningAccess(self.access, self.store.read, self.store.transaction))
        self.context = self.access.current_context()
        self.assertIsNotNone(self.context)

    def save_tasks(self, *changes, operation=Operation.REGISTER):
        return self.records.save_task_status(self.context, changes, operation=operation)

    def test_register_shared_tasks_preserves_other_history_and_is_idempotent(self):
        before = self.store.read(_PROGRESS)
        changes = (TaskStatusChange("NA", "C01", "T1", "done"), TaskStatusChange("002", "C01", "T5", "skip"))
        self.save_tasks(*changes)
        after = self.store.read(_PROGRESS)
        pd.testing.assert_frame_equal(after.iloc[:len(before)], before)
        appended = after.iloc[len(before):]
        self.assertEqual(appended["student_id"].tolist(), ["NA", "002"])
        self.assertEqual(appended["is_done"].tolist(), ["true", "false"])
        self.assertEqual(appended["is_skip"].tolist(), ["false", "true"])
        self.assertRegex(appended.iloc[0]["done_date"], r"^\d{4}-\d\d-\d\d$")
        self.save_tasks(*changes)
        self.assertEqual(self.store.stage_calls, [_PROGRESS])
        pd.testing.assert_frame_equal(self.store.read(_PROGRESS), after)

    def test_corrects_personal_task_of_exact_owner_and_preserves_unrelated_records(self):
        before = self.store.read(_PROGRESS)
        self.save_tasks(TaskStatusChange("002", "C01", "T4", "done"), operation=Operation.CORRECT)
        after = self.store.read(_PROGRESS)
        pd.testing.assert_frame_equal(after.iloc[:3], before.iloc[:3])
        updated = after.iloc[-1]
        self.assertEqual((updated["is_done"], updated["is_skip"]), ("true", "false"))
        self.assertEqual((updated["note"], updated["extra"]), ("Current record", "current extra"))

    def test_rejects_batch_with_outside_learner_or_non_owned_task_without_partial_change(self):
        before = self.store.read(_PROGRESS)
        good = TaskStatusChange("NA", "C01", "T5", "done")
        failures = (TaskStatusChange("2", "C01", "T1", "done"), TaskStatusChange("002", "C01", "T2", "skip"))
        for failure in failures:
            with self.subTest(failure=failure):
                with self.assertRaises(AccessDenied):
                    self.save_tasks(good, failure)
                self.assertEqual(self.store.stage_calls, [])
                pd.testing.assert_frame_equal(self.store.read(_PROGRESS), before)

    def test_refuses_removed_completion_dates_and_historical_rows_of_inactive_tasks(self):
        before = self.store.read(_PROGRESS)
        with self.assertRaises(LearningChangeUnavailable):
            self.save_tasks(TaskStatusChange("002", "C01", "T1", "not_started"), operation=Operation.CORRECT)
        with self.assertRaises(AccessDenied):
            self.save_tasks(TaskStatusChange("002", "C01", "T3", "done"), operation=Operation.CORRECT)
        with self.assertRaises(LearningChangeUnavailable):
            self.records.submit(self.context, _PROGRESS, "correct_date")
        self.assertEqual(self.store.stage_calls, [])
        pd.testing.assert_frame_equal(self.store.read(_PROGRESS), before)

    def test_learning_history_legacy_columns_are_refused_without_rewriting(self):
        self.store.tables[_PROGRESS] = self.store.tables[_PROGRESS].drop(columns=["recorded_at"])
        before = self.store.read(_PROGRESS)
        with self.assertRaises(AccessDenied):
            self.save_tasks(TaskStatusChange("NA", "C01", "T5", "done"))
        pd.testing.assert_frame_equal(self.store.read(_PROGRESS), before)

    def test_saves_course_completion_and_skip_as_distinct_records_without_task_changes(self):
        initial = self.store.read(_HISTORY)
        tasks = self.store.read(_PROGRESS)
        self.records.save_course_status(self.context, "002", "C01", "done")
        self.records.save_course_status(self.context, "NA", "C01", "skip")
        after = self.store.read(_HISTORY)
        pd.testing.assert_frame_equal(after.iloc[:len(initial)], initial)
        self.assertEqual(after.iloc[-2:][["student_id", "status", "note"]].values.tolist(), [
            ["002", "done", "course_done"], ["NA", "skip", "course_skip"],
        ])
        self.records.save_course_status(self.context, "NA", "C01", "skip")
        self.assertEqual(self.store.stage_calls, [_HISTORY, _HISTORY])
        pd.testing.assert_frame_equal(self.store.read(_PROGRESS), tasks)

    def test_cancel_skip_preserves_ordinary_history_and_checks_explicit_course_id(self):
        before = self.store.read(_HISTORY)
        self.records.cancel_course_skip(self.context, "002", "C02")
        expected = before.drop(index=1).reset_index(drop=True)
        pd.testing.assert_frame_equal(self.store.read(_HISTORY), expected)
        self.records.cancel_course_skip(self.context, "002", "C02")
        self.assertEqual(self.store.stage_calls, [_HISTORY])

    def test_rejects_course_status_conflict_and_unresolved_legacy_label(self):
        with self.assertRaises(LearningChangeUnavailable):
            self.records.save_course_status(self.context, "002", "C02", "done")
        self.store.tables[_HISTORY].loc[1, "course_id"] = ""
        before = self.store.read(_HISTORY)
        with self.assertRaises(LearningChangeUnavailable):
            self.records.save_course_status(self.context, "002", "C02", "done")
        with self.assertRaises(LearningChangeUnavailable):
            self.records.cancel_course_skip(self.context, "002", "C02")
        pd.testing.assert_frame_equal(self.store.read(_HISTORY), before)
        self.assertEqual(self.store.stage_calls, [])

    def test_course_skip_requires_its_distinct_operation(self):
        self.permissions = replace(self.permissions, policy={Role.INSTRUCTOR: frozenset({Operation.REGISTER})})
        with self.assertRaises(AccessDenied):
            self.records.save_course_status(self.context, "NA", "C01", "skip")
        self.assertEqual(self.store.stage_calls, [])

    def test_sub_task_assignment_and_activation_change_are_local_to_the_target(self):
        before = self.store.read(_SUB)
        self.records.assign_sub_task(self.context, "NA", "S1", "I2", is_active=True, operation=Operation.REGISTER)
        self.records.assign_sub_task(self.context, "002", "S1", "I1", is_active=False, operation=Operation.CORRECT)
        after = self.store.read(_SUB)
        pd.testing.assert_frame_equal(after.iloc[:1], before.iloc[:1])
        self.assertEqual(after.iloc[1][["current_item_id", "is_active", "note"]].tolist(), ["I1", "false", "Keep current"])
        self.assertEqual(after.iloc[2][["student_id", "current_item_id", "is_active"]].tolist(), ["NA", "I2", "true"])
        self.assertEqual(self.store.stage_calls, [_SUB, _SUB])

    def test_refuses_sub_progression_linked_activation_and_unavailable_workflows(self):
        before = self.store.read(_SUB)
        with self.assertRaises(LearningChangeUnavailable):
            self.records.assign_sub_task(self.context, "002", "S1", "I2", is_active=True, operation=Operation.CORRECT)
        with self.assertRaises(LearningChangeUnavailable):
            self.records.assign_sub_task(self.context, "NA", "S2", "I3", is_active=True, operation=Operation.REGISTER)
        for table, action in (
            (_SUB, "complete"), (_SUB, "advance"), (_SUB, "sync_daily"),
            (LearningTable.SUB_HISTORY, "undo"), (_HISTORY, "cancel_done"),
        ):
            with self.subTest(table=table, action=action):
                with self.assertRaises(LearningChangeUnavailable):
                    self.records.submit(self.context, table, action)
        pd.testing.assert_frame_equal(self.store.read(_SUB), before)
        self.assertEqual(self.store.stage_calls, [])

    def test_revocation_after_staging_does_not_commit(self):
        before = self.store.read(_PROGRESS)

        def revoke():
            self.permissions = replace(self.permissions, revision="new-revision")

        self.store.after_stage = revoke
        with self.assertRaises(AccessDenied):
            self.save_tasks(TaskStatusChange("NA", "C01", "T5", "done"))
        self.assertEqual(self.store.stage_calls, [_PROGRESS])
        pd.testing.assert_frame_equal(self.store.read(_PROGRESS), before)
