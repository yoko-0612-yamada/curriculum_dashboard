"""One immutable override snapshot can serve a whole calendar render."""
from unittest.mock import Mock, patch

import pandas as pd

from .support import RegressionCase, Stopped


class OverrideReuseTests(RegressionCase):
    def setUp(self):
        super().setUp()
        self.empty = pd.DataFrame()
        self.students = pd.DataFrame([
            dict(student_id=sid, display_name=sid, is_active="true")
            for sid in ("A", "B")
        ])
        self.month = pd.DataFrame([
            dict(student_id="A", date="2026-12-06", slot="1", session_type="授業"),
            dict(student_id="A", date="2026-12-13", slot="1", session_type="自習"),
        ])

    def history(self, actions, note="手動"):
        return pd.DataFrame([
            dict(student_id="A", date="2026-12-13", slot="1", action=action,
                 session_type="授業", note=note)
            for action in actions
        ], index=[90 - i * 7 for i in range(len(actions))])

    def plan(self, history, day="2026-12-13", **kwargs):
        return self.call(
            "build_daily_plan_for_date", day, self.students, self.empty,
            self.month, history, self.empty, include_inactive=True, **kwargs,
        )

    def test_explicit_snapshot_reused_for_31_days(self):
        history = self.history(["キャンセル", "追加"])
        resolver = Mock(wraps=self.ns["resolve_schedule_override_history"])
        with patch.dict(self.ns, resolve_schedule_override_history=resolver):
            resolved = self.call("resolve_schedule_override_history", history)
            plans = [self.plan(history, day.date(), resolved_overrides_df=resolved)
                     for day in pd.date_range("2026-12-01", "2026-12-31")]
        self.assertEqual(resolver.call_count, 1)
        active = self.call("_active_plan_rows", pd.concat(plans, ignore_index=True))
        self.assertEqual(active["date"].tolist(), ["2026-12-06", "2026-12-13"])

    def test_calendar_display_and_warnings_reuse_prepared_students_and_timeslots(self):
        students = pd.DataFrame([
            dict(student_id=" 002 ", display_name=" 架空生徒A ", is_active="false"),
            dict(student_id="2", display_name="架空生徒B", is_active="true"),
        ])
        timeslots = pd.DataFrame([
            dict(weekday=" 日 ", slot="1.0", start=" 09:05 ", end=" 10:05 "),
            dict(weekday="日", slot="1", start="11:05", end="12:05"),
            dict(weekday="日", slot="2", start="13:05", end="14:05"),
        ])
        monthly = pd.DataFrame([
            dict(student_id="2", date="2026-12-06", slot="2", session_type="自習", source="固定"),
            dict(student_id="002", date="2026-12-13", slot="1", session_type="授業", source="固定"),
            dict(student_id="002", date="2026-12-13", slot="1.0", session_type="自習", source="手動"),
            dict(student_id="2", date="2026-12-13", slot="1", session_type="授業", source="固定"),
        ])
        history = pd.DataFrame([
            dict(student_id="2", date="2026-12-06", slot="2", action="時間変更",
                 session_type="授業", note="座席予約連携 R / 種別変更 / 自習→授業"),
            dict(student_id="2", date="2026-12-13", slot="1", action="キャンセル",
                 session_type="授業", note="座席予約連携 R / 元予定取消"),
        ])
        resolved = self.call("resolve_schedule_override_history", history)
        days = self.call("prepare_monthly_calendar_days", "2026-12-01", "2026-12-31",
                         monthly, resolved, {"confirmed_months": ["2026-12"], "confirmed_dates": []})
        originals = [frame.copy(deep=True) for frame in (students, timeslots, monthly, history, resolved)]

        def for_day(day, **kwargs):
            args = (day, students, self.empty, monthly, history, timeslots)
            return (
                self.call("build_daily_plan_for_date", *args, include_inactive=True,
                          prepared_calendar_day=days[day], **kwargs),
                self.call("schedule_duplicate_rows", *args, prepared_calendar_day=days[day], **kwargs),
            )

        sample_days = ("2026-12-06", "2026-12-13", "2026-12-20")
        expected = {day: for_day(day) for day in sample_days}
        original_plan_args = ("2026-12-13", students, self.empty, monthly, self.empty, timeslots)
        expected_original = self.call("build_daily_plan_for_date", *original_plan_args, include_inactive=True)
        prepared = Mock(wraps=self.ns["_prepare_daily_plan_inputs"])
        with patch.dict(self.ns, _prepare_daily_plan_inputs=prepared):
            context = self.call("_prepare_daily_plan_inputs", students, timeslots, include_inactive=True)
            base_students, active_ids, slot_times = context
            base_before = base_students.copy(deep=True)
            ids_before = active_ids.copy()
            times_before = slot_times.copy(deep=True)
            for day in sample_days:
                with self.subTest(day=day):
                    for new, old in zip(for_day(day, prepared_calendar_inputs=context), expected[day]):
                        pd.testing.assert_frame_equal(new, old)
            original_plan = self.call("build_daily_plan_for_date", *original_plan_args, include_inactive=True,
                                      prepared_calendar_inputs=context)
            pd.testing.assert_frame_equal(original_plan, expected_original)

        prepared.assert_called_once()
        pd.testing.assert_frame_equal(base_students, base_before)
        self.assertEqual(active_ids, ids_before)
        pd.testing.assert_frame_equal(slot_times, times_before)
        for new, old in zip((students, timeslots, monthly, history, resolved), originals):
            pd.testing.assert_frame_equal(new, old)

        moved, _ = expected["2026-12-06"]
        self.assertEqual(moved[["student_id", "session_type", "source"]].values.tolist(),
                         [["2", "授業", "schedule_overrides"]])
        display, warning = expected["2026-12-13"]
        self.assertEqual(display[display["student_id"].eq("2")]["override_status"].tolist(),
                         ["キャンセル"])
        active = self.call("_active_plan_rows", display)
        self.assertEqual(active[["student_id", "session_type", "source", "start"]].values.tolist(),
                         [["002", "自習", "手動", "09:05"]])
        self.assertEqual(warning[["student_id", "slot", "session_type", "start"]].values.tolist(),
                         [["002", "1", "授業", "09:05"], ["002", "1", "自習", "09:05"]])
        self.assertEqual(original_plan[original_plan["student_id"].eq("2")]["session_type"].tolist(), ["授業"])
        self.assertTrue(all(frame.empty for frame in expected["2026-12-20"]))

    def test_month_builder_resolves_once_without_explicit_snapshot(self):
        history = self.history(["キャンセル", "追加"])
        resolver = Mock(wraps=self.ns["resolve_schedule_override_history"])
        with patch.dict(self.ns, resolve_schedule_override_history=resolver):
            month = self.call("monthly_count_plan", 2026, 12, self.students,
                              self.month, history, self.empty)
        self.assertEqual(resolver.call_count, 1)
        self.assertEqual(len(self.call("_active_plan_rows", month)), 2)

    def test_daily_builder_resolves_once_for_seat_history(self):
        history = self.history(["追加", "キャンセル"], "座席予約連携 R / 追加")
        resolver = Mock(wraps=self.ns["resolve_schedule_override_history"])
        with patch.dict(self.ns, resolve_schedule_override_history=resolver):
            plan = self.plan(history)
        self.assertEqual(resolver.call_count, 1)
        self.assertTrue(self.call("_active_plan_rows", plan).empty)
        self.assertFalse(plan.empty, "Seat cancellation remains visible as history")

    def test_reuse_preserves_sequences_raw_indexes_and_input_frames(self):
        for actions, expected in [
            (["追加", "キャンセル"], 0),
            (["キャンセル", "追加"], 1),
            (["キャンセル", "追加", "キャンセル"], 0),
            (["追加", "キャンセル", "追加"], 1),
        ]:
            for note in ("手動", "座席予約連携 R / 追加"):
                with self.subTest(actions=actions, note=note):
                    history = self.history(actions, note)
                    raw_before = history.copy(deep=True)
                    resolved = self.call("resolve_schedule_override_history", history)
                    resolved_before = resolved.copy(deep=True)
                    direct = self.plan(history)
                    reused = self.plan(history, resolved_overrides_df=resolved)
                    pd.testing.assert_frame_equal(direct, reused)
                    self.assertEqual(len(self.call("_active_plan_rows", reused)), expected)
                    pd.testing.assert_frame_equal(history, raw_before)
                    pd.testing.assert_frame_equal(resolved, resolved_before)
                    self.assertEqual(list(resolved.index),
                                     [i for i in history.index if i in resolved.index])

    def test_empty_resolved_snapshot_is_not_recomputed(self):
        history = self.history([])
        resolved = self.call("resolve_schedule_override_history", history)
        resolver = Mock(wraps=self.ns["resolve_schedule_override_history"])
        with patch.dict(self.ns, resolve_schedule_override_history=resolver):
            direct = self.plan(history, resolved_overrides_df=resolved)
            month = self.call("monthly_count_plan", 2026, 12, self.students,
                              self.month, history, self.empty,
                              resolved_overrides_df=resolved)
        resolver.assert_not_called()
        self.assertEqual(len(direct), 1)
        self.assertEqual(len(month), 2)

    def test_new_snapshot_reflects_later_cancel_without_changing_previous(self):
        original = self.history(["キャンセル", "追加"])
        previous = self.call("resolve_schedule_override_history", original)
        updated = self.history(["キャンセル", "追加", "キャンセル"])
        current = self.call("resolve_schedule_override_history", updated)
        self.assertEqual(len(self.call("_active_plan_rows", self.plan(
            original, resolved_overrides_df=previous))), 1)
        self.assertTrue(self.call("_active_plan_rows", self.plan(
            updated, resolved_overrides_df=current)).empty)
        self.assertTrue(self.call("_active_plan_rows", self.plan(updated)).empty)
        self.assertEqual(len(original), 2)
        self.assertEqual(len(updated), 3)

    def test_active_replacement_stays_in_duplicate_guard_and_detection(self):
        history = self.history(["キャンセル", "追加"])
        resolved = self.call("resolve_schedule_override_history", history)
        resolver = Mock(wraps=self.ns["resolve_schedule_override_history"])
        with patch.dict(self.ns, resolve_schedule_override_history=resolver):
            with self.assertRaises(Stopped):
                self.call("require_unique_schedule_slot", "2026-12-13", "A", "1",
                          self.students, self.empty, self.empty, history, self.empty,
                          resolved_overrides_df=resolved)
            doubled = pd.concat([history, history.tail(1)], ignore_index=True)
            # Resolve a changed snapshot explicitly, never reuse the earlier one.
            resolved_doubled = self.call("resolve_schedule_override_history", doubled)
            duplicates = self.call("schedule_duplicate_rows", "2026-12-13",
                                   self.students, self.empty, self.empty,
                                   doubled, self.empty,
                                   resolved_overrides_df=resolved_doubled)
        self.assertEqual(resolver.call_count, 1)
        self.assertEqual(len(duplicates), 2)

    def test_transfer_snapshot_retains_source_cancel_and_active_destination(self):
        history = pd.DataFrame([
            dict(student_id="A", date="2026-12-13", slot="1", action="キャンセル",
                 session_type="自習", note="手動"),
            dict(student_id="A", date="2026-12-06", slot="1", action="キャンセル",
                 session_type="授業", note="月カレンダー手動振替 / 元予定取消"),
            dict(student_id="A", date="2026-12-13", slot="1", action="追加",
                 session_type="授業", note="月カレンダー手動振替 / 振替追加"),
        ], index=[12, 3, 27])
        resolved = self.call("resolve_schedule_override_history", history)
        self.assertEqual(resolved.index.tolist(), [3, 27])
        self.assertTrue(self.plan(history, "2026-12-06", resolved_overrides_df=resolved).empty)
        destination = self.plan(history, resolved_overrides_df=resolved)
        self.assertEqual(destination["session_type"].tolist(), ["授業"])
        self.assertEqual(len(history), 3)
