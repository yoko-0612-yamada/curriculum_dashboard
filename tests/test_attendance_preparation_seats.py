"""Exercise attendance preparation and the shared seat grid with synthetic records."""

from datetime import date, timedelta
from pathlib import Path
import unittest
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from . import test_absence_transfer as transfer


class PreparationSeatStorageTests(unittest.TestCase):
    day = date(2026, 12, 17)

    @staticmethod
    def normalize_slot(value):
        value = str(value).strip()
        return str(int(value)) if value.isdigit() else value

    def saved(self, *records):
        return pd.DataFrame(
            (dict(date=day, slot=slot, seat_no=seat, student_id=sid, note=note)
             for day, slot, seat, sid, note in records),
            columns=["date", "slot", "seat_no", "student_id", "note"],
        )

    def apply(self, saved, **choices):
        from attendance_preparation_seats import apply_preparation_seat_choices

        return apply_preparation_seat_choices(
            saved, day=self.day, student_id="002", choices=choices, normalize_slot=self.normalize_slot,
        )

    def test_move_preserves_memo_and_unrelated_rows_and_leading_zero_ids(self):
        original = self.saved(
            ("2026-12-17", "01", "1", "002", "元の席メモ"),
            ("2026-12-17", "1", "2", "2", "別生徒メモ"),
            ("2026-12-17", "2", "4", "002", "別コマのメモ"),
            ("2026-12-16", "1", "4", "002", "前日のメモ"),
        )
        unchanged = original.copy(deep=True)
        result = self.apply(original, **{"1": "4", "2": ""})
        result_rows = result.sort_values(["date", "slot", "student_id"]).reset_index(drop=True)
        expected = self.saved(
            ("2026-12-16", "1", "4", "002", "前日のメモ"),
            ("2026-12-17", "1", "4", "002", "元の席メモ"),
            ("2026-12-17", "1", "2", "2", "別生徒メモ"),
            ("2026-12-17", "2", "4", "002", "別コマのメモ"),
        )
        pd.testing.assert_frame_equal(result_rows, expected)
        pd.testing.assert_frame_equal(original, unchanged)

    def test_occupied_and_reserved_targets_are_rejected_without_partial_move(self):
        original = self.saved(
            ("2026-12-17", "1", "1", "002", "保持"),
            ("2026-12-17", "2", "2", "2", "使用中"),
            ("2026-12-17", "2", "3", "__RESERVED__", "使用予定"),
        )
        unchanged = original.copy(deep=True)
        for occupied in ("2", "3"):
            with self.subTest(seat=occupied), self.assertRaises(ValueError):
                self.apply(original, **{"1": "4", "2": occupied})
        pd.testing.assert_frame_equal(original, unchanged)

    def test_saved_default_does_not_merge_other_id_or_other_date(self):
        from attendance_preparation_seats import saved_preparation_seat_numbers

        original = self.saved(
            ("2026-12-17", "01", "3", "002", "対象"),
            ("2026-12-17", "2", "4", "2", "別生徒"),
            ("2026-12-16", "3", "5", "002", "別日"),
        )
        self.assertEqual(saved_preparation_seat_numbers(
            original, day=self.day, student_id="002", normalize_slot=self.normalize_slot,
        ), {"1": "3"})


class PreparationSeatUiTests(unittest.TestCase):
    def setUp(self):
        self.fixture = transfer.AbsenceTransferUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.day = self.fixture.today.isoformat()
        self.records = self.fixture.fixture

    def plans(self, *student_slots):
        self.records.write("monthly_schedule.csv", [
            dict(date=self.day, student_id=sid, slot=slot, session_type="授業", reason="通常")
            for sid, slot in student_slots
        ])

    def seat_row(self, sid, slot, seat, *, day=None, note=""):
        return dict(date=day or self.day, student_id=sid, slot=slot, seat_no=seat, note=note)

    def launch(self, page):
        if page == "出席":
            self.fixture.launch_attendance()
            return self.fixture.app
        app = AppTest.from_file(str(self.records.app), default_timeout=45)
        app.session_state["auth_ok"] = True
        app.run()
        self.nav(app, page)
        return app

    def nav(self, app, page):
        app.button(key=f"app_nav_{page}").click().run()
        self.assert_app(app)
        self.assertEqual(app.button(key=f"app_nav_{page}").proto.type, "primary")

    def assert_app(self, app):
        self.assertFalse(app.exception, [error.message for error in app.exception])

    def open_details(self, app, sid="002"):
        if not any(widget.key == f"prep_done_{self.day}_{sid}" for widget in app.checkbox):
            app.button(key=f"att_details_{self.day}_{sid}").click().run()
            self.assert_app(app)

    def prep(self, app, sid="002"):
        return app.checkbox(key=f"prep_done_{self.day}_{sid}")

    def seat(self, app, slot, sid="002"):
        return app.selectbox(key=f"prep_seat_{self.day}_{sid}_{slot}")

    def saved_seats(self):
        return self.fixture.read_csv("seat_assignments.csv")

    def saved_preparation(self):
        return self.fixture.read_csv("preparation_log.csv")

    def basic_seats(self, *students_and_seats):
        self.records.write("default_seats.csv", [
            dict(student_id=student, default_seat_no=seat) for student, seat in students_and_seats
        ])

    def seat_schedule(self, app):
        tables = [table for table in app.dataframe if {"コマ", "席", "生徒", "状態"} <= set(table.value.columns)]
        self.assertEqual(len(tables), 1)
        return tables[0]

    def seat_diagram_html(self, app):
        return [item.value for item in app.markdown if 'class="classroom-seat-diagram"' in item.value]

    def test_preparation_prefers_saved_seat_then_saves_the_confirmed_basic_and_manual_choices(self):
        self.plans(("002", "1"), ("002", "2"), ("002", "3"), ("002", "4"), ("2", "1"))
        self.basic_seats(("002", "4"), ("2", "2"))
        self.records.write("seat_assignments.csv", [self.seat_row("002", "1", "1", note="既存メモ")])
        before = self.fixture.snapshot("seat_assignments.csv", "preparation_log.csv", "default_seats.csv")

        app = self.launch("出席")
        self.assertFalse(any(str(widget.key).startswith("prep_done_") for widget in app.checkbox))
        self.open_details(app)
        self.assertEqual([self.seat(app, slot).value for slot in ("1", "2", "3", "4")], ["1", "4", "4", "4"])
        self.assertNotIn(f"prep_done_{self.day}_2", {widget.key for widget in app.checkbox})
        self.open_details(app, "2")
        self.assertEqual(self.seat(app, "1", sid="2").value, "2")
        self.assertNotIn(f"prep_done_{self.day}_002", {widget.key for widget in app.checkbox})
        self.open_details(app)
        self.assertEqual(self.fixture.snapshot(*before), before)

        self.seat(app, "2").set_value("5").run()
        self.seat(app, "3").set_value("").run()
        self.open_details(app, "2")
        self.assertNotIn(f"prep_seat_{self.day}_002_2", {widget.key for widget in app.selectbox})
        self.open_details(app)
        self.assertEqual([self.seat(app, slot).value for slot in ("1", "2", "3", "4")], ["1", "5", "", "4"])
        self.assertEqual(self.fixture.snapshot(*before), before)

        self.prep(app).check().run()
        self.assert_app(app)
        self.assertTrue(self.prep(app).value)
        self.assertEqual(self.seat(app, "3").value, "")
        self.assertEqual(
            self.saved_seats()[["student_id", "slot", "seat_no", "note"]].values.tolist(),
            [["002", "1", "1", "既存メモ"], ["002", "2", "5", ""], ["002", "4", "4", ""]],
        )
        self.assertEqual(set(self.saved_preparation()["slot"]), {"1", "2", "3", "4"})
        self.assertEqual(self.fixture.snapshot("default_seats.csv")["default_seats.csv"], before["default_seats.csv"])

    def test_shared_occupied_and_reserved_basic_seats_do_not_prefill(self):
        self.plans(("002", "1"), ("002", "2"), ("002", "3"), ("002", "4"), ("2", "1"), ("2", "2"))
        self.basic_seats(("002", "3"), ("2", "3"))
        self.records.write("seat_assignments.csv", [
            self.seat_row("2", "2", "2"),
            self.seat_row("2", "3", "3"),
            self.seat_row("__RESERVED__", "4", "3"),
        ])
        before = self.fixture.snapshot("seat_assignments.csv", "preparation_log.csv")

        app = self.launch("出席")
        self.open_details(app)
        self.assertEqual([self.seat(app, slot).value for slot in ("1", "2", "3", "4")], ["", "", "", ""])
        self.assertIn("席3", self.seat(app, "1").options)
        self.assertNotIn("席3", self.seat(app, "3").options)
        self.assertNotIn("席3", self.seat(app, "4").options)
        self.open_details(app, "2")
        self.assertEqual(self.seat(app, "1", sid="2").value, "")
        self.assertEqual(self.seat(app, "2", sid="2").value, "2")
        self.assertEqual(self.fixture.snapshot(*before), before)

    def test_basic_seat_is_available_in_another_slot_and_canceled_lessons_do_not_compete(self):
        self.plans(("002", "1"), ("2", "1"), ("2", "2"))
        self.basic_seats(("002", "3"), ("2", "3"))
        self.records.write("schedule_overrides.csv", [
            dict(date=self.day, student_id="2", slot="1", action="キャンセル", note="架空の取消"),
        ])
        self.records.write("preparation_log.csv", [
            dict(date=self.day, student_id="002", slot="1", prepared="true"),
        ])
        before = self.fixture.snapshot("seat_assignments.csv", "preparation_log.csv", "schedule_overrides.csv")

        app = self.launch("出席")
        self.open_details(app)
        self.assertTrue(self.prep(app).value)
        self.assertEqual(self.seat(app, "1").value, "3")
        self.assertNotIn(f"prep_seat_save_{self.day}_002", {widget.key for widget in app.button})
        self.open_details(app, "2")
        self.assertEqual(self.seat(app, "2", sid="2").value, "3")
        self.assertNotIn(f"prep_seat_{self.day}_2_1", {widget.key for widget in app.selectbox})
        app.run()
        self.assert_app(app)
        self.assertEqual(self.fixture.snapshot(*before), before)

    def test_changed_basic_seat_requires_review_before_preparation_can_save_it(self):
        self.plans(("002", "1"))
        self.basic_seats(("002", "3"))
        app = self.launch("出席")
        self.open_details(app)
        self.assertEqual(self.seat(app, "1").value, "3")
        before = self.fixture.snapshot("seat_assignments.csv", "preparation_log.csv")
        self.basic_seats(("002", "4"))

        self.prep(app).check().run()
        self.assert_app(app)
        self.assertEqual(self.fixture.snapshot(*before), before)
        self.assertFalse(self.prep(app).value)
        self.assertEqual(self.seat(app, "1").value, "4")
        self.assertTrue(any("基本席の候補が変わりました" in item.value for item in app.warning))

        self.prep(app).check().run()
        self.assert_app(app)
        self.assertTrue(self.prep(app).value)
        self.assertEqual(self.saved_seats()[["student_id", "slot", "seat_no"]].values.tolist(), [["002", "1", "4"]])

    def test_seat_grid_shows_one_unassigned_notice_until_active_slots_are_saved(self):
        self.plans(("2", "1"), ("002", "2"), ("002", "3"), ("2", "4"))
        self.records.write("schedule_overrides.csv", [
            dict(date=self.day, student_id="2", slot="4", action="キャンセル", note="架空の取消"),
        ])
        self.records.write("seat_assignments.csv", [self.seat_row("2", "1", "1")])
        before = self.fixture.snapshot("seat_assignments.csv", "monthly_schedule.csv", "schedule_overrides.csv")

        app = self.launch("座席")
        self.assertEqual(self.fixture.snapshot(*before), before)
        self.assertFalse(app.toggle(key="show_seat_diagram").value)
        link = next(item for item in app.markdown if "今日の配置表へ" in item.value)
        self.assertIn("#today-seat-grid", link.value)
        heading = next(item for item in app if item.type in ("header", "subheader")
                       and "今日の配置表" in item.value)
        self.assertEqual(heading.proto.anchor, "today-seat-grid")
        notices = [item for item in app.warning if "未配置" in item.value]
        self.assertEqual(len(notices), 1)
        notice = notices[0]
        self.assertIn("未配置の予定が 2 件あります。", notice.value)
        self.assertIn("2コマ：テストA（架空）", notice.value)
        self.assertIn("3コマ：テストA（架空）", notice.value)
        self.assertNotIn("テストB（架空）", notice.value)
        nodes = list(app)
        self.assertLess(nodes.index(link), nodes.index(heading))
        self.assertLess(nodes.index(heading), nodes.index(notice))
        self.assertEqual(sum("今日の予定と座席" in item.value for item in app.markdown), 1)
        self.assertFalse(any("表示中コマの予定と座席" in item.value or "今日の予定（座席確認）" in item.value
                             for item in app.markdown))

        for slot in ("2", "3"):
            app.selectbox(key=f"seat_grid_{self.day}_{slot}_1").set_value("002").run()
            self.assert_app(app)
        app.button(key=f"save_seat_grid_{self.day}").click().run()
        self.assert_app(app)
        self.assertFalse(app.toggle(key="show_seat_diagram").value)
        self.assertEqual([item.value for item in app.warning if "未配置" in item.value], [])
        self.assertEqual(sum("全員配置されています" in item.value for item in app.success), 1)
        saved = self.saved_seats()
        self.assertEqual(set(zip(saved["student_id"], saved["slot"])), {("2", "1"), ("002", "2"), ("002", "3")})
        for filename in ("monthly_schedule.csv", "schedule_overrides.csv"):
            self.assertEqual(self.fixture.snapshot(filename)[filename], before[filename])

    def test_single_seat_schedule_preserves_statuses_and_filters_display_only(self):
        same_name = "同姓同名（架空）"
        self.records.write("students.csv", [
            dict(student_id=sid, display_name=name, is_active="true")
            for sid, name in (
                ("002", same_name), ("2", same_name), ("003", "次のコマ（架空）"), ("004", "取消（架空）"),
                ("005", "復活（架空）"),
            )
        ])
        self.plans(("002", "1"), ("003", "2"), ("004", "2"), ("005", "2"))
        self.records.write("schedule_overrides.csv", [
            dict(date=self.day, student_id="004", slot="2", action="キャンセル", note="架空の取消"),
            dict(date=self.day, student_id="005", slot="2", action="キャンセル", note="架空の旧取消"),
            dict(date=self.day, student_id="005", slot="2", action="追加", session_type="授業", note="架空の復活"),
        ])
        self.records.write("seat_assignments.csv", [
            self.seat_row("2", "1", "3", note="架空の席メモ"),
            self.seat_row("002", "02", "3"),
            self.seat_row("__RESERVED__", "2", "2"),
            self.seat_row("004", "2", "1"),
            self.seat_row("005", "2", "5"),
        ])
        self.basic_seats(("002", "1"), ("003", "4"), ("004", "5"))
        before = self.fixture.snapshot(
            "monthly_schedule.csv", "schedule_overrides.csv", "seat_assignments.csv", "default_seats.csv",
        )

        app = self.launch("座席")
        self.assertFalse(app.toggle(key="seat_schedule_all_slots").value)
        self.assertFalse(app.toggle(key="show_seat_diagram").value)
        self.assertEqual(self.seat_diagram_html(app), [])
        app.selectbox(key="seat_display_slot").set_value("1").run()
        self.assert_app(app)
        current = self.seat_schedule(app)
        self.assertEqual(len(current.value), 2)
        rows = current.value[["コマ", "席", "生徒", "状態"]].itertuples(index=False, name=None)
        self.assertEqual(set(rows), {
            ("1", "⚠ 未配置", same_name, "予定あり"),
            ("1", "席3", same_name, "座席登録のみ"),
        })
        self.assertNotIn("text-decoration: line-through", current.proto.arrow_data.styler.styles)
        warning = [item.value for item in app.warning if "未配置" in item.value]
        self.assertEqual(len(warning), 1)
        self.assertIn("未配置の予定が 2 件あります。", warning[0])
        self.assertIn("2コマ：次のコマ（架空）", warning[0])

        app.toggle(key="seat_schedule_all_slots").set_value(True).run()
        self.assert_app(app)
        all_periods = self.seat_schedule(app)
        self.assertEqual(set(all_periods.value["コマ"]), {"1", "2"})
        second = all_periods.value.loc[all_periods.value["コマ"].eq("2")]
        self.assertEqual(set(second["状態"]), {"予定あり", "キャンセル済み（予定から除外）", "座席登録のみ", "使用予定"})
        self.assertEqual(second.loc[second["状態"].eq("座席登録のみ"), ["席", "生徒"]].values.tolist(),
                         [["席3", same_name]])
        self.assertEqual(second.loc[second["生徒"].eq("復活（架空）"), ["席", "状態"]].values.tolist(),
                         [["席5", "予定あり"]])
        self.assertNotIn("__RESERVED__", second["生徒"].tolist())
        self.assertIn("text-decoration: line-through", all_periods.proto.arrow_data.styler.styles)
        self.assertEqual([item.value for item in app.warning if "未配置" in item.value], warning)

        app.selectbox(key="seat_display_slot").set_value("2").run()
        self.assert_app(app)
        self.assertEqual(set(self.seat_schedule(app).value["コマ"]), {"1", "2"})
        self.assertEqual(self.seat_diagram_html(app), [])
        app.toggle(key="show_seat_diagram").set_value(True).run()
        self.assert_app(app)
        diagram, = self.seat_diagram_html(app)
        self.assertIn("復活（架空）", diagram)
        self.assertIn("使用予定", diagram)
        self.assertEqual(set(self.seat_schedule(app).value["コマ"]), {"1", "2"})

        app.selectbox(key="seat_display_slot").set_value("1").run()
        self.assert_app(app)
        diagram, = self.seat_diagram_html(app)
        self.assertIn(same_name, diagram)
        self.assertNotIn("復活（架空）", diagram)

        app.toggle(key="show_seat_diagram").set_value(False).run()
        self.assert_app(app)
        self.assertEqual(self.seat_diagram_html(app), [])
        self.assertEqual(app.selectbox(key="seat_display_slot").value, "1")
        app.toggle(key="seat_schedule_all_slots").set_value(False).run()
        self.assert_app(app)
        self.assertEqual(set(self.seat_schedule(app).value["コマ"]), {"1"})
        app.selectbox(key="seat_display_slot").set_value("2").run()
        self.assert_app(app)
        self.assertEqual(set(self.seat_schedule(app).value["コマ"]), {"2"})
        self.assertEqual(self.fixture.snapshot(*before), before)

        app.button(key=f"auto_assign_default_seats_{self.day}").click().run()
        self.assert_app(app)
        self.assertEqual(self.seat_diagram_html(app), [])
        self.assertEqual(app.selectbox(key=f"seat_grid_{self.day}_1_1").value, "002")
        self.assertEqual(app.selectbox(key=f"seat_grid_{self.day}_2_4").value, "003")
        self.assertNotEqual(app.selectbox(key=f"seat_grid_{self.day}_2_5").value, "004")
        self.assertEqual(self.fixture.snapshot(*before), before)

    def test_prefill_multi_slot_and_omitted_seat_then_reflect_in_seat_grid_and_clear_on_absence(self):
        self.plans(("002", "1"), ("002", "2"), ("002", "3"), ("2", "1"))
        yesterday = (self.fixture.today - timedelta(days=1)).isoformat()
        self.records.write("seat_assignments.csv", [
            self.seat_row("002", "1", "1", note="既存メモ"),
            self.seat_row("2", "1", "2", note="別の生徒"),
            self.seat_row("002", "2", "2", day=yesterday, note="前日の記録"),
        ])
        app = self.launch("出席")
        self.open_details(app)
        self.assertEqual(self.seat(app, "1").value, "1")
        self.assertEqual(self.seat(app, "2").value, "")
        self.assertEqual(self.seat(app, "3").value, "")
        before = self.fixture.snapshot("seat_assignments.csv", "preparation_log.csv", "attendance_log.csv")
        self.seat(app, "2").set_value("4").run()
        self.assert_app(app)
        self.assertEqual(self.fixture.snapshot(*before), before)

        self.prep(app).check().run()
        self.assert_app(app)
        self.assertTrue(self.prep(app).value)
        self.assertEqual(self.seat(app, "2").value, "4")
        self.assertFalse(any("座席の配置が更新されました" in item.value for item in app.warning))
        self.assertTrue(any("2コマ：席4" in item.value for item in app.caption))
        saved = self.saved_seats()
        today = saved.loc[saved["date"].eq(self.day)].set_index(["student_id", "slot"])
        self.assertEqual(today["seat_no"].to_dict(), {("002", "1"): "1", ("002", "2"): "4", ("2", "1"): "2"})
        self.assertEqual(today.loc[("002", "1"), "note"], "既存メモ")
        prep = self.saved_preparation()
        self.assertEqual(set(prep[["student_id", "slot", "prepared"]].itertuples(index=False, name=None)),
                         {("002", "1", "true"), ("002", "2", "true"), ("002", "3", "true")})
        self.assertEqual(self.fixture.snapshot("attendance_log.csv")["attendance_log.csv"], before["attendance_log.csv"])

        self.nav(app, "座席")
        self.assertEqual(app.selectbox(key=f"seat_grid_{self.day}_2_4").value, "002")
        self.assertEqual(app.selectbox(key=f"seat_grid_{self.day}_1_2").value, "2")
        self.nav(app, "出席")
        self.open_details(app)
        prep_before = self.fixture.snapshot("preparation_log.csv")
        self.seat(app, "1").set_value("5").run()
        app.button(key=f"prep_seat_save_{self.day}_002").click().run()
        self.assert_app(app)
        self.assertEqual(self.fixture.snapshot(*prep_before), prep_before)
        moved = self.saved_seats().loc[lambda rows: rows["date"].eq(self.day) & rows["student_id"].eq("002")]
        self.assertEqual(moved.loc[moved["slot"].eq("1"), ["seat_no", "note"]].values.tolist(),
                         [["5", "既存メモ"]])
        self.prep(app).uncheck().run()
        self.assert_app(app)
        self.assertTrue(self.saved_preparation().empty)
        self.assertEqual(self.seat(app, "2").value, "4")
        app.selectbox(key=f"att_kind_{self.day}_002").set_value("欠席").run()
        app.button(key=f"att_save_{self.day}_002").click().run()
        self.assert_app(app)
        self.assertEqual(self.fixture.read_csv("attendance_log.csv")["kind"].tolist(), ["absence"])
        self.assertEqual(self.saved_seats()[["date", "student_id", "note"]].values.tolist(),
                         [[self.day, "2", "別の生徒"], [yesterday, "002", "前日の記録"]])

    def test_occupied_or_reserved_are_excluded_and_no_seat_still_prepares(self):
        self.plans(("002", "1"), ("2", "1"))
        self.records.write("seat_assignments.csv", [
            self.seat_row("2", "1", "2"),
            self.seat_row("__RESERVED__", "1", "3"),
        ])
        app = self.launch("出席")
        self.open_details(app)
        options = self.seat(app, "1").options
        self.assertTrue(any("1" in label for label in options))
        self.assertFalse(any("2" in label or "3" in label for label in options), options)
        before = self.fixture.snapshot("seat_assignments.csv")
        self.prep(app).check().run()
        self.assert_app(app)
        self.assertEqual(self.saved_preparation()["student_id"].tolist(), ["002"])
        self.assertEqual(self.fixture.snapshot(*before), before)

    def test_failed_seat_publication_rolls_back_preparation_and_seats(self):
        self.plans(("002", "1"))
        app = self.launch("出席")
        self.open_details(app)
        self.seat(app, "1").set_value("4").run()
        self.assert_app(app)
        before = self.fixture.snapshot("seat_assignments.csv", "preparation_log.csv")
        replace = Path.replace
        seat_path = self.records.data / "seat_assignments.csv"
        prepared_during_publication = []

        def fail_seat_replace(source, target):
            if Path(target) == seat_path and source.name.endswith(".stage.tmp"):
                prepared_during_publication.extend(self.saved_preparation()["prepared"])
                raise OSError("synthetic seat write failure")
            return replace(source, target)

        with patch.object(Path, "replace", fail_seat_replace):
            self.prep(app).check().run()

        self.assert_app(app)
        self.assertEqual(prepared_during_publication, ["true"])
        self.assertEqual(self.fixture.snapshot(*before), before)
        self.assertFalse(self.prep(app).value)
        self.assertTrue(any("保存できませんでした" in item.value for item in app.error))

    def test_other_screen_save_cannot_be_overwritten_by_old_attendance_selection(self):
        self.plans(("002", "1"), ("2", "1"))
        attendance = self.launch("出席")
        self.open_details(attendance)
        seats = self.launch("座席")
        self.seat(attendance, "1").set_value("4").run()
        self.assert_app(attendance)
        seats.selectbox(key=f"seat_grid_{self.day}_1_3").set_value("002").run()
        seats.button(key=f"save_seat_grid_{self.day}").click().run()
        self.assert_app(seats)
        before = self.fixture.snapshot("seat_assignments.csv", "preparation_log.csv")
        self.prep(attendance).check().run()
        self.assert_app(attendance)
        self.assertEqual(self.fixture.snapshot(*before), before)
        self.assertFalse(self.prep(attendance).value)
        self.assertEqual(self.seat(attendance, "1").value, "3")
        self.assertTrue(any("座席の配置が更新されました" in item.value for item in attendance.warning))

    def test_old_seat_grid_draft_does_not_overwrite_attendance_save(self):
        self.plans(("002", "1"), ("2", "1"))
        seats = self.launch("座席")
        seats.selectbox(key=f"seat_grid_{self.day}_1_4").set_value("2").run()
        self.assert_app(seats)
        attendance = self.launch("出席")
        self.open_details(attendance)
        self.seat(attendance, "1").set_value("4").run()
        self.prep(attendance).check().run()
        self.assert_app(attendance)
        self.assertEqual(self.saved_seats()[["student_id", "seat_no"]].values.tolist(), [["002", "4"]])
        before = self.fixture.snapshot("seat_assignments.csv")
        seats.button(key=f"save_seat_grid_{self.day}").click().run()
        self.assert_app(seats)
        self.assertEqual(self.fixture.snapshot(*before), before)
        self.assertTrue(any("別の画面で座席が更新されました" in item.value for item in [*seats.warning, *seats.error]))
        seats.button(key=f"reload_seat_draft_{self.day}").click().run()
        self.assert_app(seats)
        self.assertEqual(seats.selectbox(key=f"seat_grid_{self.day}_1_4").value, "002")
