"""TECH MAP authorization through synthetic event and display transactions."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
import json
import unittest

import pandas as pd

from achievement_access import AchievementAccess, AchievementArea, AchievementTarget
from achievement_tech_map import TechMapDisplaySettings, TechMapDisplaySnapshot, TechMapExperience
from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningTable
import tech_map_events as events
from tech_map_settings import default_config
from .test_classroom_access import SyntheticTables, make_frame


DAY = date(2026, 1, 1)
NEXT_DAY = date(2026, 1, 2)
AREA = AchievementArea.TECH_MAP
TECH = LearningTable.TECH_EVENTS
SETTINGS_PERMISSION = Operation.MANAGE_ACHIEVEMENT_DISPLAY
PERMISSIONS = frozenset({Operation.READ, Operation.REGISTER, Operation.CORRECT, Operation.CANCEL, Operation.SAVE, SETTINGS_PERMISSION})


class DisplayTransaction:
    def __init__(self, store):
        self.store = store
        self.staged = None

    def read(self):
        return self.store.read()

    def replace(self, config):
        self.store.attempts += 1
        self.staged = TechMapDisplaySnapshot(deepcopy(config), f"revision-{self.store.attempts + 1}")
        if self.store.after_staging:
            self.store.after_staging()
        return self.staged.revision


class DisplayStore:
    def __init__(self):
        self.snapshot = TechMapDisplaySnapshot(default_config(), "revision-1")
        self.attempts = 0
        self.reads = 0
        self.after_staging = None

    def read(self):
        self.reads += 1
        return self.snapshot

    @contextmanager
    def transaction(self):
        transaction = DisplayTransaction(self)
        yield transaction
        if transaction.staged is not None:
            self.snapshot = transaction.staged


class TechMapAccessTests(unittest.TestCase):
    def setUp(self):
        self.subject = AuthenticatedSubject("synthetic-staff", "session-a")
        self.eligible = ("002", "2")
        self.authority = None
        self.generation = 0
        self.access = AccessControl(lambda: self.subject, lambda _account_id: self.authority)
        self.allow()
        self.outside = events.make_event("2", "python", "experienced", DAY, note="outside note")
        self.old_html = events.make_event("002", "html", "experienced", DAY)
        self.stamp = events.make_event("002", "python", events.COMPLETION, DAY)
        self.tables = SyntheticTables({
            LearningTable.STUDENTS: make_frame(("student_id", "display_name"), [("002", "First"), ("2", "Outside")]),
            LearningTable.COURSES: make_frame(("course_id",), [("C",)]),
            LearningTable.CURRICULUM_TASKS: make_frame(("course_id", "task_id", "student_id"), [
                ("C", "SHARED", ""), ("C", "002", "002"), ("C", "2", "2"),
            ]),
            TECH: pd.DataFrame([self.outside, self.old_html, self.stamp], columns=events.COLS),
        })
        self.achievement = AchievementAccess(self.access, self.tables.read_table, self.candidates, self.tables.transaction)
        self.display = DisplayStore()
        self.settings = TechMapDisplaySettings(self.access, self.display.read, self.display.transaction)
        self.tech = TechMapExperience(self.achievement, lambda reader: self.display.snapshot.config)

    def allow(self, permissions=PERMISSIONS, *, all_students=False, denied=()):
        self.generation += 1
        scope = StudentScope.ALL_STUDENTS if all_students else StudentScope.SELECTED_STUDENTS
        ids = frozenset() if all_students else frozenset({"002"})
        account = Account(self.subject.account_id, Role.INSTRUCTOR, True, scope, ids, denied_operations=frozenset(denied))
        self.authority = PermissionSnapshot(account, {Role.INSTRUCTOR: frozenset(permissions)}, f"revision-{self.generation}")
        self.context = self.access.current_context()

    def candidates(self, reader, area):
        self.assertIs(area, AREA)
        return tuple(student_id for student_id in reader(LearningTable.STUDENTS)["student_id"] if student_id in self.eligible)

    def target(self):
        return self.achievement.select(self.context, AREA, "002")

    def ledger(self):
        return self.tables.read_table(TECH)

    def test_experience_addition_preserves_outside_records_and_hides_free_text(self):
        saved = self.ledger()
        target = self.target()
        event_id = self.tech.record(
            target, "python", "experienced", DAY,
            source_course_id="C", source_task_ids=("SHARED", "002"), note="internal memo",
        )
        new = self.ledger()
        pd.testing.assert_frame_equal(new.iloc[:-1], saved)
        self.assertEqual(new.iloc[-1]["student_id"], "002")
        self.assertEqual(json.loads(new.iloc[-1]["source_task_ids"]), ["SHARED", "002"])
        self.assertEqual(new.iloc[-1]["note"], "internal memo")
        visible = self.tech.view(target, "python")
        self.assertEqual(visible["current_milestone"], "experienced")
        self.assertEqual([row["event_id"] for row in visible["history"]], [self.stamp["event_id"], event_id])
        for field in ("note", "reason", "recorded_by", "source_course_id", "source_task_ids"):
            self.assertNotIn(field, visible["history"][-1])
        with self.assertRaises(AccessDenied):
            self.tech.record(target, "python", "experienced", DAY)
        pd.testing.assert_frame_equal(self.ledger(), new)

    def test_correction_and_invalidation_append_latest_and_keep_historical_evidence(self):
        target = self.target()
        first = self.tech.record(target, "python", "intro_completed", DAY, source_course_id="C", source_task_ids=("002",))
        updated = self.tech.correct(target, first, NEXT_DAY, reason="date correction")
        before = self.ledger()
        with self.assertRaises(AccessDenied):
            self.tech.correct(target, first, DAY, reason="stale target")
        with self.assertRaises(AccessDenied):
            self.tech.invalidate(target, self.outside["event_id"], reason="outside target")
        self.tables.tables[LearningTable.CURRICULUM_TASKS] = self.tables.tables[LearningTable.CURRICULUM_TASKS].iloc[0:0]
        with self.assertRaises(AccessDenied):
            self.tech.correct(target, updated, DAY, reason="missing evidence")
        invalidation = self.tech.invalidate(target, updated, reason="retired evidence")
        final = self.ledger()
        pd.testing.assert_frame_equal(final.iloc[:-1], before)
        self.assertEqual(final.iloc[-1]["target_event_id"], updated)
        self.assertEqual(final.iloc[-1]["event_id"], invalidation)
        self.assertEqual(final.iloc[-1]["event_date"], NEXT_DAY.isoformat())
        self.assertEqual(json.loads(final.iloc[-1]["source_task_ids"]), ["002"])
        self.assertEqual(self.tech.view(target, "python")["current_milestone"], events.COMPLETION)
        with self.assertRaises(AccessDenied):
            self.tech.invalidate(target, invalidation, reason="already invalidated")

    def test_new_legacy_id_and_completion_stamp_changes_are_refused(self):
        target = self.target()
        for technology, milestone in (("html", "experienced"), ("css", "experienced"), ("python", events.COMPLETION)):
            with self.subTest(technology=technology, milestone=milestone), self.assertRaises(AccessDenied):
                self.tech.record(target, technology, milestone, DAY)
        with self.assertRaises(AccessDenied):
            self.tech.correct(target, self.stamp["event_id"], NEXT_DAY, reason="not an experience")
        with self.assertRaises(AccessDenied):
            self.tech.invalidate(target, self.stamp["event_id"], reason="not an experience")
        old = self.tech.correct(target, self.old_html["event_id"], NEXT_DAY, reason="legacy date correction")
        self.assertEqual(self.ledger().iloc[-1]["event_id"], old)
        self.assertEqual(self.ledger().iloc[-1]["technology_id"], "html")

    def test_exact_owner_and_current_candidate_are_required_for_view_and_write(self):
        for student_id in ("2", 2, " 002"):
            with self.subTest(student_id=student_id), self.assertRaises(AccessDenied):
                self.achievement.select(self.context, AREA, student_id)
        target = self.target()
        self.eligible = ("2",)
        with self.assertRaises(AccessDenied):
            self.tech.view(target, "python")
        with self.assertRaises(AccessDenied):
            self.tech.record(target, "python", "experienced", DAY)
        self.assertEqual(self.tables.replace_attempts, 0)

    def test_evidence_rejects_foreign_missing_duplicate_and_nonliteral_ids(self):
        target = self.target()
        cases = (("C", ("2",)), ("C", (2,)), ("C", ("002", "002")), (" C", ()), ("UNKNOWN", ()), ("", ("002",)))
        for course_id, task_ids in cases:
            with self.subTest(course_id=course_id, task_ids=task_ids), self.assertRaises(AccessDenied):
                self.tech.record(target, "python", "experienced", DAY, source_course_id=course_id, source_task_ids=task_ids)
        tasks = self.tables.tables[LearningTable.CURRICULUM_TASKS]
        self.tables.tables[LearningTable.CURRICULUM_TASKS] = pd.concat([tasks, tasks.iloc[[1]]], ignore_index=True)
        with self.assertRaises(AccessDenied):
            self.tech.record(target, "python", "experienced", DAY, source_course_id="C", source_task_ids=("002",))
        self.assertEqual(self.tables.replace_attempts, 0)

    def test_require_separate_permissions_for_view_register_correct_and_invalidate(self):
        self.allow({Operation.READ, Operation.REGISTER})
        target = self.target()
        first = self.tech.record(target, "python", "experienced", DAY)
        with self.assertRaises(AccessDenied):
            self.tech.correct(target, first, NEXT_DAY, reason="not granted")
        with self.assertRaises(AccessDenied):
            self.tech.invalidate(target, first, reason="not granted")
        self.allow({Operation.READ})
        target = self.target()
        self.assertEqual(self.tech.view(target, "python")["current_milestone"], "experienced")
        with self.assertRaises(AccessDenied):
            self.tech.record(target, "scratch", "experienced", DAY)
        self.allow({Operation.REGISTER})
        target = AchievementTarget(self.context, AREA, "002")
        with self.assertRaises(AccessDenied):
            self.tech.view(target, "python")

    def test_bad_display_config_and_future_date_never_stage_events(self):
        target = self.target()
        with self.assertRaises(AccessDenied):
            self.tech.record(target, "python", "experienced", date.today() + timedelta(days=1))
        self.display.snapshot = replace(self.display.snapshot, config={})
        with self.assertRaises(AccessDenied):
            self.tech.record(target, "python", "experienced", DAY)
        self.assertEqual(self.tables.replace_attempts, 0)

    def test_hidden_technology_does_not_remove_its_recording_permission(self):
        config = self.display.snapshot.config
        next(row for row in config["technologies"] if row["technology_id"] == "python")["include"] = False
        self.tech.record(self.target(), "python", "experienced", DAY)
        self.assertEqual(self.ledger().iloc[-1]["technology_id"], "python")

    def test_logout_after_ledger_staging_rolls_back(self):
        target = self.target()
        before = self.ledger()
        self.tables.after_staging = lambda: setattr(self, "subject", None)
        with self.assertRaises(AccessDenied):
            self.tech.record(target, "python", "experienced", DAY)
        self.assertEqual(self.tables.replace_attempts, 1)
        pd.testing.assert_frame_equal(self.ledger(), before)

    def test_display_mode_change_keeps_ids_labels_order_and_ledger(self):
        self.allow(all_students=True)
        old = self.settings.read(self.context)
        ledger = self.ledger()
        updated = self.settings.save_visibility(self.context, old.revision, {"python": False})
        result = deepcopy(old.config)
        result["config_version"] += 1
        next(row for row in result["technologies"] if row["technology_id"] == "python")["include"] = False
        self.assertEqual(updated.config, result)
        self.assertNotEqual(updated.revision, old.revision)
        self.assertEqual(self.display.snapshot, updated)
        self.assertEqual(self.settings.save_visibility(self.context, updated.revision, {"python": False}), updated)
        self.assertEqual(self.display.attempts, 1)
        updated.config["technologies"].clear()
        self.assertEqual(self.settings.read(self.context).config, result)
        pd.testing.assert_frame_equal(self.ledger(), ledger)

    def test_display_requires_all_scope_and_separate_permissions_before_read_or_save(self):
        cases = (
            (PERMISSIONS, False, ()),
            ({Operation.READ, Operation.SAVE}, True, ()),
            ({SETTINGS_PERMISSION}, True, ()),
            (PERMISSIONS, True, (SETTINGS_PERMISSION,)),
        )
        for permissions, all_students, denied in cases:
            with self.subTest(permissions=permissions, all_students=all_students, denied=denied):
                self.allow(permissions, all_students=all_students, denied=denied)
                with self.assertRaises(AccessDenied):
                    self.settings.read(self.context)
                with self.assertRaises(AccessDenied):
                    self.settings.save_visibility(self.context, "revision-1", {"python": False})
        self.assertEqual((self.display.reads, self.display.attempts), (0, 0))

    def test_display_rejects_stale_unknown_or_nonboolean_changes(self):
        self.allow(all_students=True)
        old = self.display.snapshot
        for revision, changes in (("stale", {"python": False}), (old.revision, {"new_id": False}), (old.revision, {"python": 1})):
            with self.subTest(revision=revision, changes=changes), self.assertRaises(AccessDenied):
                self.settings.save_visibility(self.context, revision, changes)
        self.assertEqual(self.display.attempts, 0)
        self.assertEqual(self.display.snapshot, old)

    def test_display_write_rolls_back_if_scope_changes_after_staging(self):
        self.allow(all_students=True)
        old = self.display.snapshot
        self.display.after_staging = self.allow
        with self.assertRaises(AccessDenied):
            self.settings.save_visibility(self.context, old.revision, {"python": False})
        self.assertEqual(self.display.attempts, 1)
        self.assertEqual(self.display.snapshot, old)
