"""Calendar regressions using only temporary files and synthetic schedules."""
import json
from datetime import date, timedelta
import unittest

import pandas as pd
from streamlit.testing.v1 import AppTest

from .support import RegressionCase


class CalendarFixedScheduleTests(RegressionCase):
    def test_manual_monthly_add_preserves_unconfirmed_weekly_rows(self):
        monday = "2026-10-05"
        next_monday = "2026-10-12"
        students = pd.DataFrame([
            dict(student_id=sid, display_name=sid, is_active="true")
            for sid in ("002", "2", "ADDED")
        ])
        weekly = pd.DataFrame([
            dict(student_id="002", weekday="月", slot="1", session_type="授業",
                 week_pattern="第1・第3", note="固定メモ"),
            dict(student_id="2", weekday="月", slot="2", session_type="授業",
                 week_pattern="毎週"),
        ])
        new_row = dict(date=monday, student_id="ADDED", slot="2",
                       session_type="授業", reason="通常", note="単発")
        saved = pd.DataFrame([dict(new_row, date="2026-11-03", note="別月")])
        empty = pd.DataFrame(columns=self.ns["MONTHLY_SCHEDULE_COLS"])

        staged = self.call("append_monthly_calendar_plan", saved, new_row, students, weekly, empty)
        result = staged.set_index(["date", "student_id", "slot"])
        self.assertEqual(set(result.index), {
            (monday, "002", "1"), (monday, "2", "2"),
            (monday, "ADDED", "2"), ("2026-11-03", "ADDED", "2"),
        })
        self.assertEqual(result.loc[(monday, "002", "1"), "note"], "固定メモ")
        self.assertEqual(result.loc[("2026-11-03", "ADDED", "2"), "note"], "別月")
        self.assertEqual(saved["date"].tolist(), ["2026-11-03"])

        self.call("save_monthly_schedule_with_confirmation", staged)
        confirmation = json.loads(self.ns["MONTHLY_SCHEDULE_CONFIRMATION_JSON"].read_text())
        self.assertIn(monday, confirmation["confirmed_dates"])
        self.assertNotIn(next_monday, confirmation["confirmed_dates"])
        for day, expected in [(monday, {"002", "2", "ADDED"}), (next_monday, {"2"})]:
            with self.subTest(day=day):
                effective = self.call("build_daily_plan_for_date", day, students, weekly,
                                      staged, empty, empty)
                self.assertEqual(set(effective["student_id"]), expected)

    def test_add_to_confirmed_empty_day_never_restores_weekly_rows(self):
        day = "2026-10-05"
        self.ns["MONTHLY_SCHEDULE_CONFIRMATION_JSON"].write_text(json.dumps(
            {"version": 1, "confirmed_months": ["2026-10"], "confirmed_dates": []}
        ))
        students = pd.DataFrame([
            dict(student_id=sid, display_name=sid, is_active="true")
            for sid in ("REGULAR", "ADDED")
        ])
        weekly = pd.DataFrame([
            dict(student_id="REGULAR", weekday="月", slot="1", session_type="授業"),
        ])
        addition = dict(date=day, student_id="ADDED", slot="1", session_type="授業")
        empty = pd.DataFrame(columns=self.ns["MONTHLY_SCHEDULE_COLS"])

        staged = self.call("append_monthly_calendar_plan", empty, addition, students, weekly, empty)

        self.assertEqual(staged["student_id"].tolist(), ["ADDED"])


class CalendarSingleAddUiTests(unittest.TestCase):
    def setUp(self):
        from .test_progress_ui import ProgressUiTests

        self.fixture = ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.write("students.csv", [
            dict(student_id=sid, display_name=name, is_active="true", number_of_times="4")
            for sid, name in [("002", "固定A（架空）"), ("2", "固定B（架空）"), ("03", "追加C（架空）")]
        ])

    def launch(self, day):
        self.app = AppTest.from_file(str(self.fixture.app), default_timeout=40)
        self.app.session_state["auth_ok"] = True
        self.app.run()
        self.assert_app_ok()
        self.go("カレンダー")
        self.app.number_input(key="monthly_schedule_year").set_value(day.year)
        self.app.number_input(key="monthly_schedule_month").set_value(day.month).run()
        self.assert_app_ok()
        self.app.button(key=f"monthly_week_open_{day.year}_{day.month}_open_all").click().run()
        self.assert_app_ok()

    def go(self, page):
        self.app.button(key=f"app_nav_{page}").click().run()
        self.assert_app_ok()

    def assert_app_ok(self):
        self.assertFalse(self.app.exception, [e.message for e in self.app.exception])

    def csv(self, name):
        return pd.read_csv(self.fixture.data / name, dtype=str, keep_default_na=False)

    def test_add_one_from_the_day_and_keep_weekly_lessons_visible_in_attendance(self):
        today = date.today()
        weekday = "月火水木金土日"[today.weekday()]
        other_day = today + timedelta(days=1)
        key = f"monthly_open_add_for_day_{today.isoformat()}"
        self.fixture.write("student_schedule.csv", [
            dict(student_id="002", weekday=weekday, slot="1", session_type="授業"),
            dict(student_id="2", weekday=weekday, slot="2", session_type="授業"),
        ])
        self.fixture.write("timeslots.csv", [
            dict(weekday=weekday, slot=1, start="15:00", end="16:00"),
            dict(weekday=weekday, slot=2, start="16:00", end="17:00"),
        ])
        self.fixture.write("schedule_overrides.csv", [
            dict(date=other_day.isoformat(), student_id="002", slot="1", action="追加",
                 session_type="授業", note="別日の既存予定"),
        ])
        preserved_files = [self.fixture.data / name for name in [
            "student_schedule.csv", "monthly_schedule.csv", "seat_assignments.csv", "attendance_log.csv",
        ]]
        before = {path: path.read_bytes() for path in preserved_files}
        self.launch(today)

        self.assertEqual(self.app.button(key=key).label, "この日に追加")
        self.app.button(key=key).click().run()
        self.assert_app_ok()
        self.assertTrue(any("この日に追加" in str(dialog.proto) for dialog in self.app.get("dialog")))
        self.assertEqual(self.daily_kind().value, "授業")
        self.submit_daily_add(key)

        self.assertEqual({path: path.read_bytes() for path in preserved_files}, before)
        self.assertFalse((self.fixture.data / "monthly_schedule_confirmation.json").exists())
        rows = self.csv("schedule_overrides.csv").set_index(["date", "student_id", "slot"])
        self.assertEqual(set(rows.index), {
            (today.isoformat(), "03", "2"), (other_day.isoformat(), "002", "1"),
        })
        self.assertEqual(rows.loc[(other_day.isoformat(), "002", "1"), "note"], "別日の既存予定")
        self.assertEqual(rows.loc[(today.isoformat(), "03", "2"), "session_type"], "授業")
        override_path = self.fixture.data / "schedule_overrides.csv"
        after = override_path.read_bytes()
        self.app.button(key=key).click().run()
        self.assert_app_ok()
        self.submit_daily_add(key)
        self.assertTrue(any("重複" in error.value for error in self.app.error))
        self.assertEqual(override_path.read_bytes(), after)
        self.go("出席")
        controls = {button.key for button in self.app.button}
        self.assertTrue({f"att_details_{today.isoformat()}_{sid}" for sid in ("002", "2", "03")} <= controls)
        self.assertFalse(any(str(key).startswith("att_save_") for key in controls))

    def test_self_study_on_the_chosen_day_is_not_counted_as_a_lesson(self):
        target = date(2026, 10, 5)
        key = f"monthly_open_add_for_day_{target.isoformat()}"
        self.fixture.write("monthly_schedule.csv", [
            dict(date=target.isoformat(), student_id="03", slot="1", session_type="授業", reason="通常"),
        ])
        self.launch(target)
        self.assertFalse({"授業を追加", "自習を追加"} & {button.label for button in self.app.button})

        self.app.button(key=key).click().run()
        self.assert_app_ok()
        self.assertTrue(any("2026/10/05 の予定" in item.value for item in self.app.markdown))
        self.assertEqual(self.daily_kind().options, ["授業", "自習"])
        self.assertEqual(self.daily_kind().value, "授業")
        self.daily_kind().set_value("自習")
        self.submit_daily_add(key)

        saved = self.csv("schedule_overrides.csv")
        self.assertEqual(saved[["date", "student_id", "slot", "session_type"]].to_dict("records"), [
            dict(date=target.isoformat(), student_id="03", slot="2", session_type="自習"),
        ])
        self.assertTrue(any("授業1 / 自習1" in toggle.label for toggle in self.app.toggle))
        counts = next(item.value for item in self.app.dataframe if "予定授業回数" in item.value).set_index("生徒")
        self.assertEqual(counts.loc["追加C（架空）", "予定授業回数"], 1)

        override_path = self.fixture.data / "schedule_overrides.csv"
        before = override_path.read_bytes()
        self.app.button(key=key).click().run()
        self.assert_app_ok()
        self.assertEqual(self.daily_kind().value, "授業")
        self.submit_daily_add(key)
        self.assertTrue(any("重複" in error.value for error in self.app.error))
        self.assertEqual(override_path.read_bytes(), before)

        upper = self.app.button(key="monthly_open_add_dialog_2026_10")
        self.assertIn("新しい予定", upper.label)
        upper.click().run()
        self.assert_app_ok()
        self.assertTrue(any("新規予定を一覧へ追加" in button.label for button in self.app.button))

    def daily_kind(self):
        return next(w for w in self.app.radio if w.label == "種別")

    def submit_daily_add(self, button_key):
        next(w for w in self.app.selectbox if w.label == "追加する生徒").set_value("03")
        next(w for w in self.app.selectbox if w.label == "追加するコマ").set_value("2")
        # Keep the same form identity when AppTest simulates the fragment by rerunning the whole script.
        self.app.session_state["monthly_single_add_opening"] -= 1
        self.app.button(key=button_key).click()
        next(w for w in self.app.button if w.label == "この1件を保存").click().run()
        self.assert_app_ok()

    def pick_monthly_row(self, text):
        button = next(w for w in self.app.button
                      if str(w.key).startswith("monthly_calendar_pick_") and text in w.proto.help)
        button.click().run()
        self.assert_app_ok()
        return button.key

    def test_calendar_cards_keep_slot_order_and_open_the_original_rows(self):
        self.fixture.write("monthly_schedule.csv", [
            dict(date=day, student_id=student, slot=slot, session_type=kind, reason="通常")
            for day, student, slot, kind in [
                ("2026-10-05", "2", "2", "授業"),
                ("2026-10-06", "03", "2", "授業"),
                ("2026-10-05", "002", "10", "授業"),
                ("2026-10-05", "002", "2", "授業"),
                ("2026-10-19", "03", "2", "授業"),
                ("2026-10-19", "03", "2", "自習"),
                ("2026-09-30", "2", "2", "授業"),
            ]
        ])
        schedule_path = self.fixture.data / "monthly_schedule.csv"
        before = schedule_path.read_bytes()
        self.app = AppTest.from_file(str(self.fixture.app), default_timeout=40)
        state = self.app.session_state
        state["auth_ok"] = True
        state["page_state"] = "管理（入力）"
        state["monthly_schedule_year"] = 2026
        state["monthly_schedule_month"] = 10
        state["monthly_view_mode_2026_10"] = "📅 編集"
        for week in range(1, 6):
            state[f"monthly_week_open_2026_10_{week}"] = week == 2
        self.app.run()
        self.assert_app_ok()

        def cards():
            return [button for button in self.app.button
                    if str(button.key).startswith("monthly_calendar_pick_")]

        first_week = cards()
        first_week_names = ["固定A（架空）", "固定B（架空）", "追加C（架空）", "固定A（架空）"]
        self.assertEqual([card.proto.help for card in first_week],
                         [f"{name}の予定を選択" for name in first_week_names])
        self.assertTrue(any("2026-10-19 / 03 / 2コマ" in warning.value for warning in self.app.warning))

        first_week[2].click().run()
        self.assert_app_ok()
        self.assertEqual(state["monthly_sidebar_edit_date_2026_10"], date(2026, 10, 6))
        self.assertEqual(state["monthly_sidebar_edit_slot_2026_10"], "2")
        self.assertEqual(state["monthly_sidebar_update_target_2026_10"], 1)
        self.assertTrue(any("予定を編集" in str(dialog.proto) for dialog in self.app.get("dialog")))

        self.app.button(key="monthly_week_open_2026_10_open_all").click().run()
        self.assert_app_ok()
        all_weeks = cards()
        self.assertEqual([card.key for card in all_weeks[:4]], [card.key for card in first_week])
        self.assertEqual([card.proto.help for card in all_weeks],
                         [f"{name}の予定を選択" for name in first_week_names + ["追加C（架空）"]])
        all_weeks[3].click().run()
        self.assert_app_ok()
        self.assertEqual(state["monthly_sidebar_edit_date_2026_10"], date(2026, 10, 5))
        self.assertEqual(state["monthly_sidebar_edit_slot_2026_10"], "10")
        self.assertEqual(state["monthly_sidebar_update_target_2026_10"], 2)
        self.assertEqual(schedule_path.read_bytes(), before)

    def test_monthly_correction_leaves_other_numeric_student_id_and_history_intact(self):
        target = date(2026, 10, 5)
        self.fixture.write("monthly_schedule.csv", [
            dict(date=target.isoformat(), student_id="2", slot="1", session_type="授業", reason="通常"),
        ])
        self.fixture.write("schedule_overrides.csv", [
            dict(date=target.isoformat(), student_id=sid, slot="1", action="キャンセル",
                 session_type="授業", note=f"{sid}の履歴")
            for sid in ["2", "002"]
        ])
        self.launch(target)
        key = self.pick_monthly_row("固定B")
        confirm = next(w for w in self.app.checkbox if str(w.key).startswith("monthly_dialog_delete_confirm_"))
        confirm.check()
        self.app.button(key=key).click().run()
        self.assert_app_ok()
        self.app.button(key=key).click()
        next(w for w in self.app.button if str(w.key).startswith("monthly_dialog_delete_")).click().run()
        self.assert_app_ok()
        self.assertEqual(set(self.csv("schedule_overrides.csv")["student_id"]), {"002", "2"})

        self.app.button(key="save_monthly_schedule_batch").click().run()
        self.assert_app_ok()

        self.assertTrue(self.csv("monthly_schedule.csv").empty)
        remaining = self.csv("schedule_overrides.csv")
        self.assertEqual(remaining["student_id"].tolist(), ["002"])
        self.assertEqual(remaining["note"].tolist(), ["002の履歴"])
        history = self.csv("schedule_correction_log.csv")
        self.assertEqual(history["student_id"].tolist(), ["2"])

    def test_transfer_cannot_commit_against_an_unsaved_monthly_edit(self):
        target = date(2026, 10, 5)
        self.fixture.write("monthly_schedule.csv", [
            dict(date=target.isoformat(), student_id="2", slot="1", session_type="授業", reason="通常"),
        ])
        self.fixture.write("timeslots.csv", [
            dict(weekday="月", slot=1, start="15:00", end="16:00"),
            dict(weekday="月", slot=2, start="16:00", end="17:00"),
        ])
        override_path = self.fixture.data / "schedule_overrides.csv"
        monthly_path = self.fixture.data / "monthly_schedule.csv"
        before = {path: path.read_bytes() for path in [override_path, monthly_path]}
        self.launch(target)
        key = self.pick_monthly_row("固定B")
        next(w for w in self.app.selectbox if w.label == "コマ").set_value("2")
        self.app.button(key=key).click()
        next(w for w in self.app.button if "変更を反映" in w.label).click().run()
        self.assert_app_ok()
        self.assertEqual(self.app.session_state["monthly_schedule_edit_df"]["slot"].tolist(), ["2"])
        self.assertFalse({"授業を追加", "自習を追加"} & {button.label for button in self.app.button})
        self.assertFalse(self.app.button(key="save_monthly_schedule_batch").disabled)
        self.assertFalse(self.app.button(key="discard_monthly_schedule_batch").disabled)

        key = self.pick_monthly_row("固定B")
        self.attempt_transfer(key, target + timedelta(days=1))
        self.assertTrue(any("未保存変更" in w.value for w in self.app.warning))
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertTrue(self.app.session_state["monthly_schedule_edit_dirty"])

    def attempt_transfer(self, edit_button_key, destination):
        mode = next(w for w in self.app.radio if w.label == "変更方法")
        transfer = next(option for option in mode.options if option.startswith("振替として変更"))
        mode.set_value(transfer)
        next(w for w in self.app.date_input if w.label == "日付").set_value(destination)
        self.app.button(key=edit_button_key).click()
        next(w for w in self.app.button if "変更を反映" in w.label).click().run()
        self.assert_app_ok()

    def test_cancelled_source_cannot_be_transferred_a_second_time(self):
        source = date(2026, 10, 5)
        previous_destination = source + timedelta(days=1)
        self.fixture.write("monthly_schedule.csv", [
            dict(date=source.isoformat(), student_id="2", slot="1", session_type="授業", reason="通常"),
        ])
        self.fixture.write("schedule_overrides.csv", [
            dict(date=source.isoformat(), student_id="2", slot="1", action="キャンセル",
                 session_type="授業", note="月カレンダー手動振替 / 元予定取消"),
            dict(date=previous_destination.isoformat(), student_id="2", slot="1", action="追加",
                 session_type="授業", note="月カレンダー手動振替 / 振替追加 / 特別追加"),
        ])
        self.launch(source)
        path = self.fixture.data / "schedule_overrides.csv"
        before = path.read_bytes()

        key = self.pick_monthly_row("固定B")
        self.assertEqual(next(w for w in self.app.date_input if w.label == "日付").value, source)
        self.attempt_transfer(key, previous_destination + timedelta(days=1))

        self.assertEqual(path.read_bytes(), before)
