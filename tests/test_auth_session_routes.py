"""Exercise a real synthetic login through the isolated classroom routes."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pandas as pd
from pypdf import PdfReader

import achievement_pdf_store
import certification_results
from achievement_access import AchievementAccess, AchievementArea
from achievement_certification import AchievementCertification
from achievement_certification_pdf import certification_pdf_adapter
from achievement_pdf import PdfAccess, PdfDestinationChoice, PdfKey, PdfOutputSettings
from achievement_pdf_store import LocalPdfStore
from auth_access import AccessDenied
from auth_login import LoginDirectory, LoginRecord, LocalAuthentication, hash_password
from auth_permissions import Account, Operation, Role, StudentScope
from auth_sessions import SessionManager, SessionPolicy
from classroom_access import ClassroomAccess, ClassroomTable
from learning_access import LearningAccess, LearningTable
from learning_records import LearningRecords, TaskStatusChange


DAY = date(2025, 11, 3)
AREA = AchievementArea.CERTIFICATION_MAP
SOURCE_ID = "002"
OTHER_ID = "2"
TEACHER_PASSWORD = "synthetic instructor passphrase for session routes"
BACKUP_PASSWORD = "synthetic backup passphrase for session routes"
FONT_PATH = Path("/Library/Fonts/Arial Unicode.ttf")
RIGHTS = frozenset({
    Operation.READ, Operation.LIST, Operation.REGISTER, Operation.CORRECT,
    Operation.GENERATE_PDF, Operation.PUBLISH_PDF, Operation.UPDATE_PDF, Operation.GET_PDF,
})


def frame(columns, *rows):
    return pd.DataFrame.from_records(rows, columns=columns)


class TableTransaction:
    def __init__(self, store):
        self.store = store
        self.staged = {}

    def read(self, table):
        return self.store.read_table(table)

    def replace(self, table, rows):
        self.staged[table] = rows.copy(deep=True)
        self.store.staging_attempts.append(table)
        if self.store.after_stage is not None:
            self.store.after_stage()


class SessionRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.teacher_digest = hash_password(TEACHER_PASSWORD)
        cls.backup_digest = hash_password(BACKUP_PASSWORD)

    def setUp(self):
        teacher = Account("teacher-a", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({SOURCE_ID}))
        backup = Account("teacher-b", Role.ADMINISTRATOR, True, StudentScope.SELECTED_STUDENTS, frozenset({OTHER_ID}))
        self.directory = LoginDirectory(
            (LoginRecord("Instructor", teacher, self.teacher_digest), LoginRecord("Backup", backup, self.backup_digest)),
            {Role.INSTRUCTOR: RIGHTS, Role.ADMINISTRATOR: RIGHTS | {Operation.MANAGE_ACCOUNTS}},
            "fixture-r1",
        )
        authentication = LocalAuthentication(lambda: self.directory, lambda: None)
        self.manager = SessionManager(authentication, SessionPolicy(30, 120, 600, 4), clock=lambda: 1000.0)
        roster = frame(("student_id", "display_name", "is_active"),
                       (SOURCE_ID, "架空 花子", "true"), (OTHER_ID, "架空 太郎", "true"))
        self.tables = {
            ClassroomTable.STUDENTS: roster,
            ClassroomTable.ATTENDANCE: frame(
                ("date", "student_id", "kind", "memo"),
                ("2025-11-03", OTHER_ID, "lesson", "別生徒の出席メモ"),
            ),
            LearningTable.STUDENTS: roster,
            LearningTable.COURSES: frame(("course_id", "genre_id", "course_name", "is_active"),
                                         ("C1", "G1", "合成コース", "true")),
            LearningTable.CURRICULUM_TASKS: frame(("course_id", "task_id", "student_id", "is_active"),
                                                  ("C1", "T1", "", "true")),
            LearningTable.TASK_PROGRESS: frame(
                ("student_id", "course_id", "task_id", "is_done", "is_skip", "done_date", "recorded_at", "note"),
                (OTHER_ID, "C1", "T1", "false", "true", "", "", "別生徒の進捗メモ"),
            ),
            LearningTable.EXAM_RESULTS: frame(
                ("student_id", "grade", "result", "pass_date"),
                (SOURCE_ID, "2", "合格", "2025-11-03"), (OTHER_ID, "1", "合格", "2025-11-04"),
            ),
            LearningTable.CERT_EVENTS: pd.DataFrame(
                [certification_results.make_record(OTHER_ID, "pken_2", DAY)], columns=certification_results.COLS,
            ),
        }
        self.staging_attempts = []
        self.after_stage = None

    def sign_in(self, name="Instructor", password=TEACHER_PASSWORD, *, replacing=None):
        ticket = self.manager.begin_login(name, password, replacing=replacing)
        self.assertIsNotNone(ticket)
        handle = self.manager.issue(ticket)
        self.assertIsNotNone(handle)
        self.assertIsNotNone(self.manager.access(handle).current_context())
        return handle

    def read_table(self, table):
        return self.tables[table].copy(deep=True)

    @contextmanager
    def table_transaction(self):
        transaction = TableTransaction(self)
        yield transaction
        self.tables.update(transaction.staged)

    def routes(self, handle):
        access = self.manager.access(handle)
        context = access.current_context()
        self.assertIsNotNone(context)

        def transaction():
            return self.manager.transaction(handle, self.table_transaction)

        achievement = AchievementAccess(
            access, self.read_table, lambda reader, area: (SOURCE_ID, OTHER_ID), transaction,
        )
        learning = LearningAccess(access, self.read_table, transaction)
        return SimpleNamespace(
            access=access, context=context, achievement=achievement,
            attendance=ClassroomAccess(access, self.read_table, transaction),
            learning=learning, records=LearningRecords(learning),
            certification=AchievementCertification(achievement, self.status_display),
        )

    @staticmethod
    def status_display(students, day):
        return pd.DataFrame({"状態": "在籍", "状態確認": ""}, index=students.index)

    def pdf_route(self, routes, store):
        choice = PdfDestinationChoice("isolated", "synthetic-output-revision")
        output = PdfOutputSettings(routes.access, {"isolated": store}, lambda: choice)
        adapter = certification_pdf_adapter(routes.certification, font_path=FONT_PATH)
        return PdfAccess(routes.achievement, {AREA: adapter}, output)

    def select(self, routes, student_id=SOURCE_ID):
        return routes.achievement.select(routes.context, AREA, student_id)

    def append_attendance(self, routes, student_id=SOURCE_ID):
        routes.attendance.save_attendance(routes.context, student_id, DAY, "lesson", "合成の出席")

    def append_progress(self, routes, student_id=SOURCE_ID):
        change = TaskStatusChange(student_id, "C1", "T1", "done")
        routes.records.save_task_status(routes.context, (change,), operation=Operation.REGISTER)

    def append_certification(self, routes, *, target=None, student_id=SOURCE_ID):
        if target is None:
            target = self.select(routes, student_id)
        routes.certification.register(target, "python_3", DAY)

    def assert_outside_rows_preserved(self, table, before, untouched=OTHER_ID):
        saved = self.tables[table]
        outside = saved.loc[saved["student_id"].eq(untouched)].reset_index(drop=True)
        old = before.loc[before["student_id"].eq(untouched)].reset_index(drop=True)
        pd.testing.assert_frame_equal(outside, old)

    def test_attendance_route_registers_and_lists_only_its_student_until_logout(self):
        handle = self.sign_in()
        routes = self.routes(handle)
        before = self.read_table(ClassroomTable.ATTENDANCE)
        self.append_attendance(routes)
        self.assert_outside_rows_preserved(ClassroomTable.ATTENDANCE, before)
        scoped = routes.attendance.list_rows(routes.context, ClassroomTable.ATTENDANCE)
        self.assertEqual(scoped["student_id"].tolist(), [SOURCE_ID])
        with self.assertRaises(AccessDenied):
            self.append_attendance(routes, OTHER_ID)

        self.manager.logout(handle)
        with self.assertRaises(AccessDenied):
            routes.attendance.list_rows(routes.context, ClassroomTable.ATTENDANCE)
        with self.assertRaises(AccessDenied):
            self.append_attendance(routes)
        self.assertEqual(self.staging_attempts, [ClassroomTable.ATTENDANCE])

    def test_learning_route_records_progress_and_rejects_old_session(self):
        handle = self.sign_in()
        routes = self.routes(handle)
        before = self.read_table(LearningTable.TASK_PROGRESS)
        self.append_progress(routes)
        self.assert_outside_rows_preserved(LearningTable.TASK_PROGRESS, before)
        scoped = routes.learning.list_rows(routes.context, LearningTable.TASK_PROGRESS)
        self.assertEqual(scoped[["student_id", "is_done"]].values.tolist(), [[SOURCE_ID, "true"]])
        with self.assertRaises(AccessDenied):
            self.append_progress(routes, OTHER_ID)

        self.manager.logout(handle)
        with self.assertRaises(AccessDenied):
            routes.learning.list_rows(routes.context, LearningTable.TASK_PROGRESS)
        with self.assertRaises(AccessDenied):
            self.append_progress(routes)
        self.assertEqual(self.staging_attempts, [LearningTable.TASK_PROGRESS])

    def test_certification_route_keeps_other_ledger_and_rejects_revoked_target(self):
        handle = self.sign_in()
        routes = self.routes(handle)
        target = self.select(routes)
        before = self.read_table(LearningTable.CERT_EVENTS)
        self.append_certification(routes, target=target)
        self.assert_outside_rows_preserved(LearningTable.CERT_EVENTS, before)
        view = routes.certification.review(target)
        self.assertEqual(view.student_id, SOURCE_ID)
        self.assertEqual([card.certification_id for card in view.cards], ["scratch_silver", "python_3"])
        self.assertEqual([event.certification_id for event in view.history], ["python_3"])
        with self.assertRaises(AccessDenied):
            self.select(routes, OTHER_ID)

        self.manager.logout(handle)
        with self.assertRaises(AccessDenied):
            routes.certification.review(target)
        with self.assertRaises(AccessDenied):
            self.append_certification(routes, target=target)
        self.assertEqual(self.staging_attempts, [LearningTable.CERT_EVENTS])

    def test_permission_revision_requires_relogin_before_new_student_scope_applies(self):
        handle = self.sign_in()
        routes = self.routes(handle)
        old_target = self.select(routes)
        with self.manager.synchronized():
            teacher, backup = self.directory.records
            changed = replace(teacher.account, student_ids=frozenset({OTHER_ID}))
            self.directory = replace(
                self.directory, records=(replace(teacher, account=changed), backup), revision="fixture-r2",
            )

        self.assertIsNone(routes.access.current_context())
        for read in (
            lambda: routes.attendance.list_rows(routes.context, ClassroomTable.ATTENDANCE),
            lambda: routes.learning.list_rows(routes.context, LearningTable.TASK_PROGRESS),
            lambda: routes.certification.review(old_target),
        ):
            with self.assertRaises(AccessDenied):
                read()

        new_routes = self.routes(self.sign_in())
        scoped = new_routes.attendance.list_rows(new_routes.context, ClassroomTable.ATTENDANCE)
        self.assertEqual(scoped["student_id"].tolist(), [OTHER_ID])
        self.assertEqual(new_routes.certification.review(self.select(new_routes, OTHER_ID)).student_id, OTHER_ID)
        with self.assertRaises(AccessDenied):
            self.select(new_routes, SOURCE_ID)

    def test_credential_change_after_staging_rolls_back_three_record_routes(self):
        operations = (
            (ClassroomTable.ATTENDANCE, self.append_attendance),
            (LearningTable.TASK_PROGRESS, self.append_progress),
            (LearningTable.CERT_EVENTS, self.append_certification),
        )
        old_password = TEACHER_PASSWORD
        for index, (table, write) in enumerate(operations, start=1):
            with self.subTest(table=table):
                routes = self.routes(self.sign_in(password=old_password))
                before = {key: self.read_table(key) for key in self.tables}
                next_password = BACKUP_PASSWORD if old_password == TEACHER_PASSWORD else TEACHER_PASSWORD
                next_digest = self.backup_digest if next_password == BACKUP_PASSWORD else self.teacher_digest

                def replace_credential():
                    with self.manager.synchronized():
                        teacher, backup = self.directory.records
                        self.directory = replace(
                            self.directory, records=(replace(teacher, password=next_digest), backup),
                            revision=f"credential-revision-{index}",
                        )

                self.after_stage = replace_credential
                with self.assertRaises(AccessDenied):
                    write(routes)
                for key, rows in before.items():
                    pd.testing.assert_frame_equal(self.tables[key], rows)
                self.assertEqual(self.staging_attempts[-1], table)
                old_password = next_password
        self.assertEqual(self.staging_attempts, [table for table, _write in operations])

    def test_permission_change_after_staging_refuses_commit_and_new_login_uses_new_scope(self):
        routes = self.routes(self.sign_in())
        table = ClassroomTable.ATTENDANCE
        before = self.read_table(table)

        def change_scope():
            with self.manager.synchronized():
                teacher, backup = self.directory.records
                scoped = replace(teacher.account, student_ids=frozenset({OTHER_ID}))
                self.directory = replace(
                    self.directory, records=(replace(teacher, account=scoped), backup), revision="new-scope-at-commit",
                )

        self.after_stage = change_scope
        with self.assertRaises(AccessDenied):
            self.append_attendance(routes)
        self.assertEqual(self.staging_attempts, [table])
        pd.testing.assert_frame_equal(self.read_table(table), before)
        fresh = self.routes(self.sign_in())
        scoped = fresh.attendance.list_rows(fresh.context, table)
        self.assertEqual(scoped["student_id"].tolist(), [OTHER_ID])

    def test_real_pdf_gets_only_selected_student_and_old_selection_does_not_switch(self):
        first_handle = self.sign_in()
        first = self.routes(first_handle)
        with TemporaryDirectory(prefix="auth-session-pdf-") as temp:
            store = LocalPdfStore(Path(temp), serialize=self.manager.synchronized)
            pdf = self.pdf_route(first, store)
            first_target = self.select(first)
            pdf.issue(pdf.prepare(first_target))
            old = pdf.get(first_target)
            text = PdfReader(BytesIO(old.data)).pages[0].extract_text()
            self.assertIn("架空 花子", text)
            self.assertIn("Silver", text)
            self.assertNotIn("架空 太郎", text)

            second_handle = self.sign_in("Backup", BACKUP_PASSWORD, replacing=first_handle)
            second = self.routes(second_handle)
            with self.assertRaises(AccessDenied):
                pdf.get(first_target)
            with self.assertRaises(AccessDenied):
                self.select(second, SOURCE_ID)
            other_pdf = self.pdf_route(second, store)
            other_target = self.select(second, OTHER_ID)
            other_pdf.issue(other_pdf.prepare(other_target))
            new = other_pdf.get(other_target)
            text = PdfReader(BytesIO(new.data)).pages[0].extract_text()
            self.assertIn("架空 太郎", text)
            self.assertIn("Gold", text)
            self.assertNotIn("架空 花子", text)
            self.assertEqual(store.read(PdfKey(AREA, SOURCE_ID)).data, old.data)

    def test_logout_at_pdf_staging_preserves_previous_publication(self):
        handle = self.sign_in()
        routes = self.routes(handle)
        target = self.select(routes)
        key = PdfKey(AREA, SOURCE_ID)
        with TemporaryDirectory(prefix="auth-session-pdf-") as temp:
            store = LocalPdfStore(Path(temp), serialize=self.manager.synchronized)
            pdf = self.pdf_route(routes, store)
            issued = pdf.issue(pdf.prepare(target))
            previous = store.read(key)
            update = pdf.prepare(target)
            stage = achievement_pdf_store._stage

            def logout_after_stage(*args):
                staged = stage(*args)
                self.manager.logout(handle)
                return staged

            with patch.object(achievement_pdf_store, "_stage", side_effect=logout_after_stage) as staging:
                with self.assertRaises(AccessDenied):
                    pdf.update(update, issued)
            staging.assert_called_once()
            self.assertEqual(store.read(key), previous)
            self.assertEqual(list(Path(temp).glob("*.tmp")), [])
            with self.assertRaises(AccessDenied):
                pdf.get(target)
