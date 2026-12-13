"""Verify achievement target selection and write boundaries with synthetic data."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

import pandas as pd

from achievement_access import AchievementAccess, AchievementArea, AchievementUnavailable
from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningTable
from .test_classroom_access import SyntheticTables


AREA = AchievementArea.TECH_MAP
TABLE = LearningTable.TECH_EVENTS


class AchievementAccessTests(TestCase):
    def setUp(self):
        self.subject = AuthenticatedSubject("synthetic", "session-a")
        self.account = Account(
            "synthetic", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002", "NA"}),
        )
        self.permissions = PermissionSnapshot(self.account, {Role.INSTRUCTOR: frozenset(Operation)}, "permissions-a")
        self.access = AccessControl(lambda: self.subject, lambda _sid: self.permissions)
        self.roster_ids = {area: ("002", "2", "NA") for area in AchievementArea}
        self.store = SyntheticTables({
            LearningTable.STUDENTS: pd.DataFrame(
                [("002", "Visible learner"), ("2", "Out of scope"), ("NA", "Literal NA")],
                columns=("student_id", "display_name"),
            ),
            TABLE: pd.DataFrame(
                [("002", "event-old"), ("2", "other-event")],
                columns=("student_id", "event"),
            ),
        })
        self.read_table = Mock(side_effect=self.store.read_table)
        self.candidates = Mock(side_effect=lambda _reader, area: self.roster_ids[area])
        self.service = AchievementAccess(self.access, self.read_table, self.candidates, self.store.transaction)
        self.context = self.access.current_context()

    def select(self):
        return self.service.select(self.context, AREA, "002")

    def append(self, reader):
        frame = reader.read(TABLE)
        event = pd.DataFrame([("002", "event-new")], columns=frame.columns)
        return pd.concat([frame, event], ignore_index=True)

    def test_candidate_listing_search_and_aggregation_are_scoped(self):
        candidates = self.service.list_candidates(self.context, AREA)
        self.assertEqual([(row.student_id, row.display_name) for row in candidates], [
            ("002", "Visible learner"), ("NA", "Literal NA"),
        ])
        self.assertEqual(self.service.list_candidates(self.context, AREA, query="out of scope"), ())
        self.assertEqual(self.service.count_candidates(self.context, AREA), 2)

    def test_aggregate_and_list_require_separate_authority(self):
        self.permissions = replace(
            self.permissions, policy={Role.INSTRUCTOR: frozenset({Operation.AGGREGATE})}, revision="aggregate-only",
        )
        context = self.access.current_context()
        self.assertEqual(self.service.count_candidates(context, AREA), 2)
        with self.assertRaises(AccessDenied):
            self.service.list_candidates(context, AREA)

    def test_candidates_for_each_area_are_separate_without_auto_selection(self):
        self.roster_ids[AchievementArea.NEXT_STAGE] = ("NA",)
        self.assertEqual(self.service.list_candidates(self.context, AchievementArea.NEXT_STAGE)[0].student_id, "NA")
        with self.assertRaises(AccessDenied):
            self.service.select(self.context, AchievementArea.NEXT_STAGE, "002")
        self.roster_ids[AchievementArea.NEXT_STAGE] = ()
        self.assertEqual(self.service.list_candidates(self.context, AchievementArea.NEXT_STAGE), ())

    def test_exact_authorized_id_required_before_candidate_lookup(self):
        for wrong_id in ("2", 2, " 002", ""):
            with self.subTest(wrong_id=wrong_id), self.assertRaises(AccessDenied):
                self.service.select(self.context, AREA, wrong_id)
        self.read_table.assert_not_called()

    def test_target_disappearance_rejects_read_and_write_when_another_candidate_remains(self):
        target = self.select()
        self.roster_ids[AREA] = ("2", "NA")
        project, plan = Mock(), Mock()
        with self.assertRaises(AccessDenied):
            self.service.view(target, AREA, (TABLE,), project)
        with self.assertRaises(AccessDenied):
            self.service.append_event(target, AREA, Operation.REGISTER, plan)
        plan.assert_not_called()
        project.assert_not_called()
        self.assertEqual(self.store.replace_attempts, 0)
        self.assertEqual([entry.student_id for entry in self.service.list_candidates(self.context, AREA)], ["NA"])

    def test_projection_gets_only_target_rows_and_no_source_frame_attributes(self):
        self.store.tables[TABLE]["event"] = pd.Categorical(self.store.tables[TABLE]["event"])
        self.store.tables[TABLE].attrs["private"] = "other rows"
        own = self.service.view(self.select(), AREA, (TABLE,), lambda frames: frames[TABLE])
        self.assertEqual(own.values.tolist(), [["002", "event-old"]])
        self.assertNotIsInstance(own["event"].dtype, pd.CategoricalDtype)
        self.assertEqual(own.attrs, {})

    def test_wrong_area_and_unrelated_source_never_reach_projection(self):
        target = self.select()
        project = Mock()
        with self.assertRaises(AccessDenied):
            self.service.view(target, AchievementArea.CERTIFICATION_MAP, (LearningTable.CERT_EVENTS,), project)
        with self.assertRaises(AccessDenied):
            self.service.view(target, AREA, (LearningTable.EXAM_RESULTS,), project)
        project.assert_not_called()

    def test_result_withheld_if_candidate_is_removed_during_read(self):
        def project(_frames):
            self.roster_ids[AREA] = ("2", "NA")
            return "stale results"

        with self.assertRaises(AccessDenied):
            self.service.view(self.select(), AREA, (TABLE,), project)

    def test_read_permission_cannot_register_correct_or_cancel(self):
        self.permissions = replace(
            self.permissions, policy={Role.INSTRUCTOR: frozenset({Operation.READ})}, revision="read-only",
        )
        target = self.service.select(self.access.current_context(), AREA, "002")
        plan = Mock()
        for operation in (Operation.REGISTER, Operation.CORRECT, Operation.CANCEL):
            with self.subTest(operation=operation), self.assertRaises(AccessDenied):
                self.service.append_event(target, AREA, operation, plan)
        plan.assert_not_called()

    def test_logout_stop_or_revision_change_disables_old_target(self):
        target = self.select()
        subject, permissions = self.subject, self.permissions
        for change in ("logout", "stopped", "revision", "new session"):
            self.subject, self.permissions = subject, permissions
            if change == "logout":
                self.subject = None
            elif change == "stopped":
                self.permissions = replace(self.permissions, account=replace(self.account, active=False))
            elif change == "revision":
                self.permissions = replace(self.permissions, revision="permissions-new")
            else:
                self.subject = replace(subject, session_generation="session-b")
            with self.subTest(change=change), self.assertRaises(AccessDenied):
                self.service.append_event(target, AREA, Operation.REGISTER, self.append)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_append_requires_a_bound_owner_and_unchanged_historical_prefix(self):
        before = self.store.read_table(TABLE)

        def append_wrong_student(reader):
            frame = self.append(reader)
            frame.loc[frame.index[-1], "student_id"] = "2"
            return frame

        def rewrite_old_history(reader):
            frame = self.append(reader)
            frame.loc[frame.index[0], "event"] = "rewritten"
            return frame

        for plan in (append_wrong_student, rewrite_old_history):
            with self.subTest(plan=plan), self.assertRaises(AchievementUnavailable):
                self.service.append_event(self.select(), AREA, Operation.REGISTER, plan)
        pd.testing.assert_frame_equal(self.store.read_table(TABLE), before)
        self.assertEqual(self.store.replace_attempts, 0)

    def test_event_append_preserves_other_rows_and_aborts_after_staging_on_revocation(self):
        target = self.select()
        self.service.append_event(target, AREA, Operation.REGISTER, self.append)
        after = self.store.read_table(TABLE)
        self.assertEqual(after.values.tolist(), [["002", "event-old"], ["2", "other-event"], ["002", "event-new"]])
        self.store.after_staging = lambda: setattr(self, "subject", None)
        with self.assertRaises(AccessDenied):
            self.service.append_event(target, AREA, Operation.CORRECT, self.append)
        pd.testing.assert_frame_equal(self.store.read_table(TABLE), after)

    def test_target_removed_after_staging_aborts_without_touching_other_rows(self):
        target = self.select()
        before = self.store.read_table(TABLE)
        self.store.after_staging = lambda: self.roster_ids.update({AREA: ("2", "NA")})
        with self.assertRaises(AccessDenied):
            self.service.append_event(target, AREA, Operation.REGISTER, self.append)
        self.assertEqual(self.store.replace_attempts, 1)
        pd.testing.assert_frame_equal(self.store.read_table(TABLE), before)
