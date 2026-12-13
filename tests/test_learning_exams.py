"""Exercise exam operations against isolated synthetic tables."""

from contextlib import contextmanager
from dataclasses import replace

import pandas as pd

from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from kentei_task_order import plan_kentei_task_insertion
from learning_access import LearningAccess, LearningChangeUnavailable, LearningTable
from learning_exams import ExamTask, LearningExams, ScratchResult
from .support import RegressionCase


TASK_COLS = ["grade", "task_id", "task_name", "order", "student_id", "legacy"]
RESULT_COLS = ["student_id", "grade", "result", "score", "pass_date", "memo", "legacy"]
CAPABILITY = Operation.MANAGE_EXAM_TASKS
PERMISSIONS = frozenset({Operation.REGISTER, Operation.CORRECT, Operation.CANCEL, CAPABILITY})
SHARED_TASK = ExamTask("2", "k2_002", "共有課題", "8", "")
OWN_TASK = ExamTask("2", "k2_003", "個別課題A", "8", "002")
OWN_PASS = ScratchResult("002", "2", "pass", "78", "2025/01/12", "旧記録")
OTHER_PASS = ScratchResult("2", "2", "合格", "91", "2025-01-12", "別の生徒")


class MemoryTransaction:
    def __init__(self, tables, read_hook):
        self.tables = tables.copy()
        self.read_hook = read_hook

    def read(self, table):
        self.read_hook(table)
        return self.tables[table].copy(deep=True)

    def replace(self, table, frame):
        self.tables[table] = frame.copy(deep=True)


class LearningExamsTests(RegressionCase):
    def setUp(self):
        super().setUp()
        self.subject = AuthenticatedSubject("teacher-a", "session-a")
        self.account = Account("teacher-a", Role.INSTRUCTOR, True, StudentScope.ALL_STUDENTS)
        self.snapshot = PermissionSnapshot(self.account, {Role.INSTRUCTOR: PERMISSIONS}, "r1")
        self.access = AccessControl(lambda: self.subject, lambda account: self.snapshot)
        self.tables = {
            LearningTable.STUDENTS: pd.DataFrame(
                [("002", "生徒A", "true"), ("2", "生徒B", "true"), ("OLD", "生徒C", "false")],
                columns=("student_id", "display_name", "is_active"),
            ),
            LearningTable.EXAM_TASKS: pd.DataFrame(
                [
                    (*vars(SHARED_TASK).values(), "既存列1"),
                    (*vars(OWN_TASK).values(), "既存列2"),
                    ("2", "k2_004", "個別課題B", "10", "2", "既存列3"),
                    ("3", "k3_001", "別の級", "9", "", "既存列4"),
                ],
                columns=TASK_COLS,
            ),
            LearningTable.EXAM_PROGRESS: pd.DataFrame(
                [("002", "2", "k2_003", "true"), ("2", "2", "k2_004", "true")],
                columns=("student_id", "grade", "task_id", "is_done"),
            ),
            LearningTable.EXAM_RESULTS: pd.DataFrame(
                [(*vars(OWN_PASS).values(), "保存済み"), (*vars(OTHER_PASS).values(), "保存済み")],
                columns=RESULT_COLS,
            ),
            LearningTable.EXAM_TRAINING: pd.DataFrame(
                [("002", "false", "2"), ("2", "true", "2")],
                columns=("student_id", "is_training", "grade"),
            ),
        }
        self.read_hook = lambda table: None
        self.fail_commit = False
        self.learning = LearningAccess(self.access, self.read_table, self.transaction)
        self.exams = LearningExams(self.learning, self.ns["student_is_enrolled_on"])

    @contextmanager
    def transaction(self):
        tx = MemoryTransaction(self.tables, self.read_hook)
        yield tx
        if self.fail_commit:
            raise OSError("合成ストレージの書き込み失敗")
        self.tables = tx.tables

    def read_table(self, table):
        return self.tables[table].copy(deep=True)

    def context(self, *, selected=None, permissions=PERMISSIONS):
        account = self.account
        if selected is not None:
            account = replace(account, student_scope=StudentScope.SELECTED_STUDENTS, student_ids=frozenset(selected))
        self.snapshot = PermissionSnapshot(account, {Role.INSTRUCTOR: permissions}, "test-policy")
        return self.access.current_context()

    def capture(self):
        return {table: frame.copy(deep=True) for table, frame in self.tables.items()}

    def assert_unchanged(self, before, except_tables=()):
        for table, frame in before.items():
            if table not in except_tables:
                pd.testing.assert_frame_equal(self.tables[table], frame)

    def test_add_individual_task_preserves_shared_and_other_owners(self):
        before = self.capture()
        self.exams.add_task(self.context(selected={"002"}), "2", "新規課題", student_id="002")
        tasks = self.tables[LearningTable.EXAM_TASKS]
        pd.testing.assert_frame_equal(tasks.iloc[:-1], before[LearningTable.EXAM_TASKS])
        added = tasks.iloc[-1].to_dict()
        self.assertRegex(added.pop("task_id"), r"^k2_private_[0-9a-f]{32}$")
        self.assertEqual(added, {
            "grade": "2", "task_name": "新規課題", "order": "9", "student_id": "002", "legacy": "",
        })
        self.assert_unchanged(before, (LearningTable.EXAM_TASKS,))

    def test_shared_and_outside_student_task_writes_require_authority(self):
        before = self.capture()
        context = self.context(selected={"002"})
        for owner in ("", "2", "002 "):
            with self.subTest(owner=owner), self.assertRaises(AccessDenied):
                self.exams.add_task(context, "2", "新規課題", student_id=owner)
        with self.assertRaises(AccessDenied):
            self.exams.edit_task(context, SHARED_TASK, replace(SHARED_TASK, task_name="共有変更"))
        with self.assertRaises(AccessDenied):
            self.exams.add_task(context, "2", "ID指定", student_id="002", task_id="k2_004")
        context = self.context(selected={"002"}, permissions=PERMISSIONS - {CAPABILITY})
        with self.assertRaises(AccessDenied):
            self.exams.add_task(context, "2", "新規課題", student_id="002")
        self.assert_unchanged(before)

    def test_insertion_reuses_order_rule_and_keeps_other_grade_and_history(self):
        before = self.capture()
        self.exams.insert_tasks(
            self.context(), "2", 8, "002", "新規1\n新規2\n新規3\n新規4\n新規5",
        )
        tasks = self.tables[LearningTable.EXAM_TASKS]
        self.assertEqual(tasks["order"].tolist(), ["13", "13", "15", "9", "8", "9", "10", "11", "12"])
        self.assertEqual(tasks["task_id"].tolist(), [
            "k2_002", "k2_003", "k2_004", "k3_001", "k2_005", "k2_006", "k2_007", "k2_008", "k2_009",
        ])
        self.assertEqual(tasks["student_id"].tolist(), ["", "002", "2", "", *["002"] * 5])
        self.assertEqual(
            tasks.loc[3].to_dict(),
            before[LearningTable.EXAM_TASKS].loc[3].to_dict(),
        )
        self.assert_unchanged(before, (LearningTable.EXAM_TASKS,))

    def test_pure_insertion_keeps_its_input_unchanged(self):
        before = self.read_table(LearningTable.EXAM_TASKS)
        input_rows = before.copy(deep=True)
        inserted = plan_kentei_task_insertion(input_rows, "2", 8, "002", "1件")
        self.assertEqual(len(inserted), len(before) + 1)
        pd.testing.assert_frame_equal(input_rows, before)

    def test_insertion_requires_all_student_scope_and_both_mutation_permissions(self):
        before = self.capture()
        options = (
            dict(selected={"002", "2"}),
            dict(permissions=PERMISSIONS - {Operation.REGISTER}),
            dict(permissions=PERMISSIONS - {Operation.CORRECT}),
            dict(permissions=PERMISSIONS - {CAPABILITY}),
        )
        for option in options:
            with self.subTest(option=option), self.assertRaises(AccessDenied):
                self.exams.insert_tasks(self.context(**option), "2", 8, "002", "新規課題")
        self.assert_unchanged(before)

    def test_existing_or_orphan_task_keys_cannot_be_reused(self):
        self.tables[LearningTable.EXAM_PROGRESS].loc[2] = ["2", "2", "k2_005", "true"]
        before = self.capture()
        context = self.context()
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.add_task(context, "2", "重複", task_id="k2_003")
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.add_task(context, "2", "旧進捗と競合")
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.insert_tasks(context, "2", 8, "002", "旧進捗と競合")
        self.assert_unchanged(before)

    def test_edit_uses_a_unique_current_row_and_keeps_its_identity_and_progress(self):
        before = self.capture()
        context = self.context(selected={"002"})
        edited = replace(OWN_TASK, task_name="更新後", order="11")
        self.exams.edit_task(context, OWN_TASK, edited)
        tasks = self.tables[LearningTable.EXAM_TASKS]
        self.assertEqual(tasks.loc[1, "task_name"], "更新後")
        self.assertEqual(tasks.loc[1, "order"], "11")
        self.assertEqual(tasks.loc[1, "student_id"], "002")
        self.assertEqual(tasks.loc[1, "legacy"], "既存列2")
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.edit_task(context, OWN_TASK, replace(OWN_TASK, task_name="古いフォーム"))
        for fields in (dict(student_id="2"), dict(grade="3"), dict(task_id="別ID")):
            with self.subTest(fields=fields), self.assertRaises(LearningChangeUnavailable):
                self.exams.edit_task(context, edited, replace(edited, **fields))
        self.assert_unchanged(before, (LearningTable.EXAM_TASKS,))

    def test_result_registration_distinguishes_literal_ids_and_outcomes(self):
        before = self.capture()
        context = self.context(selected={"002"})
        fail = ScratchResult("002", "2", "不合格", "31", "2025-01-12", "同日の別の結果")
        self.exams.register_result(context, fail)
        self.exams.register_result(context, replace(fail, result="合格", pass_date="2025-01-13"))
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.register_result(context, fail)
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.register_result(context, replace(fail, result="合格"))
        with self.assertRaises(AccessDenied):
            self.exams.register_result(context, replace(fail, student_id="2"))
        saved = self.tables[LearningTable.EXAM_RESULTS]
        pd.testing.assert_frame_equal(saved.iloc[:2], before[LearningTable.EXAM_RESULTS])
        self.assertEqual(saved.iloc[2:]["student_id"].tolist(), ["002", "002"])
        self.assertEqual(saved.iloc[2:]["result"].tolist(), ["不合格", "合格"])
        self.assert_unchanged(before, (LearningTable.EXAM_RESULTS,))

    def test_result_registration_refuses_unavailable_eligibility_or_training_change(self):
        before = self.capture()
        context = self.context()
        new_pass = ScratchResult("2", "2", "合格", "90", "2025-01-13", "")
        for denied in (new_pass, replace(new_pass, student_id="OLD", result="不合格")):
            with self.subTest(id=denied.student_id), self.assertRaises(LearningChangeUnavailable):
                self.exams.register_result(context, denied)
        without_enrollment = LearningExams(self.learning)
        with self.assertRaises(LearningChangeUnavailable):
            without_enrollment.register_result(context, replace(new_pass, student_id="002", result="不合格"))
        self.assert_unchanged(before)

    def test_correction_resolves_an_exact_current_attempt_and_preserves_legacy_spelling(self):
        before = self.capture()
        context = self.context(selected={"002"})
        updated = replace(OWN_PASS, score="79")
        self.exams.correct_result(context, OWN_PASS, updated)
        saved = self.tables[LearningTable.EXAM_RESULTS]
        self.assertEqual(saved.loc[0, "score"], "79")
        self.assertEqual(saved.loc[0, "pass_date"], "2025/01/12")
        self.assertEqual(saved.loc[0, "result"], "pass")
        self.assertEqual(saved.loc[0, "legacy"], "保存済み")
        pd.testing.assert_series_equal(saved.loc[1], before[LearningTable.EXAM_RESULTS].loc[1])
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.correct_result(context, OWN_PASS, replace(OWN_PASS, score="83"))
        for fields in (dict(student_id="2"), dict(grade="3")):
            with self.subTest(fields=fields), self.assertRaises(LearningChangeUnavailable):
                self.exams.correct_result(context, updated, replace(updated, **fields))
        self.assert_unchanged(before, (LearningTable.EXAM_RESULTS,))

    def test_duplicate_corrected_attempt_and_cancel_are_rejected_without_history_changes(self):
        current = self.tables[LearningTable.EXAM_RESULTS]
        current.loc[2] = ["002", "2", "不合格", "33", "2025-01-12", "", ""]
        before = self.capture()
        context = self.context()
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.correct_result(context, OWN_PASS, replace(OWN_PASS, result="不合格"))
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.cancel_result(context, OWN_PASS)
        self.assert_unchanged(before)

    def test_identical_old_attempts_cannot_be_disambiguated_by_a_row_number(self):
        results = self.tables[LearningTable.EXAM_RESULTS]
        results.loc[2] = results.loc[0].tolist()
        before = self.capture()
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.correct_result(self.context(), OWN_PASS, replace(OWN_PASS, score="80"))
        self.assert_unchanged(before)

    def test_commit_failure_and_changed_permissions_leave_exam_tables_unchanged(self):
        before = self.capture()
        context = self.context()
        self.fail_commit = True
        with self.assertRaises(LearningChangeUnavailable):
            self.exams.insert_tasks(context, "2", 8, "002", "新規課題")
        self.assert_unchanged(before)
        self.fail_commit = False

        def change_permissions(table):
            if table is LearningTable.EXAM_RESULTS:
                self.snapshot = replace(self.snapshot, revision="revoked")

        self.read_hook = change_permissions
        with self.assertRaises(AccessDenied):
            self.exams.correct_result(context, OWN_PASS, replace(OWN_PASS, score="80"))
        self.assert_unchanged(before)
