"""Test the guarded dashboard entry with synthetic accounts and tables only."""

import builtins
from dataclasses import replace
import io
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from auth_app_isolation import SyntheticDashboardRuntime, use_synthetic_runtime
from auth_login import LoginDirectory, LoginRecord, hash_password
from auth_permissions import Account, Operation, Role, StudentScope
from auth_sessions import SessionPolicy
from classroom_access import ClassroomTable
from .support import APP


MODE_ENV = "LUMAI_AUTH_05C_01_ISOLATED"
LOGIN = "auth05c_login_name"
PASSWORD = "auth05c_password"
HANDLE = "auth05c_handle"
PAGE = "auth05c_page"
STUDENT = "auth05c_student"
QUERY = "auth05c_query"
WRITE_ACTION = "auth05c_write_action"
WRITE_STUDENT = "auth05c_write_student"
LATCH = "auth05c_isolated"
PASSWORD_A = "synthetic passphrase for the isolated instructor"
PASSWORD_B = "synthetic passphrase for the isolated administrator"
STUDENT_A = "架空 花子"
STUDENT_B = "架空 太郎"


class IsolatedDashboardFixture:
    @classmethod
    def setUpClass(cls):
        cls.digest_a = hash_password(PASSWORD_A)
        cls.digest_b = hash_password(PASSWORD_B)

    def setUp(self):
        temp = TemporaryDirectory(prefix="dashboard-auth-isolation-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.legacy_data = self.root / "data"
        self.legacy_data.mkdir()
        repo = self.root / "curriculum_dashboard"
        repo.mkdir()
        self.dashboard = repo / "dashboard.py"
        copyfile(APP, self.dashboard)
        (self.legacy_data / "students.csv").write_text(
            "student_id,display_name\nLEGACY_SYNTHETIC,架空の旧画面専用\n", encoding="utf-8",
        )

        teacher = Account("instructor-a", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002"}))
        administrator = Account("administrator-b", Role.ADMINISTRATOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"2"}))
        self.directory = LoginDirectory(
            (LoginRecord("Instructor", teacher, self.digest_a),
             LoginRecord("Administrator", administrator, self.digest_b)),
            {Role.INSTRUCTOR: frozenset({Operation.LIST, Operation.READ}),
             Role.ADMINISTRATOR: frozenset({Operation.LIST, Operation.READ, Operation.MANAGE_ACCOUNTS})},
            "directory-initial",
        )
        self.tables = {
            ClassroomTable.STUDENTS: pd.DataFrame(
                [("002", STUDENT_A), ("2", STUDENT_B)], columns=("student_id", "display_name"),
            ),
            ClassroomTable.ATTENDANCE: pd.DataFrame(
                [("2025-10-02", "002", "lesson", "合成の非公開メモA"),
                 ("2025-10-03", "2", "self", "合成の非公開メモB")],
                columns=("date", "student_id", "kind", "memo"),
            ),
        }
        self.time = 1000.0
        self.reads = []
        self.read_ids = {}
        self.runtime_installed = False
        self.configure_tables({})

    def configure_tables(self, extra_tables, *, enable_writes=False, enable_pdfs=False):
        self.runtime = SyntheticDashboardRuntime(
            self.directory, SessionPolicy(30, 120, 600, 4), {**self.tables, **extra_tables}, clock=lambda: self.time,
            enable_writes=enable_writes, enable_pdfs=enable_pdfs,
        )

    def new_app(self):
        app = AppTest.from_file(str(self.dashboard), default_timeout=30)
        # If the legacy gate ever runs, it sees only a synthetic legacy value.
        app.secrets["DASHBOARD_PASSWORD"] = "isolated synthetic legacy sentinel"
        return app

    def run_app(self, app, *, mode="synthetic", attach_runtime=True):
        if attach_runtime and not self.runtime_installed:
            injection = use_synthetic_runtime(self.runtime)
            injection.__enter__()
            self.addCleanup(injection.__exit__, None, None, None)
            self.runtime_installed = True
        self.assertEqual(self.runtime_installed, attach_runtime)
        previous = os.environ.get(MODE_ENV)
        if mode is None:
            os.environ.pop(MODE_ENV, None)
        else:
            os.environ[MODE_ENV] = mode

        legacy_attempts = []
        self.reads.clear()
        self.read_ids.clear()
        original_open = builtins.open
        original_io_open = io.open
        original_stat = Path.stat
        original_env_get = os.environ.get
        original_read = SyntheticDashboardRuntime.read_table

        def guard_path(path):
            if isinstance(path, (str, bytes, os.PathLike)):
                absolute = Path(os.path.abspath(os.fsdecode(path)))
                if absolute == self.legacy_data or self.legacy_data in absolute.parents:
                    legacy_attempts.append(absolute.name)
                    raise AssertionError("隔離起動から旧データへアクセスしました")

        def checked_open(file, *args, **kwargs):
            guard_path(file)
            return original_open(file, *args, **kwargs)

        def checked_io_open(file, *args, **kwargs):
            guard_path(file)
            return original_io_open(file, *args, **kwargs)

        def checked_stat(path, *args, **kwargs):
            guard_path(path)
            return original_stat(path, *args, **kwargs)

        def checked_env_get(key, *args, **kwargs):
            if key == "DASHBOARD_PASSWORD":
                legacy_attempts.append("legacy-password-lookup")
                raise AssertionError("隔離起動から旧認証を参照しました")
            return original_env_get(key, *args, **kwargs)

        def tracked_read(runtime, table, **scope):
            self.reads.append(table)
            rows = original_read(runtime, table, **scope)
            if "student_id" in rows:
                self.read_ids[table] = tuple(rows["student_id"])
            return rows

        try:
            with (
                patch.object(builtins, "open", checked_open),
                patch.object(io, "open", checked_io_open),
                patch.object(Path, "stat", checked_stat),
                patch.object(os.environ, "get", checked_env_get),
                patch.object(SyntheticDashboardRuntime, "read_table", tracked_read),
            ):
                app.run()
        finally:
            if previous is None:
                os.environ.pop(MODE_ENV, None)
            else:
                os.environ[MODE_ENV] = previous

        self.assertEqual(legacy_attempts, [])
        self.assertFalse(app.exception, [entry.message for entry in app.exception])
        self.assertNotIn("page_widget", {item.key for item in app.radio})
        self.assertNotIn("sidebar_student", {item.key for item in app.selectbox})
        return app

    @staticmethod
    def button(app, label):
        return next(item for item in app.button if item.label == label)

    def login(self, app, name="Instructor", password=PASSWORD_A):
        app.text_input(key=LOGIN).set_value(name)
        app.text_input(key=PASSWORD).set_value(password)
        self.button(app, "ログイン").click()
        return self.run_app(app)

    def open_page(self, app, page):
        app.radio(key=PAGE).set_value(page)
        return self.run_app(app)

    def start_write(self, app, page, action_key, student_id=None):
        self.open_page(app, page)
        app.selectbox(key=WRITE_ACTION).set_value(action_key)
        self.run_app(app)
        if student_id is not None:
            app.selectbox(key=WRITE_STUDENT).set_value(student_id)
            self.run_app(app)
        self.button(app, "入力を開始").click()
        return self.run_app(app)

    def submit_write(self, app, **fields):
        draft = self.runtime.writer.current_draft(app.session_state[HANDLE])
        prefix = f"auth05c_field_{draft.token}_"
        widgets = {
            widget.key.removeprefix(prefix): widget for widget in (*app.text_input, *app.selectbox)
            if widget.key and widget.key.startswith(prefix)
        }
        self.assertTrue(fields.keys() <= widgets.keys())
        for name, value in fields.items():
            widgets[name].set_value(value)
        self.button(app, "この内容で確定").click()
        return self.run_app(app)

    def stored_rows(self, table):
        return self.runtime._tables[table].copy(deep=True)

    def change_directory(self, *, records=None, policy=None, revision):
        self.directory = replace(
            self.directory, records=self.directory.records if records is None else records,
            policy=self.directory.policy if policy is None else policy, revision=revision,
        )
        self.runtime.replace_directory(self.directory)

    def assert_login_visible(self, app):
        self.assertIn(LOGIN, {field.key for field in app.text_input})
        self.assertNotIn(PAGE, {field.key for field in app.radio})
        self.assertNotIn(STUDENT, {field.key for field in app.selectbox})
        self.assertFalse(app.dataframe)

    def assert_outstanding_ui(self, app):
        feedback = " ".join(
            message.value for group in (app.caption, app.info, app.warning, app.error) for message in group
        )
        self.assertTrue(any(label in feedback for label in ("未接続", "利用できません", "接続していません")), feedback)
        self.assertFalse(any("保存" in btn.label and not btn.disabled for btn in app.button))

    def assert_selected_student(self, app, student_id, expected_name, outside_name, expected_date, outside_date):
        picker = app.selectbox(key=STUDENT)
        self.assertIsNone(picker.value)
        choices = " ".join(picker.options)
        self.assertIn(expected_name, choices)
        self.assertNotIn(outside_name, choices)
        self.assertNotIn(ClassroomTable.ATTENDANCE, self.reads)
        picker.set_value(student_id)
        self.run_app(app)
        self.assertEqual(app.selectbox(key=STUDENT).value, student_id)
        self.assertIn(ClassroomTable.ATTENDANCE, self.reads)
        shown = " ".join(table.value.to_string(index=False) for table in app.dataframe)
        self.assertIn(expected_date, shown)
        self.assertNotIn(outside_date, shown)
        self.assertNotIn("非公開メモ", shown)

    def assert_no_old_selection(self, app):
        for key in (HANDLE, STUDENT, "legacy_test_draft", "monthly_schedule_edit_df"):
            self.assertNotIn(key, app.session_state)


class IsolatedDashboardTests(IsolatedDashboardFixture, unittest.TestCase):
    def test_before_login_wrong_password_and_stopped_account_do_not_read_records(self):
        app = self.new_app()
        app.session_state["auth_ok"] = True
        self.run_app(app)
        self.assert_login_visible(app)
        self.assertEqual(self.reads, [])
        self.login(app, password="wrong synthetic password")
        self.assert_login_visible(app)
        self.assertTrue(app.error or app.warning)
        self.assertEqual(self.reads, [])

        teacher, administrator = self.directory.records
        stopped = replace(teacher, account=replace(teacher.account, active=False))
        self.change_directory(records=(stopped, administrator), revision="directory-stopped")
        self.login(app)
        self.assert_login_visible(app)
        self.assertEqual(self.reads, [])

    def test_invalid_mode_and_environment_flag_without_runtime_fail_closed(self):
        for mode, attach_runtime in (("synthetic", False), ("actual", True), ("synthetic ", True), ("", True)):
            with self.subTest(mode=mode, attach_runtime=attach_runtime):
                app = self.run_app(self.new_app(), mode=mode, attach_runtime=attach_runtime)
                self.assertEqual(self.reads, [])
                self.assertNotIn(LOGIN, {field.key for field in app.text_input})
                self.assertFalse(app.dataframe)
                self.assertTrue(app.error or app.warning)

    def test_scope_for_attendance_requires_both_list_and_read(self):
        for right in (Operation.LIST, Operation.READ):
            with self.subTest(right=right):
                self.change_directory(
                    policy={**self.directory.policy, Role.INSTRUCTOR: frozenset({right})},
                    revision="directory-only-" + right.value,
                )
                app = self.login(self.run_app(self.new_app()))
                self.assertEqual(self.reads, [])
                self.assertFalse(app.dataframe)
                options = [choice for picker in app.selectbox for choice in picker.options]
                self.assertFalse(any(STUDENT_A in choice or STUDENT_B in choice for choice in options))

    def test_exact_002_scope_uses_only_its_attendance_and_has_no_save(self):
        app = self.login(self.run_app(self.new_app()))
        self.assert_selected_student(app, "002", STUDENT_A, STUDENT_B, "2025-10-02", "2025-10-03")
        self.assert_outstanding_ui(app)

    def test_management_is_explicitly_unavailable_without_table_reads(self):
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "管理")
        self.assertEqual(self.reads, [])
        self.assertNotIn(STUDENT, {field.key for field in app.selectbox})
        self.assertFalse(app.dataframe)
        self.assert_outstanding_ui(app)

    def test_unprovided_tables_are_denied_without_a_legacy_fallback(self):
        app = self.login(self.run_app(self.new_app()))
        for page in ("座席", "カレンダー", "振替"):
            with self.subTest(page=page):
                self.open_page(app, page)
                self.assertNotIn(STUDENT, {field.key for field in app.selectbox})
                self.assertFalse(app.dataframe)
                self.assertTrue(app.error)
                self.assert_outstanding_ui(app)

    def test_confirmation_search_and_aggregation_use_only_authorized_rows(self):
        policy = {**self.directory.policy, Role.INSTRUCTOR: frozenset({
            Operation.LIST, Operation.READ, Operation.AGGREGATE,
        })}
        self.change_directory(policy=policy, revision="with-aggregate")
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "確認")
        self.assertEqual(app.dataframe[0].value["student_id"].tolist(), ["002"])
        self.assertEqual([metric.value for metric in app.metric], ["1", "1"])
        self.assertEqual(self.read_ids[ClassroomTable.ATTENDANCE], ("002",))

        app.text_input(key=QUERY).set_value(STUDENT_B)
        self.run_app(app)
        self.assertTrue(app.dataframe[0].value.empty)
        self.assertEqual([metric.value for metric in app.metric], ["0", "0"])
        self.assertNotIn(ClassroomTable.ATTENDANCE, self.reads)
        self.assertFalse(app.warning)
        self.assert_outstanding_ui(app)

    def test_confirmation_without_aggregate_access_does_not_read_attendance(self):
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "確認")
        self.assertEqual(app.dataframe[0].value["student_id"].tolist(), ["002"])
        self.assertFalse(app.metric)
        self.assertEqual(self.reads, [ClassroomTable.STUDENTS])

    def test_revoked_account_discards_confirmation_query_and_previous_rows(self):
        app = self.login(self.run_app(self.new_app()))
        self.open_page(app, "確認")
        app.text_input(key=QUERY).set_value(STUDENT_A)
        self.run_app(app)
        self.assertEqual(app.dataframe[0].value["student_id"].tolist(), ["002"])

        teacher, administrator = self.directory.records
        stopped = replace(teacher, account=replace(teacher.account, active=False))
        self.change_directory(records=(stopped, administrator), revision="stopped-while-viewing")
        self.run_app(app)
        self.assert_login_visible(app)
        self.assertNotIn(QUERY, app.session_state)
        self.assertEqual(self.reads, [])
        self.login(app, "Administrator", PASSWORD_B)
        self.open_page(app, "確認")
        self.assertEqual(app.text_input(key=QUERY).value, "")
        self.assertEqual(app.dataframe[0].value["student_id"].tolist(), ["2"])

    def test_logout_and_account_switch_clear_prior_selection_and_drafts(self):
        for label in ("ログアウト", "アカウント切替"):
            with self.subTest(label=label):
                app = self.login(self.run_app(self.new_app()))
                self.assert_selected_student(app, "002", STUDENT_A, STUDENT_B, "2025-10-02", "2025-10-03")
                old_handle = app.session_state[HANDLE]
                app.session_state["legacy_test_draft"] = "synthetic previous draft"
                app.session_state["monthly_schedule_edit_df"] = "synthetic prior month"
                self.button(app, label).click()
                self.run_app(app)
                self.assert_login_visible(app)
                self.assert_no_old_selection(app)
                self.assertEqual(self.reads, [])
                self.assertIsNone(self.runtime.manager.resolve(old_handle))

                self.login(app, "Administrator", PASSWORD_B)
                self.assert_selected_student(app, "2", STUDENT_B, STUDENT_A, "2025-10-03", "2025-10-02")
                self.assertNotIn("legacy_test_draft", app.session_state)

    def test_permission_revision_expires_old_session_and_new_scope_needs_selection(self):
        app = self.login(self.run_app(self.new_app()))
        self.assert_selected_student(app, "002", STUDENT_A, STUDENT_B, "2025-10-02", "2025-10-03")
        old_handle = app.session_state[HANDLE]
        app.session_state["legacy_test_draft"] = "synthetic old permissions"
        teacher, administrator = self.directory.records
        changed = replace(teacher, account=replace(teacher.account, student_ids=frozenset({"2"})))
        self.change_directory(records=(changed, administrator), revision="directory-new-scope")

        self.run_app(app)
        self.assert_login_visible(app)
        self.assert_no_old_selection(app)
        self.assertEqual(self.reads, [])
        self.assertIsNone(self.runtime.manager.resolve(old_handle))
        self.login(app)
        self.assert_selected_student(app, "2", STUDENT_B, STUDENT_A, "2025-10-03", "2025-10-02")

    def test_idle_expiration_clears_choice_without_reading_again(self):
        app = self.login(self.run_app(self.new_app()))
        self.assert_selected_student(app, "002", STUDENT_A, STUDENT_B, "2025-10-02", "2025-10-03")
        app.session_state["legacy_test_draft"] = "synthetic expired draft"
        self.time += 121
        self.run_app(app)
        self.assert_login_visible(app)
        self.assert_no_old_selection(app)
        self.assertEqual(self.reads, [])

    def test_removed_flag_stops_same_path_in_original_and_new_sessions(self):
        app = self.login(self.run_app(self.new_app()))
        self.assertIn(LATCH, app.session_state)
        self.assert_selected_student(app, "002", STUDENT_A, STUDENT_B, "2025-10-02", "2025-10-03")
        for session in (app, self.new_app()):
            with self.subTest(original=session is app):
                self.run_app(session, mode=None)
                self.assertFalse(session.dataframe)
                self.assertNotIn(PAGE, {field.key for field in session.radio})
                self.assertNotIn(HANDLE, session.session_state)
                self.assertEqual(self.reads, [])

    def test_separate_app_sessions_do_not_share_login_or_student_selection(self):
        first = self.login(self.run_app(self.new_app()))
        self.assert_selected_student(first, "002", STUDENT_A, STUDENT_B, "2025-10-02", "2025-10-03")
        second = self.run_app(self.new_app())
        self.assert_login_visible(second)
        self.assert_no_old_selection(second)
        self.assertEqual(self.reads, [])

        self.login(second, "Administrator", PASSWORD_B)
        self.assert_selected_student(second, "2", STUDENT_B, STUDENT_A, "2025-10-03", "2025-10-02")
        self.assertNotEqual(first.session_state[HANDLE], second.session_state[HANDLE])
        self.run_app(first)
        self.assertEqual(first.selectbox(key=STUDENT).value, "002")
        shown = " ".join(table.value.to_string(index=False) for table in first.dataframe)
        self.assertIn("2025-10-02", shown)
        self.assertNotIn("2025-10-03", shown)
