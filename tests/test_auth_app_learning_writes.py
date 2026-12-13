"""Exercise scoped learning writes through the isolated dashboard entry."""

from dataclasses import replace
import unittest

import pandas as pd

from auth_permissions import Operation, Role, StudentScope
from classroom_access import ClassroomTable
from learning_access import LearningTable
from .test_auth_app_isolation import IsolatedDashboardFixture


class IsolatedLearningWriteTests(IsolatedDashboardFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.configure_tables({
            ClassroomTable.STUDENTS: self.tables[ClassroomTable.STUDENTS].assign(
                join_date=["2025-01-01", "2025-01-01"], leave_date=["", ""], is_active=["true", "true"],
            ),
            LearningTable.COURSES: pd.DataFrame(
                [("C1", "G1", "架空分野", "架空コース", "1", "true")],
                columns=("course_id", "genre_id", "genre_name", "course_name", "course_order", "is_active"),
            ),
            LearningTable.CURRICULUM_TASKS: pd.DataFrame(
                [
                    ("C1", "T-shared", "共有課題", "1", "true", ""),
                    ("C1", "T-outside", "個別の非公開課題", "2", "true", "2"),
                ],
                columns=("course_id", "task_id", "task_name", "order", "is_active", "student_id"),
            ),
            LearningTable.TASK_PROGRESS: pd.DataFrame(
                [("2", "C1", "T-outside", "true", "false", "2025-01-05", "2025-01-05 12:00:00", "保持する合成値")],
                columns=("student_id", "course_id", "task_id", "is_done", "is_skip", "done_date", "recorded_at", "note"),
            ),
            LearningTable.COURSE_HISTORY: pd.DataFrame(
                [("2025-01-06", "2", "C1", "G1", "架空コース", "done", "course_done")],
                columns=("date", "student_id", "course_id", "curriculum", "item", "status", "note"),
            ),
            LearningTable.EXAM_TASKS: pd.DataFrame(
                [
                    ("2", "k2_001", "共有1", "1", ""),
                    ("2", "k2_002", "個別002", "2", "002"),
                    ("2", "k2_003", "個別2", "3", "2"),
                    ("2", "k2_004", "共有4", "4", ""),
                    ("3", "k3_001", "別の級", "4", ""),
                ],
                columns=("grade", "task_id", "task_name", "order", "student_id"),
            ),
            LearningTable.EXAM_PROGRESS: pd.DataFrame(
                [("2", "2", "k2_003", "true", "false", "2025-01-08")],
                columns=("student_id", "grade", "task_id", "is_done", "is_skip", "done_date"),
            ),
            LearningTable.EXAM_RESULTS: pd.DataFrame(
                [
                    ("002", "2", "不合格", "71", "2025/01/12", "保持する合成メモ"),
                    ("2", "2", "合格", "91", "2025-01-12", "別の生徒の合成メモ"),
                ],
                columns=("student_id", "grade", "result", "score", "pass_date", "memo"),
            ),
            LearningTable.EXAM_TRAINING: pd.DataFrame(
                [("002", "false", "2"), ("2", "true", "2")],
                columns=("student_id", "is_training", "grade"),
            ),
        }, enable_writes=True)

    def sign_in_for_writes(self, *permissions, all_students=False):
        teacher, administrator = self.directory.records
        if all_students:
            teacher = replace(teacher, account=replace(
                teacher.account, student_scope=StudentScope.ALL_STUDENTS, student_ids=frozenset(),
            ))
        self.change_directory(
            records=(teacher, administrator),
            policy={**self.directory.policy, Role.INSTRUCTOR: frozenset({
                Operation.READ, Operation.LIST, *permissions,
            })},
            revision="synthetic-learning-writes",
        )
        return self.login(self.run_app(self.new_app()))

    def test_task_and_course_writes_keep_exact_student_and_existing_history(self):
        app = self.sign_in_for_writes(Operation.REGISTER, Operation.CORRECT)
        progress_table = LearningTable.TASK_PROGRESS
        history_table = LearningTable.COURSE_HISTORY
        prior_progress = self.stored_rows(progress_table)
        prior_history = self.stored_rows(history_table)

        self.start_write(app, "進捗", "task_progress_register", "002")
        self.submit_write(app, course_id="C1", task_id="T-outside", status="完了")
        self.assertTrue(app.error)
        pd.testing.assert_frame_equal(self.stored_rows(progress_table), prior_progress)

        self.start_write(app, "進捗", "task_progress_register", "002")
        self.submit_write(app, course_id="C1", task_id="T-shared", status="スキップ")
        self.assertTrue(app.success)
        self.start_write(app, "進捗", "task_progress_correct", "002")
        self.submit_write(app, course_id="C1", task_id="T-shared", status="完了")
        self.assertTrue(app.success)

        updated = self.stored_rows(progress_table)
        pd.testing.assert_frame_equal(updated.loc[updated["student_id"].eq("2")], prior_progress)
        self.assertEqual(
            updated.loc[updated["student_id"].eq("002"), ["task_id", "is_done", "is_skip"]].values.tolist(),
            [["T-shared", "true", "false"]],
        )

        self.start_write(app, "進捗", "course_complete", "002")
        self.submit_write(app, course_id="C1")
        self.assertTrue(app.success)
        history = self.stored_rows(history_table)
        pd.testing.assert_frame_equal(history.loc[history["student_id"].eq("2")], prior_history)
        self.assertEqual(
            history.loc[history["student_id"].eq("002"), ["course_id", "status", "note"]].values.tolist(),
            [["C1", "done", "course_done"]],
        )
        pd.testing.assert_frame_equal(self.stored_rows(progress_table), updated)

    def test_exam_result_registration_and_correction_preserve_prior_fields(self):
        app = self.sign_in_for_writes(Operation.REGISTER, Operation.CORRECT)
        results_table = LearningTable.EXAM_RESULTS
        prior_results = self.stored_rows(results_table)
        prior_training = self.stored_rows(LearningTable.EXAM_TRAINING)

        self.start_write(app, "検定", "exam_result_register", "002")
        self.submit_write(app, grade="2", pass_date="2025-01-20", result="合格")
        self.assertTrue(app.success)
        registered = self.stored_rows(results_table)
        pd.testing.assert_frame_equal(registered.iloc[:-1], prior_results)
        self.assertEqual(
            registered[["student_id", "grade", "pass_date", "result"]].iloc[-1].tolist(),
            ["002", "2", "2025-01-20", "合格"],
        )

        self.start_write(app, "検定", "exam_result_correct", "002")
        self.submit_write(
            app, grade="2", previous_day="2025-01-12", previous_result="不合格", pass_date="2025-01-12", result="合格",
        )
        self.assertTrue(app.success)
        corrected = self.stored_rows(results_table)
        self.assertEqual(corrected.iloc[0][["result", "score", "pass_date", "memo"]].tolist(),
                         ["合格", "71", "2025/01/12", "保持する合成メモ"])
        pd.testing.assert_frame_equal(corrected.iloc[1:], registered.iloc[1:])
        pd.testing.assert_frame_equal(self.stored_rows(LearningTable.EXAM_TRAINING), prior_training)

    def test_shared_task_controls_require_explicit_all_student_scope(self):
        app = self.sign_in_for_writes(Operation.REGISTER, Operation.CORRECT, Operation.MANAGE_EXAM_TASKS)
        self.open_page(app, "検定")
        options = app.selectbox(key="auth05c_write_action").options
        self.assertIn("個別検定課題を登録", options)
        self.assertNotIn("共有検定課題を登録", options)
        self.assertNotIn("共有検定課題を途中に1件挿入", options)

    def test_shared_insertion_rolls_back_private_shifts_and_preserves_other_rows(self):
        app = self.sign_in_for_writes(
            Operation.REGISTER, Operation.CORRECT, Operation.MANAGE_EXAM_TASKS, all_students=True,
        )
        before = self.stored_rows(LearningTable.EXAM_TASKS)
        progress = self.stored_rows(LearningTable.EXAM_PROGRESS)

        self.start_write(app, "検定", "exam_task_insert")
        self.submit_write(app, grade="2", task_name="個別の順番を変える挿入", order="2")
        self.assertTrue(app.error)
        pd.testing.assert_frame_equal(self.stored_rows(LearningTable.EXAM_TASKS), before)

        self.start_write(app, "検定", "exam_task_insert")
        self.submit_write(app, grade="2", task_name="共有だけを動かす挿入", order="4")
        self.assertTrue(app.success)
        after = self.stored_rows(LearningTable.EXAM_TASKS)
        pd.testing.assert_frame_equal(after.iloc[:3], before.iloc[:3])
        pd.testing.assert_frame_equal(after.loc[after["grade"].eq("3")], before.loc[before["grade"].eq("3")])
        self.assertEqual(after.loc[after["task_id"].eq("k2_004"), "order"].tolist(), ["5"])
        self.assertEqual(after.iloc[-1][["task_id", "task_name", "order", "student_id"]].tolist(),
                         ["k2_005", "共有だけを動かす挿入", "4", ""])
        pd.testing.assert_frame_equal(self.stored_rows(LearningTable.EXAM_PROGRESS), progress)
