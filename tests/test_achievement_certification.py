"""Run the certification boundary with synthetic students, events and permissions."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timezone
import unittest
from unittest.mock import patch

import pandas as pd

import certification_map
import certification_results
from achievement_access import AchievementAccess, AchievementArea
from achievement_certification import AchievementCertification
from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningTable


AREA = AchievementArea.CERTIFICATION_MAP
DAY = date(2025, 11, 3)
OTHER_DAY = date(2025, 11, 4)
PERMISSIONS = frozenset({
    Operation.READ, Operation.LIST, Operation.REGISTER, Operation.CORRECT, Operation.CANCEL,
})
EVENT_FIELDS = certification_results.COLS


class MemoryTransaction:
    def __init__(self, tables, read_hook):
        self.tables = tables.copy()
        self.staged = []
        self.read_hook = read_hook

    def read(self, table):
        self.read_hook(table)
        return self.tables[table].copy(deep=True)

    def replace(self, table, frame):
        self.tables[table] = frame.copy(deep=True)
        self.staged.append(table)


class AchievementCertificationTests(unittest.TestCase):
    def setUp(self):
        self.subject = AuthenticatedSubject("teacher-a", "session-a")
        self.account = Account("teacher-a", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002"}))
        self.snapshot = PermissionSnapshot(self.account, {Role.INSTRUCTOR: PERMISSIONS}, "r1")
        self.access = AccessControl(lambda: self.subject, lambda account_id: self.snapshot)
        self.candidates = ("002", "2")
        self.other_event = certification_results.make_record("2", "pken_2", OTHER_DAY)
        self.tables = {
            LearningTable.STUDENTS: pd.DataFrame(
                [("002", "対象生徒", "true"), ("2", "範囲外生徒", "true")],
                columns=("student_id", "display_name", "is_active"),
            ),
            LearningTable.EXAM_RESULTS: pd.DataFrame(
                [
                    ("002", "2", "合格", "2025/11/03", "合成・公開範囲外メモ", "未公開点数"),
                    ("002", "3", "不合格", "2025-11-03", "表示対象外の不合格", ""),
                    ("2", "1", "合格", "2025-11-04", "範囲外生徒のメモ", ""),
                ],
                columns=("student_id", "grade", "result", "pass_date", "memo", "score"),
            ),
            LearningTable.CERT_EVENTS: pd.DataFrame([self.other_event], columns=EVENT_FIELDS),
        }
        self.commit_tables = []
        self.fail_commit = False
        self.read_hook = lambda table: None
        self.achievement = AchievementAccess(self.access, self.read_table, self.candidate_ids, self.transaction)
        self.certification = AchievementCertification(self.achievement, self.status_display)

    def read_table(self, table):
        return self.tables[table].copy(deep=True)

    @contextmanager
    def transaction(self):
        tx = MemoryTransaction(self.tables, self.read_hook)
        yield tx
        if self.fail_commit:
            raise OSError("合成ストレージ障害")
        self.tables = tx.tables
        self.commit_tables.extend(tx.staged)

    def candidate_ids(self, reader, area):
        if area is not AREA:
            return ()
        roster = reader(LearningTable.STUDENTS)
        return tuple(sid for sid in self.candidates if roster["student_id"].eq(sid).sum() == 1)

    @staticmethod
    def status_display(students, day):
        return pd.DataFrame({"状態": "在籍", "状態確認": ""}, index=students.index)

    def target(self, sid="002"):
        return self.achievement.select(self.access.current_context(), AREA, sid)

    def view(self):
        return self.certification.review(self.target())

    def own_history(self):
        return self.view().history

    def assert_preserved(self, before):
        for table, frame in before.items():
            pd.testing.assert_frame_equal(self.tables[table], frame)

    def test_scoped_view_reuses_pass_rules_without_returning_raw_scratch_values(self):
        self.certification.register(self.target(), "pken_3", None)
        with patch.object(certification_map, "read_sources", side_effect=AssertionError("no file read")):
            data = self.view()
        self.assertEqual((data.student_id, data.display_name), ("002", "対象生徒"))
        self.assertEqual(
            [(card.certification_id, card.exam_date) for card in data.cards],
            [("scratch_silver", "2025-11-03"), ("pken_3", "")],
        )
        self.assertIsNone(data.cards[0].event_id)
        self.assertEqual(data.cards[1].event_id, data.history[0].event_id)
        for forbidden in ("公開範囲外メモ", "未公開点数", "範囲外生徒", self.other_event["event_id"]):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, repr(data))

    def test_candidate_filter_and_exact_student_id_deny_direct_selection(self):
        for candidate in ("2", " 002", 2):
            with self.subTest(candidate=candidate), self.assertRaises(AccessDenied):
                self.target(candidate)
        selected = self.target()
        self.candidates = ("2",)
        before = {table: self.read_table(table) for table in self.tables}
        with self.assertRaises(AccessDenied):
            self.certification.review(selected)
        with self.assertRaises(AccessDenied):
            self.certification.register(selected, "pken_3", DAY)
        self.assert_preserved(before)

    def test_registration_unknown_date_and_duplicate_keep_original_tables(self):
        scratch = self.read_table(LearningTable.EXAM_RESULTS)
        with patch.object(certification_results, "save", side_effect=AssertionError("no direct write")):
            self.certification.register(self.target(), "pken_3", None)
        row = self.own_history()[0]
        self.assertEqual((row.certification_id, row.action, row.exam_date), ("pken_3", "record", ""))
        before = {table: self.read_table(table) for table in self.tables}
        target = self.target()
        with self.assertRaises(AccessDenied):
            self.certification.register(target, "pken_3", DAY)
        with self.assertRaises(AccessDenied):
            self.certification.register(target, "pken_3", DAY, expected_event_id=row.event_id)
        self.assert_preserved(before)
        pd.testing.assert_frame_equal(self.tables[LearningTable.EXAM_RESULTS], scratch)
        self.assertEqual(self.tables[LearningTable.CERT_EVENTS].iloc[0].to_dict(), self.other_event)
        self.assertEqual(self.commit_tables, [LearningTable.CERT_EVENTS])

    def test_correction_is_noop_for_same_date_and_rejects_a_stale_head(self):
        self.certification.register(self.target(), "pken_3", DAY)
        registered = self.own_history()[0]
        self.certification.correct(self.target(), "pken_3", registered.event_id, DAY)
        self.assertEqual(self.own_history(), (registered,))
        self.assertEqual(self.commit_tables, [LearningTable.CERT_EVENTS])
        self.certification.correct(self.target(), "pken_3", registered.event_id, OTHER_DAY)
        first, latest = self.own_history()
        self.assertEqual(first, registered)
        self.assertEqual((latest.action, latest.exam_date, latest.target_event_id),
                         ("correction", "2025-11-04", registered.event_id))
        self.assertEqual(first.record_id, latest.record_id)
        with self.assertRaises(AccessDenied):
            self.certification.correct(self.target(), "pken_3", registered.event_id, None)
        self.assertEqual(self.own_history(), (first, latest))

    def test_cancellation_keeps_history_and_a_new_registration_checks_cancelled_head(self):
        self.certification.register(self.target(), "python_3", DAY)
        first = self.own_history()[0]
        self.certification.cancel(self.target(), "python_3", first.event_id)
        cancelled = self.own_history()[-1]
        self.assertEqual(cancelled.action, "cancellation")
        self.assertEqual(cancelled.record_id, first.record_id)
        self.assertEqual(cancelled.target_event_id, first.event_id)
        self.assertEqual(cancelled.exam_date, first.exam_date)
        self.assertNotIn("python_3", [card.certification_id for card in self.view().cards])
        with self.assertRaises(AccessDenied):
            self.certification.register(self.target(), "python_3", OTHER_DAY)
        self.certification.register(self.target(), "python_3", OTHER_DAY, expected_event_id=cancelled.event_id)
        original, history, new = self.own_history()
        self.assertEqual((original, history), (first, cancelled))
        self.assertNotEqual(new.record_id, first.record_id)

    def test_other_student_or_other_certification_event_cannot_be_reused(self):
        self.certification.register(self.target(), "pken_3", DAY)
        own = self.own_history()[0]
        before = {table: self.read_table(table) for table in self.tables}
        for cert, event in (("pken_2", self.other_event["event_id"]), ("pken_2", own.event_id)):
            with self.subTest(cert=cert, event=event), self.assertRaises(AccessDenied):
                self.certification.cancel(self.target(), cert, event)
        self.assert_preserved(before)

    def test_scratch_invalid_certificate_and_future_dates_are_rejected(self):
        before = {table: self.read_table(table) for table in self.tables}
        for cert, day in (
            ("scratch_silver", DAY), ("no_such_cert", DAY),
            ("pken_3", date(9999, 1, 1)), ("pken_3", datetime(2025, 11, 3, tzinfo=timezone.utc)),
        ):
            with self.subTest(cert=cert, day=day), self.assertRaises(AccessDenied):
                self.certification.register(self.target(), cert, day)
        self.assert_preserved(before)

    def test_read_and_three_writes_require_separate_current_permissions(self):
        before = {table: self.read_table(table) for table in self.tables}
        self.snapshot = replace(self.snapshot, policy={Role.INSTRUCTOR: PERMISSIONS - {Operation.READ}}, revision="no-read")
        with self.assertRaises(AccessDenied):
            self.target()
        self.snapshot = replace(self.snapshot, policy={Role.INSTRUCTOR: PERMISSIONS}, revision="full")
        self.certification.register(self.target(), "pken_3", DAY)
        first = self.own_history()[0]
        for permission, attempt in (
            (Operation.REGISTER, lambda target: self.certification.register(target, "python_3", DAY)),
            (Operation.CORRECT, lambda target: self.certification.correct(target, "pken_3", first.event_id, OTHER_DAY)),
            (Operation.CANCEL, lambda target: self.certification.cancel(target, "pken_3", first.event_id)),
        ):
            self.snapshot = replace(
                self.snapshot, policy={Role.INSTRUCTOR: PERMISSIONS - {permission}}, revision=permission.value,
            )
            with self.subTest(permission=permission), self.assertRaises(AccessDenied):
                attempt(self.target())
        self.assertEqual(self.own_history(), (first,))
        self.assert_preserved({key: value for key, value in before.items() if key is not LearningTable.CERT_EVENTS})

    def test_lost_candidate_or_session_during_save_does_not_append(self):
        before = {table: self.read_table(table) for table in self.tables}
        previous_subject = self.subject
        for cause in ("candidate", "session"):
            self.subject = previous_subject
            self.candidates = ("002", "2")
            target = self.target()

            def change_context(table):
                if table is LearningTable.CERT_EVENTS:
                    if cause == "candidate":
                        self.candidates = ("2",)
                    else:
                        self.subject = replace(previous_subject, session_generation="new-session")

            self.read_hook = change_context
            with self.subTest(cause=cause), self.assertRaises(AccessDenied):
                self.certification.register(target, "pken_3", DAY)
            self.assert_preserved(before)

    def test_transaction_failure_keeps_original_ledger_and_scratch(self):
        before = {table: self.read_table(table) for table in self.tables}
        self.fail_commit = True
        with self.assertRaises(AccessDenied):
            self.certification.register(self.target(), "pken_3", DAY)
        self.assert_preserved(before)

    def test_invalid_target_history_blocks_view_and_write_without_echoing_private_text(self):
        self.certification.register(self.target(), "pken_3", DAY)
        ledger = self.tables[LearningTable.CERT_EVENTS]
        ledger.loc[ledger["student_id"].eq("002"), "action"] = "非公開の不正値"
        before = {table: self.read_table(table) for table in self.tables}
        with self.assertRaises(AccessDenied) as raised:
            self.view()
        self.assertNotIn("非公開の不正値", str(raised.exception))
        with self.assertRaises(AccessDenied) as raised:
            self.certification.register(self.target(), "python_3", DAY)
        self.assertNotIn("非公開の不正値", str(raised.exception))
        self.assert_preserved(before)
