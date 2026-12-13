"""NEXT STAGE authority and replay checks with only in-memory synthetic rows."""

from contextlib import contextmanager
from dataclasses import replace
import json
import unittest

import pandas as pd

from achievement_access import AchievementAccess, AchievementArea
from achievement_next_stage import NextStageAccess
from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningTable
import next_stage


_AREA = AchievementArea.NEXT_STAGE
_LEDGER = LearningTable.NEXT_STAGE


def answers(*, day="2025-04-03", free_text="Synthetic learner idea"):
    return {
        "answered_date": day,
        "q1_status": "answered",
        "q1_answers": json.dumps([{"answer_id": "python", "interest_level": 0}]),
        "q2_status": "unanswered",
        "q2_answers": "[]",
        "q3_status": "not_asked",
        "q3_answers": "[]",
        "q4_status": "answered",
        "q4_memo": free_text,
        "q5_status": "not_asked",
        "q5_memo": "",
    }


def old_response(student_id, event_id, teacher_note):
    row = dict.fromkeys(next_stage.COLS, "")
    row.update(
        response_id=event_id, session_id=event_id, student_id=student_id,
        recorded_at="2025-04-03T08:00:00+09:00", questionnaire_version=next_stage.VERSION,
        schema_version="1", recorded_by="synthetic-staff", teacher_memo=teacher_note,
        **answers(free_text=f"Private response for {event_id}"),
    )
    return row


class SyntheticTransaction:
    def __init__(self, store):
        self.store = store
        self.pending = {}

    def read(self, table):
        return self.store.read(table)

    def replace(self, table, frame):
        self.store.stage_attempts += 1
        self.pending[table] = frame.copy(deep=True)
        if self.store.after_staging is not None:
            self.store.after_staging()


class SyntheticStore:
    def __init__(self):
        self.rows = {
            _LEDGER: pd.DataFrame.from_records(
                [old_response("002", "allowed-first", "Private teacher note"),
                 old_response("2", "outside-first", "Outside teacher note")],
                columns=next_stage.COLS,
            ),
            LearningTable.STUDENTS: pd.DataFrame.from_records(
                [
                    ("002", "Learner Zero", "true", "true"),
                    ("2", "Learner Outside", "true", "true"),
                    ("NA", "Learner Literal", "true", "true"),
                    ("INELIGIBLE", "Learner Unavailable", "false", "false"),
                ],
                columns=["student_id", "display_name", "present", "candidate"],
            ),
        }
        self.stage_attempts = 0
        self.after_staging = None

    def read(self, table):
        return self.rows[table].copy(deep=True)

    @contextmanager
    def transaction(self):
        transaction = SyntheticTransaction(self)
        yield transaction
        self.rows.update(transaction.pending)


def candidates(read, area):
    if area is not _AREA:
        raise ValueError("Unexpected area")
    roster = read(LearningTable.STUDENTS)
    return tuple(roster.loc[roster["candidate"].eq("true"), "student_id"])


def eligible(read):
    roster = read(LearningTable.STUDENTS)
    return tuple(roster.loc[roster["present"].eq("true"), "student_id"])


class NextStageAccessTests(unittest.TestCase):
    def setUp(self):
        self.store = SyntheticStore()
        self.subject = AuthenticatedSubject("synthetic-teacher", "session-one")
        account = Account(
            "synthetic-teacher", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS,
            frozenset({"002", "NA", "INELIGIBLE"}),
        )
        self.permissions = PermissionSnapshot(account, {Role.INSTRUCTOR: frozenset(Operation)}, "revision-one")
        self.auth = AccessControl(lambda: self.subject, lambda _account_id: self.permissions)
        self.access = AchievementAccess(self.auth, self.store.read, candidates, self.store.transaction)
        self.feature = NextStageAccess(self.access, eligible)
        self.context = self.auth.current_context()
        self.target = self.access.select(self.context, _AREA, "002")

    def response(self, response_id):
        rows = self.store.read(_LEDGER)
        return rows.loc[rows["response_id"].eq(response_id)].iloc[0]

    def test_metadata_excludes_payloads_and_outside_history(self):
        for action in (
            self.feature.conversations(self.target), self.feature.revisions(self.target, "allowed-first"),
        ):
            self.assertEqual(action["student_id"].tolist(), ["002"])
            self.assertEqual(action["response_id"].tolist(), ["allowed-first"])
            self.assertEqual(set(action.columns), {
                "response_id", "session_id", "student_id", "answered_date",
                "recorded_at", "questionnaire_version", "event",
            })
        self.assertTrue(self.feature.revisions(self.target, "outside-first").empty)
        for student_id in ("2", 2, " 002", "INELIGIBLE"):
            with self.subTest(student_id=student_id):
                with self.assertRaises(AccessDenied):
                    self.access.select(self.context, _AREA, student_id)

    def test_registers_literal_id_and_same_request_is_idempotent(self):
        target = self.access.select(self.context, _AREA, "NA")
        before = self.store.read(_LEDGER)
        form = answers()
        self.feature.register(target, "new-attempt", form)
        self.feature.register(target, "new-attempt", form)
        stored = self.response("new-attempt")
        self.assertEqual(stored["student_id"], "NA")
        self.assertEqual(stored["q4_memo"], form["q4_memo"])
        self.assertEqual(stored["teacher_memo"], "")
        pd.testing.assert_frame_equal(self.store.read(_LEDGER).iloc[:len(before)], before)
        self.assertEqual(self.store.stage_attempts, 1)
        with self.assertRaises(AccessDenied):
            self.feature.register(target, "new-attempt", answers(free_text="Different"))

    def test_rejects_teacher_fields_and_malformed_answer_states(self):
        before = self.store.read(_LEDGER)
        for form in (
            {**answers(), "teacher_memo": "Should be rejected"},
            {**answers(), "recorded_by": "Should be rejected"},
            {**answers(), "q1_status": "unanswered"},
            {**answers(), "answered_date": "2200-01-01"},
        ):
            with self.subTest(form=form):
                with self.assertRaises(AccessDenied):
                    self.feature.register(self.target, "invalid-event", form)
        with self.assertRaises(AccessDenied):
            self.feature.correct(
                self.target, "invalid-correction", "allowed-first",
                {**answers(), "teacher_memo": ""}, reason="Correction",
            )
        pd.testing.assert_frame_equal(self.store.read(_LEDGER), before)
        self.assertEqual(self.store.stage_attempts, 0)

    def test_corrects_latest_response_preserving_existing_notes_and_other_students(self):
        before = self.store.read(_LEDGER)
        self.feature.correct(self.target, "correction", "allowed-first", answers(), reason="Recording correction")
        self.feature.correct(self.target, "correction", "allowed-first", answers(), reason="Recording correction")
        corrected = self.response("correction")
        self.assertEqual(corrected["teacher_memo"], "Private teacher note")
        self.assertEqual(corrected["q4_memo"], "Synthetic learner idea")
        self.assertEqual(corrected["session_id"], "allowed-first")
        self.assertEqual(corrected["supersedes_response_id"], "allowed-first")
        pd.testing.assert_frame_equal(self.store.read(_LEDGER).iloc[:len(before)], before)
        self.assertEqual(self.store.stage_attempts, 1)
        self.assertEqual(self.feature.conversations(self.target)["response_id"].tolist(), ["correction"])

    def test_stale_and_foreign_response_ids_cannot_be_corrected_or_invalidated(self):
        self.feature.correct(self.target, "first-correction", "allowed-first", answers(), reason="Correction")
        before = self.store.read(_LEDGER)
        for response_id in ("allowed-first", "outside-first", "nonexistent"):
            with self.subTest(response_id=response_id):
                with self.assertRaises(AccessDenied):
                    self.feature.correct(self.target, "bad-fix", response_id, answers(), reason="Correction")
                with self.assertRaises(AccessDenied):
                    self.feature.invalidate(self.target, "bad-cancel", response_id, reason="Invalidation")
        pd.testing.assert_frame_equal(self.store.read(_LEDGER), before)
        self.assertEqual(self.store.stage_attempts, 1)

    def test_invalidation_archives_entire_chain_and_never_copies_response_content(self):
        self.feature.correct(self.target, "first-correction", "allowed-first", answers(), reason="Correction")
        before = self.store.read(_LEDGER)
        self.feature.invalidate(self.target, "archived", "first-correction", reason="Correction no longer applies")
        self.feature.invalidate(self.target, "archived", "first-correction", reason="Correction no longer applies")
        self.assertTrue(self.feature.conversations(self.target).empty)
        chain = self.feature.revisions(self.target, "allowed-first")
        self.assertEqual(chain["event"].tolist(), ["registration", "correction", "invalidation"])
        self.assertNotIn("correction_reason", chain.columns)
        event = self.response("archived")
        self.assertEqual(event["teacher_memo"], "")
        self.assertEqual(event["q4_memo"], "")
        pd.testing.assert_frame_equal(self.store.read(_LEDGER).iloc[:len(before)], before)
        self.assertEqual(self.store.stage_attempts, 2)
        with self.assertRaises(AccessDenied):
            self.feature.correct(self.target, "after-archive", "first-correction", answers(), reason="Correction")

    def test_new_registration_rechecks_enrollment_and_retired_history_stays_available(self):
        roster = self.store.rows[LearningTable.STUDENTS]
        roster.loc[roster["student_id"].eq("002"), "present"] = "false"
        with self.assertRaises(AccessDenied):
            self.feature.register(self.target, "new-retired", answers())
        self.feature.correct(self.target, "retired-correction", "allowed-first", answers(), reason="Correction")
        self.feature.invalidate(self.target, "retired-invalidation", "retired-correction", reason="Invalidation")
        self.assertEqual(self.store.stage_attempts, 2)

    def test_read_permission_cannot_write_and_revoked_authority_cannot_replay(self):
        self.feature.register(self.target, "saved", answers())
        self.permissions = replace(
            self.permissions, revision="read-only", policy={Role.INSTRUCTOR: frozenset({Operation.READ})},
        )
        context = self.auth.current_context()
        read_target = self.access.select(context, _AREA, "002")
        self.assertEqual(len(self.feature.conversations(read_target)), 2)
        with self.assertRaises(AccessDenied):
            self.feature.register(read_target, "saved", answers())
        with self.assertRaises(AccessDenied):
            self.feature.correct(read_target, "fix", "saved", answers(), reason="Correction")
        with self.assertRaises(AccessDenied):
            self.feature.invalidate(read_target, "cancel", "saved", reason="Invalidation")
        self.assertEqual(self.store.stage_attempts, 1)

    def test_candidate_change_rejects_previously_bound_targets(self):
        roster = self.store.rows[LearningTable.STUDENTS]
        roster.loc[roster["student_id"].eq("002"), "candidate"] = "false"
        with self.assertRaises(AccessDenied):
            self.feature.conversations(self.target)
        with self.assertRaises(AccessDenied):
            self.feature.register(self.target, "stale-target", answers())
        self.assertEqual(self.store.stage_attempts, 0)

    def test_revocation_after_staging_leaves_entire_ledger_unchanged(self):
        before = self.store.read(_LEDGER)

        def revoke():
            self.permissions = replace(self.permissions, revision="second-revision")

        self.store.after_staging = revoke
        with self.assertRaises(AccessDenied):
            self.feature.invalidate(self.target, "staged", "allowed-first", reason="Invalidation")
        self.assertEqual(self.store.stage_attempts, 1)
        pd.testing.assert_frame_equal(self.store.read(_LEDGER), before)
