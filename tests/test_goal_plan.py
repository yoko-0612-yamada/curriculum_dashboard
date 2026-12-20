import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from goal_plan import (
    GoalItem, GoalPlan, LessonCapacity, active_goal, archive_goal, load_goal_state,
    next_goal_task, progress_status, remaining_lessons, save_goal_plan, save_goal_priority,
)


CURR = ("curriculum", "002", "2")
EXAM = ("kentei", "4", "2")
OMIT = ("kentei", "4", "002")
OTHER = ("kentei", "3", "2")
DEADLINE = date(2030, 3, 31)


class GoalPlanTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "goal_plans.json"

    def test_loading_initial_state_does_not_create_files(self):
        state = load_goal_state(self.path)
        self.assertFalse(self.path.exists())
        self.assertIsNone(active_goal(state, "002"))
        self.assertFalse(state.priorities)

    def test_own_plan_priority_reopens_and_artifacts_stay_separate(self):
        priorities = save_goal_priority(self.path, load_goal_state(self.path), EXAM, True)
        plan = GoalPlan("002", "3月に4級を受験", DEADLINE, (
            GoalItem(OMIT, "omit"), GoalItem(EXAM), GoalItem(CURR),
        ))
        save_goal_plan(self.path, priorities, plan, {CURR, EXAM, OMIT}, {})
        reopened = load_goal_state(self.path)
        self.assertEqual(reopened.priorities, {EXAM})
        self.assertEqual(active_goal(reopened, "002").items, plan.items)
        self.assertIsNone(active_goal(reopened, "2"))

        isolated_progress = progress_status("002", [], [
            {"student_id":"2", "grade":"4", "task_id":"2", "is_done":"true"},
        ])
        self.assertEqual(next_goal_task(active_goal(reopened, "002"), {CURR, EXAM, OMIT}, isolated_progress), EXAM)
        terminal = progress_status("002", [], [
            {"student_id":"002", "grade":"4", "task_id":"2", "is_done":"1"},
        ])
        self.assertEqual(next_goal_task(active_goal(reopened, "002"), {CURR, EXAM, OMIT}, terminal), CURR)
        self.assertEqual(load_goal_state(self.path), reopened)

    def test_progress_exact_kind_group_task_and_latest_attempt(self):
        current = progress_status("002", [
            {"student_id":"002", "course_id":"002", "task_id":"2", "is_done":"yes"},
            {"student_id":"002", "course_id":"2", "task_id":"2", "is_skip":"1"},
        ], [
            {"student_id":"002", "grade":"4", "task_id":"2", "is_done":"true"},
            {"student_id":"002", "grade":"4", "task_id":"2", "is_done":"false"},
            {"student_id":"002", "grade":"4", "task_id":"002", "is_skip":"true"},
            {"student_id":"002", "grade":"3", "task_id":"2", "is_done":True},
            {"student_id":"2", "grade":"4", "task_id":"2", "is_done":"true"},
        ])
        self.assertEqual(current, {CURR: "完了", ("curriculum", "2", "2"): "スキップ", OTHER: "完了", OMIT: "スキップ"})

    def test_completed_invalid_and_duplicate_new_plan_items_rejected(self):
        state = load_goal_state(self.path)
        for items, catalog, progress in [
            ((GoalItem(EXAM),), {EXAM}, {EXAM: "完了"}),
            ((GoalItem(EXAM, "omit"),), {EXAM}, {EXAM: "スキップ"}),
            ((GoalItem(EXAM),), {OTHER}, {}),
            ((GoalItem(EXAM), GoalItem(EXAM, "omit")), {EXAM}, {}),
        ]:
            with self.subTest(items=items, catalog=catalog, progress=progress):
                with self.assertRaises(ValueError):
                    save_goal_plan(self.path, state, GoalPlan("002", "4級", DEADLINE, items), catalog, progress)
                self.assertFalse(self.path.exists())

    def test_update_preserves_previous_decision_and_archive_ends_plan(self):
        original = GoalPlan("002", "旧目標", DEADLINE, (GoalItem(OMIT, "omit"),))
        state = save_goal_plan(self.path, load_goal_state(self.path), original, {OMIT}, {})
        edited = GoalPlan("002", "新目標", DEADLINE, (GoalItem(EXAM),))
        state = save_goal_plan(self.path, state, edited, {EXAM}, {})
        self.assertEqual(state.plans[0].items, original.items)
        self.assertEqual(active_goal(state, "002").goal, "新目標")
        state = archive_goal(self.path, state, "002")
        self.assertIsNone(active_goal(state, "002"))
        self.assertTrue(state.plans[-1].archived)
        self.assertEqual(state.plans[0].items, (GoalItem(OMIT, "omit"),))

    def test_old_revisions_and_failed_writes_never_replace_the_saved_state(self):
        stale = load_goal_state(self.path)
        state = save_goal_priority(self.path, stale, CURR, True)
        before = self.path.read_bytes()
        goal = GoalPlan("002", "4級", DEADLINE, (GoalItem(EXAM),))
        with self.assertRaises(OSError):
            save_goal_plan(self.path, stale, goal, {EXAM}, {})
        with patch.object(Path, "replace", side_effect=OSError("synthetic write error")):
            with self.assertRaises(OSError):
                save_goal_plan(self.path, state, goal, {EXAM}, {})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        saved = save_goal_plan(self.path, state, goal, {EXAM}, {})
        self.assertEqual(active_goal(saved, "002").items, (GoalItem(EXAM),))

    def test_corrupt_state_is_preserved_and_cannot_be_opened_as_new(self):
        self.path.write_text('{"version": 1, "priorities":[["kentei","4","2"]],"plans":[{}]}')
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            load_goal_state(self.path)
        self.assertEqual(self.path.read_bytes(), before)


def lesson(on, slot, **changes):
    return {"date": on, "student_id":"002", "slot":slot, "session_type":"授業"} | changes


class RemainingLessonsTests(unittest.TestCase):
    def test_count_exact_student_unique_slots_and_exclude_cancelled_and_selfstudy(self):
        rows = [
            lesson("2030-02-03", "1"), lesson("2030-02-03", "01"),
            lesson("2030-02-03", "2", reason="前月振替"),
            lesson("2030-02-04", "1", is_cancelled="true"),
            lesson("2030-02-05", "1", session_type="自習"),
            lesson("2030-02-06", "1", student_id="2"),
            lesson("2030-01-02", "1"), lesson("2030-04-02", "1"),
            lesson("2030-03-31", "2", action="取消"),
        ]
        result = remaining_lessons(
            "002", date(2030, 2, 1), DEADLINE, rows, confirmed_months={"2030-02", "2030-03"},
            monthly_contract=4, normalize_slot=lambda slot: str(int(slot)),
        )
        self.assertEqual(result, LessonCapacity(2, 0))

    def test_estimated_whole_month_only_and_saved_lessons_are_deducted(self):
        rows = [lesson("2030-01-25", "1"), lesson("2030-02-03", "2"), lesson("2030-03-01", "1")]
        result = remaining_lessons(
            "002", date(2030, 1, 21), date(2030, 3, 15), rows, confirmed_dates={"2030-02-03"},
            monthly_contract="3.0",
        )
        self.assertEqual(result, LessonCapacity(3, 2, ("2030-01", "2030-03")))

    def test_confirmed_zero_and_unset_contract(self):
        result = remaining_lessons("002", date(2030, 2, 1), DEADLINE, [], confirmed_months={"2030-02"})
        self.assertEqual(result, LessonCapacity(0, 0, ("2030-03",)))
        self.assertEqual(remaining_lessons("002", DEADLINE, date(2030, 3, 30), []), LessonCapacity(0, 0))


if __name__ == "__main__":
    unittest.main()
