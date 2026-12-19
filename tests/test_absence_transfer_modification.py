"""Regression coverage for changing and canceling a saved absence makeup."""

from datetime import date, timedelta
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from . import test_absence_transfer as base


class AbsenceMakeupModificationStorageTests(unittest.TestCase):
    source_slot = "1"
    student = "002"
    moved_day = date(2027, 1, 11)

    def setUp(self):
        self.fixture = base.AbsenceTransferStorageTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.source = self.fixture.historical
        self.destination = self.fixture.destination

    def service(self):
        return self.fixture.service()

    def register(self, slot="4", *, existing=False):
        self.service().save(self.student, self.source, self.source_slot, self.destination,
                            slot, existing=existing, confirmed_unregistered=True)

    def plan(self, day, slot, sid=None):
        service = self.service()
        return service._matching(service._daily(day), sid or self.student, slot)

    def originals(self):
        snapshots = self.fixture.snapshots()
        snapshots.pop("schedule_overrides.csv")
        rows = pd.read_csv(self.fixture.overrides, dtype=str, keep_default_na=False)
        source_rows = rows.loc[rows["date"].eq(self.source.isoformat())].reset_index(drop=True)
        return snapshots, source_rows

    def assert_source_preserved(self, before, *, destination_had_seat=False):
        files, cancelled = before
        actual_files, actual_cancelled = self.originals()
        if destination_had_seat:
            files = {name: content for name, content in files.items() if name != "seat_assignments.csv"}
            actual_files.pop("seat_assignments.csv")
        self.assertEqual(actual_files, files)
        pd.testing.assert_frame_equal(actual_cancelled, cancelled)
        self.assertEqual(self.plan(self.source, self.source_slot), [])

    def assert_destination(self, day, slot):
        status = self.service().status(self.student, self.source, self.source_slot)
        self.assertEqual((status.state, status.target), ("linked", (day, slot)))
        plan = self.plan(day, slot)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["session_type"], "授業")

    def test_change_created_makeup_across_month_moves_the_link(self):
        before = self.originals()
        self.register()
        self.service().change(self.student, self.source, self.source_slot, self.moved_day, "2")
        self.assert_source_preserved(before)
        self.assert_destination(self.moved_day, "2")
        self.assertEqual(self.plan(self.destination, "4"), [])
        service = self.service()
        with self.assertRaises(ValueError):
            service.save(self.student, self.source, self.source_slot, self.destination, "4",
                         existing=False, confirmed_unregistered=True)
        with self.assertRaises(ValueError):
            service.save(self.student, self.source, "2", self.moved_day, "2", existing=True)
        self.assert_destination(self.moved_day, "2")

    def test_change_linked_monthly_plan_retires_only_the_intended_students_plan(self):
        before = self.originals()
        self.register("3", existing=True)
        self.service().change(self.student, self.source, self.source_slot, self.moved_day, "1")
        self.assert_source_preserved(before)
        self.assert_destination(self.moved_day, "1")
        self.assertEqual(self.plan(self.destination, "3"), [])
        self.assertEqual(len(self.plan(self.destination, "3", sid="2")), 1)

    def test_change_preserves_previous_month_makeup_category_and_memo(self):
        path = self.fixture.data / "monthly_schedule.csv"
        monthly = pd.read_csv(path, dtype=str, keep_default_na=False)
        destination = monthly["date"].eq(self.destination.isoformat()) & monthly["student_id"].eq(self.student)
        memo = "架空の引き継ぎメモ"
        monthly.loc[destination, ["reason", "note"]] = ["前月振替", memo]
        self.fixture.write("monthly_schedule.csv", monthly.to_dict("records"))
        before = self.originals()

        self.register("3", existing=True)
        self.service().change(self.student, self.source, self.source_slot, self.moved_day, "2")

        self.assert_source_preserved(before)
        self.assert_destination(self.moved_day, "2")
        new_note = self.plan(self.moved_day, "2")[0]["note"]
        self.assertIn(memo, new_note)
        self.assertIn("回数外（前月振替）", new_note)

    def test_change_with_cancelled_monthly_row_underneath_does_not_leave_old_override(self):
        overrides = pd.read_csv(self.fixture.overrides, dtype=str, keep_default_na=False)
        self.fixture.write("schedule_overrides.csv", [
            *overrides.to_dict("records"),
            dict(date=self.destination.isoformat(), student_id=self.student, slot="3",
                 action="キャンセル", note="架空の月予定を取り消し"),
        ])
        before = self.originals()
        self.register("3")
        self.assert_destination(self.destination, "3")
        self.service().change(self.student, self.source, self.source_slot, self.moved_day, "1")
        self.assert_source_preserved(before)
        self.assertEqual(self.plan(self.destination, "3"), [])
        self.assertEqual(len(self.plan(self.destination, "3", sid="2")), 1)
        self.assert_destination(self.moved_day, "1")

    def test_cancel_then_register_again_from_the_same_absence(self):
        before = self.originals()
        self.register()
        self.service().cancel(self.student, self.source, self.source_slot)
        self.assert_source_preserved(before)
        self.assertEqual(self.plan(self.destination, "4"), [])
        cancelled_status = self.service().status(self.student, self.source, self.source_slot)
        self.assertNotIn(cancelled_status.state, ("linked", "stale", "pending"))

        self.service().save(self.student, self.source, self.source_slot, self.moved_day, "4",
                            existing=False, confirmed_unregistered=True)
        self.assert_destination(self.moved_day, "4")
        self.assertEqual(self.plan(self.destination, "4"), [])
        self.assert_source_preserved(before)

    def test_cancel_then_register_again_in_the_same_created_destination(self):
        before = self.originals()
        self.register()
        self.service().cancel(self.student, self.source, self.source_slot)
        self.assertEqual(self.plan(self.destination, "4"), [])
        self.register()
        self.assert_destination(self.destination, "4")
        self.assert_source_preserved(before)

    def test_rebook_same_day_previously_cancelled_makeup_without_reviving_original_slot(self):
        day, slot = self.fixture.today, "2"
        before = self.fixture.snapshots()
        service = self.service()
        service.save(self.student, day, "1", day, slot, existing=False, confirmed_unregistered=True)
        self.service().cancel(self.student, day, "1")
        self.assertEqual(self.plan(day, slot), [])
        self.assertEqual(list(self.service().sources(day, self.student)), ["1"])
        self.service().save(self.student, day, "1", day, slot, existing=False, confirmed_unregistered=True)
        status = self.service().status(self.student, day, "1")
        self.assertEqual((status.state, status.target), ("linked", (day, slot)))
        self.assertEqual(len(self.plan(day, slot)), 1)
        self.assertEqual(self.plan(day, "1"), [])
        self.assertEqual(self.fixture.snapshots()["attendance_log.csv"], before["attendance_log.csv"])

    def test_cancel_only_clears_old_destination_seat_and_allows_reusing_its_slot(self):
        self.fixture.write("seat_assignments.csv", [
            dict(date=self.destination.isoformat(), student_id=self.student, slot="3", seat_no="A1"),
            dict(date=self.destination.isoformat(), student_id="2", slot="3", seat_no="A2"),
            dict(date=self.moved_day.isoformat(), student_id=self.student, slot="2", seat_no="A3"),
        ])
        before = self.originals()
        self.register("3", existing=True)
        self.service().cancel(self.student, self.source, self.source_slot)
        self.assert_source_preserved(before, destination_had_seat=True)
        self.assertEqual(self.plan(self.destination, "3"), [])
        remaining_seats = pd.read_csv(self.fixture.data / "seat_assignments.csv", dtype=str)
        self.assertEqual(remaining_seats["seat_no"].tolist(), ["A2", "A3"])
        self.assertEqual(len(self.plan(self.destination, "3", sid="2")), 1)

        self.service().save(self.student, self.source, self.source_slot, self.destination, "3",
                            existing=False, confirmed_unregistered=True)
        self.assert_destination(self.destination, "3")
        self.assert_source_preserved(before, destination_had_seat=True)

    def test_cancel_linked_legacy_inbox_destination_and_register_a_new_one(self):
        self.fixture.write("transfer_inbox.csv", [
            dict(student_id=self.student, request_type="振替", source_date=self.source.isoformat(),
                 source_slot=self.source_slot, requested_date=self.destination.isoformat(),
                 slot="3", status="approved"),
        ])
        inbox = self.fixture.data / "transfer_inbox.csv"
        original_inbox = inbox.read_bytes()
        self.register("3", existing=True)
        self.service().cancel(self.student, self.source, self.source_slot)
        self.service().save(self.student, self.source, self.source_slot, self.moved_day, "3",
                            existing=False, confirmed_unregistered=True)
        self.assert_destination(self.moved_day, "3")
        self.assertEqual(self.plan(self.destination, "3"), [])
        self.assertEqual(inbox.read_bytes(), original_inbox)

    def test_linked_external_plan_keeps_its_change_restriction_and_can_be_cancelled(self):
        rows = pd.read_csv(self.fixture.overrides, dtype=str, keep_default_na=False)
        self.fixture.write("schedule_overrides.csv", [
            *rows.to_dict("records"),
            dict(date=self.destination.isoformat(), student_id=self.student, slot="3",
                 action="追加", session_type="授業", note="座席予約連携 架空の受付"),
        ])
        self.register("3", existing=True)
        before = self.originals()
        unchanged = self.fixture.snapshots()
        ledger = self.fixture.ledger.read_bytes()

        service = self.service()
        status = service.status(self.student, self.source, self.source_slot)
        self.assertEqual(status.state, "linked")
        self.assertFalse(status.can_change)
        with self.assertRaises(ValueError):
            service.change(self.student, self.source, self.source_slot, self.moved_day, "2")
        self.assertEqual(self.fixture.snapshots(), unchanged)
        self.assertEqual(self.fixture.ledger.read_bytes(), ledger)
        self.service().cancel(self.student, self.source, self.source_slot)
        self.assertEqual(self.plan(self.destination, "3"), [])
        self.assert_source_preserved(before)

    def test_change_rejects_an_occupied_destination_or_the_original_absence(self):
        self.register()
        initial = self.fixture.snapshots()
        ledger = self.fixture.ledger.read_bytes()
        for day, slot in ((self.destination, "3"), (self.source, self.source_slot)):
            with self.subTest(day=day, slot=slot), self.assertRaises(ValueError):
                self.service().change(self.student, self.source, self.source_slot, day, slot)
            self.assertEqual(self.fixture.snapshots(), initial)
            self.assertEqual(self.fixture.ledger.read_bytes(), ledger)

    def test_change_rejects_a_different_recorded_absence_as_destination(self):
        self.register()
        initial = self.fixture.snapshots()
        ledger = self.fixture.ledger.read_bytes()
        with self.assertRaises(ValueError):
            self.service().change(self.student, self.source, self.source_slot, self.fixture.today, "1")
        self.assertEqual(self.fixture.snapshots(), initial)
        self.assertEqual(self.fixture.ledger.read_bytes(), ledger)
        self.assertEqual(self.plan(self.fixture.today, "1"), [])

    def test_separately_edited_target_cannot_be_changed_or_cancelled_from_old_link(self):
        self.register("3", existing=True)
        monthly = self.fixture.data / "monthly_schedule.csv"
        rows = pd.read_csv(monthly, dtype=str, keep_default_na=False)
        target = rows["student_id"].eq(self.student) & rows["date"].eq(self.destination.isoformat())
        rows.loc[target, "note"] = "カレンダーから別途変更（架空）"
        rows.to_csv(monthly, index=False)
        before = self.fixture.snapshots()
        ledger = self.fixture.ledger.read_bytes()

        service = self.service()
        self.assertEqual(service.status(self.student, self.source, self.source_slot).state, "stale")
        with self.assertRaises(ValueError):
            service.change(self.student, self.source, self.source_slot, self.moved_day, "2")
        with self.assertRaises(ValueError):
            service.cancel(self.student, self.source, self.source_slot)
        self.assertEqual(self.fixture.snapshots(), before)
        self.assertEqual(self.fixture.ledger.read_bytes(), ledger)

    def test_failed_link_publication_rolls_back_the_change_and_cancel(self):
        self.register()
        before = self.fixture.snapshots()
        ledger = self.fixture.ledger.read_bytes()
        replace = Path.replace

        def fail_link(stage, target):
            if target == self.fixture.ledger.resolve() and stage.name.endswith(".stage.tmp"):
                self.assertNotEqual(self.fixture.overrides.read_bytes(), before["schedule_overrides.csv"])
                raise PermissionError("synthetic link write failure")
            return replace(stage, target)

        with patch.object(Path, "replace", fail_link):
            with self.assertRaisesRegex(OSError, "synthetic link write failure"):
                self.service().change(self.student, self.source, self.source_slot, self.moved_day, "2")
            self.assertEqual(self.fixture.snapshots(), before)
            self.assertEqual(self.fixture.ledger.read_bytes(), ledger)
            with self.assertRaisesRegex(OSError, "synthetic link write failure"):
                self.service().cancel(self.student, self.source, self.source_slot)

        self.assertEqual(self.fixture.snapshots(), before)
        self.assertEqual(self.fixture.ledger.read_bytes(), ledger)
        self.assert_destination(self.destination, "4")
        self.assertEqual(self.plan(self.moved_day, "2"), [])

    def test_old_snapshot_cannot_cancel_the_updated_destination(self):
        self.register()
        earlier = self.service()
        self.service().change(self.student, self.source, self.source_slot, self.moved_day, "2")
        current = self.fixture.snapshots()
        ledger = self.fixture.ledger.read_bytes()
        with self.assertRaises(OSError):
            earlier.cancel(self.student, self.source, self.source_slot)
        self.assertEqual(self.fixture.snapshots(), current)
        self.assertEqual(self.fixture.ledger.read_bytes(), ledger)
        self.assert_destination(self.moved_day, "2")

    def test_schedule_update_between_check_and_publish_does_not_partially_move_makeup(self):
        from classroom_csv import write_csv_batch

        self.register()
        initial = self.fixture.snapshots()
        ledger = self.fixture.ledger.read_bytes()

        def competing_write(writes, **options):
            overrides = pd.read_csv(self.fixture.overrides, dtype=str, keep_default_na=False)
            self.fixture.write("schedule_overrides.csv", [
                *overrides.to_dict("records"),
                dict(date=self.moved_day.isoformat(), student_id=self.student, slot="2", action="追加",
                     session_type="授業", note="他の操作から先に登録（架空）"),
            ])
            return write_csv_batch(writes, **options)

        with self.assertRaises(OSError):
            self.fixture.service(competing_write).change(
                self.student, self.source, self.source_slot, self.moved_day, "2",
            )
        self.assertEqual(self.fixture.ledger.read_bytes(), ledger)
        self.assert_destination(self.destination, "4")
        self.assertEqual(self.plan(self.moved_day, "2")[0]["note"], "他の操作から先に登録（架空）")
        initial.pop("schedule_overrides.csv")
        self.assertEqual({name: (self.fixture.data / name).read_bytes() for name in initial}, initial)


class AbsenceMakeupModificationUiTests(unittest.TestCase):
    def setUp(self):
        self.fixture = base.AbsenceTransferUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def assert_ok(self):
        self.fixture.check_app()
        self.assertFalse(self.app.error, [node.value for node in self.app.error])

    def test_attendance_can_change_then_cancel_and_rebook_the_same_absence(self):
        fixture = self.fixture
        sid, source_day = "002", fixture.today.isoformat()
        fixture.fixture.write("monthly_schedule.csv", [
            dict(date=source_day, student_id=sid, slot="1", session_type="授業", reason="通常"),
        ])
        fixture.launch_attendance()
        self.app = fixture.app
        self.app.selectbox(key=f"att_kind_{source_day}_002").set_value("欠席").run()
        self.app.button(key=f"att_save_{source_day}_002").click().run()
        self.assert_ok()
        untouched = fixture.snapshot("attendance_log.csv", "monthly_schedule.csv", "seat_assignments.csv")

        fixture.open_transfer()
        self.app.selectbox(key="absence_transfer_student").set_value(sid).run()
        self.app.radio(key="absence_transfer_mode").set_value("新しい予定を登録").run()
        fixture.choose_destination(fixture.today, "2")
        fixture.acknowledge_if_needed()
        fixture.save()

        self.app.radio(key="absence_transfer_linked_action").set_value("日程を変更").run()
        self.assertTrue(self.app.button(key="absence_transfer_change_save").disabled)
        self.app.date_input(key="absence_transfer_change_date").set_value(fixture.next_month).run()
        self.app.selectbox(key="absence_transfer_change_slot").set_value("3").run()
        self.assertEqual(self.app.date_input(key="absence_transfer_change_date").value, fixture.next_month)
        self.assertEqual(self.app.selectbox(key="absence_transfer_change_slot").value, "3")
        self.assertFalse(self.app.button(key="absence_transfer_change_save").disabled)
        self.app.button(key="absence_transfer_change_save").click().run()
        self.assert_ok()
        success = [node.value for node in self.app.success]
        self.assertTrue(any(fixture.next_month.strftime("%Y/%m/%d") in message and "振替済み" in message
                            for message in success), (success, [node.value for node in self.app.warning]))
        self.assert_latest_action(fixture.today, "2", "キャンセル")
        self.assert_latest_action(fixture.next_month, "3", "追加")

        self.app.radio(key="absence_transfer_linked_action").set_value("振替を取り消す").run()
        self.assertTrue(self.app.button(key="absence_transfer_cancel_save").disabled)
        self.app.checkbox(key="absence_transfer_cancel_confirmed").set_value(True).run()
        self.app.button(key="absence_transfer_cancel_save").click().run()
        self.assert_ok()
        self.assert_latest_action(fixture.next_month, "3", "キャンセル")
        self.assertFalse(any("振替済み" in node.value for node in self.app.success))

        self.app.radio(key="absence_transfer_mode").set_value("新しい予定を登録").run()
        fixture.choose_destination(fixture.next_month + timedelta(days=2), "4")
        fixture.acknowledge_if_needed()
        fixture.save()
        self.assert_latest_action(fixture.next_month + timedelta(days=2), "4", "追加")
        self.assert_latest_action(fixture.next_month, "3", "キャンセル")
        self.assert_latest_action(fixture.today, "1", "キャンセル")
        self.assertEqual(fixture.snapshot(*untouched), untouched)
        self.assertNotIn("absence_transfer_save", {button.key for button in self.app.button})

        self.app.button(key="app_nav_カレンダー").click().run()
        self.assert_ok()
        source_card = [
            item.value for item in self.app.markdown
            if "<div title=" in item.value and "テストA（架空）" in item.value
        ]
        self.assertTrue(any("line-through" in card for card in source_card))

    def assert_latest_action(self, day, slot, action):
        rows = self.fixture.read_csv("schedule_overrides.csv")
        selected = rows.loc[rows["date"].eq(day.isoformat()) & rows["student_id"].eq("002")
                            & rows["slot"].eq(slot), "action"]
        self.assertFalse(selected.empty)
        self.assertEqual(selected.iloc[-1], action)
