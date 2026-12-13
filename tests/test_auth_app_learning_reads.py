"""Verify scoped curriculum and exam reads through the isolated dashboard."""

import unittest

import pandas as pd

from auth_permissions import Operation, Role
from classroom_access import ClassroomTable
from learning_access import LearningTable
from .test_auth_app_isolation import IsolatedDashboardFixture, PASSWORD_B, QUERY, STUDENT, STUDENT_B


class IsolatedLearningReadTests(IsolatedDashboardFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.configure_tables({
            LearningTable.COURSES: pd.DataFrame(
                [("C1", "G1", "架空の教材分類", "共有コース", "1", "true", "教材側の非公開情報")],
                columns=("course_id", "genre_id", "genre_name", "course_name", "course_order", "is_active", "note"),
            ),
            LearningTable.CURRICULUM_TASKS: pd.DataFrame(
                [("C1", "T-shared", "共有課題", "1", "true", ""),
                 ("C1", "T-zero", "個別タイトル・非公開A", "2", "true", "002"),
                 ("C1", "T-two", "個別タイトル・非公開B", "3", "true", "2")],
                columns=("course_id", "task_id", "task_name", "order", "is_active", "student_id"),
            ),
            LearningTable.TASK_PROGRESS: pd.DataFrame(
                [("002", "C1", "T-zero", "true", "false", "2030-03-01", "課題進捗メモ・非公開A"),
                 ("2", "C1", "T-two", "true", "false", "2030-03-02", "課題進捗メモ・非公開B")],
                columns=("student_id", "course_id", "task_id", "is_done", "is_skip", "done_date", "note"),
            ),
            LearningTable.COURSE_HISTORY: pd.DataFrame(
                [("2030-04-01", "002", "C1", "旧教材名・非公開A", "履歴の自由記述A", "done", "course_done"),
                 ("2030-04-02", "2", "C1", "旧教材名・非公開B", "履歴の自由記述B", "skip", "course_skip")],
                columns=("date", "student_id", "course_id", "curriculum", "item", "status", "note"),
            ),
            LearningTable.EXAM_TASKS: pd.DataFrame(
                [("2", "E-shared", "共有検定課題", "1", ""),
                 ("2", "E-zero", "検定の個別タイトルA", "2", "002"),
                 ("2", "E-two", "検定の個別タイトルB", "3", "2")],
                columns=("grade", "task_id", "task_name", "order", "student_id"),
            ),
            LearningTable.EXAM_PROGRESS: pd.DataFrame(
                [("002", "2", "E-zero", "true", "false", "2030-05-01"),
                 ("2", "2", "E-two", "true", "false", "2030-05-02")],
                columns=("student_id", "grade", "task_id", "is_done", "is_skip", "done_date"),
            ),
            LearningTable.EXAM_RESULTS: pd.DataFrame(
                [("002", "2", "不合格", "個別採点A", "2030-06-01", "合否メモ・非公開A"),
                 ("2", "2", "", "個別採点B", "2030-06-02", "合否メモ・非公開B")],
                columns=("student_id", "grade", "result", "score", "pass_date", "memo"),
            ),
        })

    def table_with(self, app, field):
        tables = [entry.value for entry in app.dataframe if field in entry.value]
        self.assertEqual(len(tables), 1)
        return tables[0]

    def assert_read_only(self, app):
        controls = {button.label for button in app.button}
        self.assertEqual(controls, {"ログアウト", "アカウント切替"})
        self.assertFalse(app.get("download_button"))

    def test_progress_shows_shared_catalog_then_only_exact_selected_records(self):
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "進捗")
        self.assertEqual(self.table_with(app, "course_name")["course_name"].tolist(), ["共有コース"])
        self.assertEqual(self.table_with(app, "task_name")["task_name"].tolist(), ["共有課題"])
        self.assertCountEqual(self.reads, (
            ClassroomTable.STUDENTS, LearningTable.COURSES, LearningTable.CURRICULUM_TASKS,
        ))
        picker = app.selectbox(key=STUDENT)
        self.assertIsNone(picker.value)
        picker.set_value("002")
        self.run_app(app)

        self.assertEqual(
            self.table_with(app, "task_name")[["task_id", "task_name"]].values.tolist(),
            [["T-shared", "共有課題"], ["T-zero", ""]],
        )
        progress = self.table_with(app, "done_date")
        self.assertEqual(progress[["student_id", "done_date"]].values.tolist(), [["002", "2030-03-01"]])
        self.assertNotIn("note", progress)
        history = self.table_with(app, "status")
        self.assertEqual(history[["student_id", "date", "status"]].values.tolist(), [["002", "2030-04-01", "完了"]])
        self.assertTrue({"curriculum", "item", "note"}.isdisjoint(history))
        self.assert_read_only(app)

    def test_exam_shows_shared_catalog_then_only_exact_other_id_and_safe_result(self):
        app = self.login(self.run_app(self.new_app()), "Administrator", PASSWORD_B)
        self.open_page(app, "検定")
        self.assertEqual(self.table_with(app, "task_name")["task_name"].tolist(), ["共有検定課題"])
        self.assertCountEqual(self.reads, (ClassroomTable.STUDENTS, LearningTable.EXAM_TASKS))
        app.selectbox(key=STUDENT).set_value("2")
        self.run_app(app)

        self.assertEqual(
            self.table_with(app, "task_name")[["task_id", "task_name"]].values.tolist(),
            [["E-shared", "共有検定課題"], ["E-two", ""]],
        )
        self.assertEqual(
            self.table_with(app, "done_date")[["student_id", "done_date"]].values.tolist(),
            [["2", "2030-05-02"]],
        )
        results = self.table_with(app, "result")
        self.assertEqual(results[["student_id", "result", "pass_date"]].values.tolist(), [["2", "合格", "2030-06-02"]])
        self.assertTrue({"score", "memo"}.isdisjoint(results))
        self.assert_read_only(app)

    def test_list_only_shows_shared_curriculum_without_reading_roster_or_personal_history(self):
        self.change_directory(
            policy={**self.directory.policy, Role.INSTRUCTOR: frozenset({Operation.LIST})},
            revision="list-only",
        )
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "進捗")

        self.assertEqual(self.table_with(app, "course_name")["course_name"].tolist(), ["共有コース"])
        self.assertEqual(self.table_with(app, "task_name")["task_id"].tolist(), ["T-shared"])
        self.assertNotIn(STUDENT, {picker.key for picker in app.selectbox})
        self.assertCountEqual(self.reads, (LearningTable.COURSES, LearningTable.CURRICULUM_TASKS))
        self.assert_read_only(app)

    def test_confirmation_search_scopes_learning_rows_and_counts_before_display(self):
        self.change_directory(
            policy={**self.directory.policy, Role.INSTRUCTOR: frozenset({
                Operation.LIST, Operation.READ, Operation.AGGREGATE,
            })},
            revision="scoped-confirmation",
        )
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "確認")

        for view, source in (("課題進捗", LearningTable.TASK_PROGRESS), ("検定結果", LearningTable.EXAM_RESULTS)):
            with self.subTest(view=view):
                app.radio(key="auth05c_confirmation_view").set_value(view)
                app.text_input(key=QUERY).set_value("")
                self.run_app(app)
                self.assertEqual(self.read_ids[source], ("002",))
                self.assertEqual(app.dataframe[0].value["student_id"].tolist(), ["002"])
                self.assertTrue({"note", "memo", "score"}.isdisjoint(app.dataframe[0].value))
                self.assertEqual([metric.value for metric in app.metric], ["1", "1"])

                app.text_input(key=QUERY).set_value(STUDENT_B)
                self.run_app(app)
                self.assertFalse(app.dataframe)
                self.assertNotIn(source, self.reads)
                self.assertEqual([metric.value for metric in app.metric], ["0", "0"])
                self.assert_read_only(app)
