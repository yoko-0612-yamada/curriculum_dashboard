"""Regressions for attendance-driven transfers using synthetic local data."""
from datetime import date, timedelta
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from .support import RegressionCase


class AbsenceTransferUiTests(unittest.TestCase):
    def setUp(self):
        from .test_progress_ui import ProgressUiTests

        self.fixture = ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.today = date.today()
        self.last_month = self.today.replace(day=1) - timedelta(days=1)
        self.next_month = (self.today.replace(day=28) + timedelta(days=4)).replace(day=1)
        self.fixture.write("students.csv", [
            dict(student_id="002", display_name="テストA（架空）", is_active="true"),
            dict(student_id="2", display_name="テストB（架空）", is_active="true"),
        ])
        self.fixture.write("timeslots.csv", [
            dict(weekday=weekday, slot=slot, start=f"1{int(slot) + 3}:00", end=f"1{int(slot) + 4}:00")
            for weekday in "月火水木金土日"
            for slot in ("1", "2", "3", "4")
        ])

    def launch_attendance(self):
        self.app = AppTest.from_file(str(self.fixture.app), default_timeout=45)
        self.app.session_state["auth_ok"] = True
        self.app.run()
        self.check_app()
        self.app.button(key="app_nav_出席").click().run()
        self.check_app()
        self.assertEqual(self.app.button(key="app_nav_出席").proto.type, "primary")

    def check_app(self):
        self.assertFalse(self.app.exception, [error.message for error in self.app.exception])

    def read_csv(self, name):
        return pd.read_csv(self.fixture.data / name, dtype=str, keep_default_na=False)

    def snapshot(self, *names):
        return {name: (self.fixture.data / name).read_bytes() for name in names}

    def open_transfer(self):
        self.app.toggle(key="absence_transfer_open").set_value(True).run()
        self.check_app()
        self.assertEqual(self.app.date_input(key="absence_transfer_source_date").value, self.today)

    def save_attendance_absence(self, student_id):
        day = self.today.isoformat()
        self.app.button(key=f"att_details_{day}_{student_id}").click().run()
        self.app.selectbox(key=f"att_kind_{day}_{student_id}").set_value("欠席").run()
        self.app.button(key=f"att_save_{day}_{student_id}").click().run()
        self.check_app()

    def choose_destination(self, day, slot):
        self.app.date_input(key="absence_transfer_destination_date").set_value(day).run()
        self.app.selectbox(key="absence_transfer_destination_slot").set_value(slot).run()
        self.check_app()

    def acknowledge_if_needed(self):
        review = [box for box in self.app.checkbox if box.key == "absence_transfer_reviewed"]
        if review:
            self.assertTrue(self.app.button(key="absence_transfer_save").disabled)
            review[0].set_value(True).run()
            self.check_app()

    def save(self):
        self.assertFalse(self.app.button(key="absence_transfer_save").disabled)
        self.app.button(key="absence_transfer_save").click().run()
        self.check_app()
        self.assertFalse(self.app.error, [error.value for error in self.app.error])

    def test_same_day_absence_row_can_transfer_one_of_two_slots_to_next_month(self):
        day = self.today.isoformat()
        self.fixture.write("monthly_schedule.csv", [
            dict(date=day, student_id="002", slot=slot, session_type="授業", reason="通常")
            for slot in ("1", "2")
        ])
        self.fixture.write("seat_assignments.csv", [
            dict(date=day, student_id="002", slot="1", seat_no="A1"),
            dict(date=day, student_id="002", slot="2", seat_no="A1"),
            dict(date=day, student_id="2", slot="1", seat_no="A2"),
        ])
        self.launch_attendance()
        self.save_attendance_absence("002")
        self.assertNotIn(f"att_save_{day}_002", {b.key for b in self.app.button})
        self.assertEqual(self.read_csv("attendance_log.csv")["kind"].tolist(), ["absence"])
        self.assertEqual(self.read_csv("seat_assignments.csv")["student_id"].tolist(), ["2"])
        self.assertEqual(self.read_csv("schedule_overrides.csv")[["slot", "action"]].values.tolist(), [
            ["1", "キャンセル"], ["2", "キャンセル"],
        ])
        unchanged = self.snapshot("attendance_log.csv", "monthly_schedule.csv", "seat_assignments.csv")

        self.app.button(key=f"att_makeup_open_{day}_002").click().run()
        self.check_app()
        self.assertTrue(self.app.toggle(key="absence_transfer_open").value)
        panel = self.app.main.get_by_key(f"att_makeup_panel_{day}_002")
        self.assertEqual(panel.date_input(key="absence_transfer_source_date").value, self.today)
        self.assertEqual(panel.selectbox(key="absence_transfer_student").value, "002")
        source = self.app.selectbox(key="absence_transfer_source_slot")
        self.assertIsNone(source.value)
        self.assertEqual(source.options, ["1コマ", "2コマ"])
        self.assertNotIn("absence_transfer_save", {b.key for b in self.app.button})
        source.set_value("2").run()
        self.app.radio(key="absence_transfer_mode").set_value("新しい予定を登録").run()
        self.choose_destination(self.next_month, "2")
        self.acknowledge_if_needed()
        self.app.session_state["monthly_schedule_edit_dirty"] = True
        self.app.run()
        self.assertTrue(self.app.button(key="absence_transfer_save").disabled)
        self.assertFalse((self.fixture.data / "absence_makeups.json").exists())
        self.app.session_state["monthly_schedule_edit_dirty"] = False
        self.app.run()
        self.save()

        self.assertEqual(self.snapshot(*unchanged), unchanged)
        overrides = self.read_csv("schedule_overrides.csv")
        self.assertEqual(overrides[["student_id", "date", "slot", "action"]].values.tolist(), [
            ["002", day, "1", "キャンセル"],
            ["002", day, "2", "キャンセル"],
            ["002", self.next_month.isoformat(), "2", "追加"],
        ])
        ledger = json.loads((self.fixture.data / "absence_makeups.json").read_text())
        self.assertEqual([row["source_slot"] for row in ledger["links"]], ["2"])
        self.app.run()
        self.check_app()
        self.assertNotIn("absence_transfer_save", {button.key for button in self.app.button})
        self.assertTrue(any("振替済み" in node.value for node in self.app.success))

    def test_past_absence_chooses_one_of_multiple_slots_and_links_existing_plan(self):
        source, destination = self.last_month.isoformat(), self.next_month.isoformat()
        self.fixture.write("attendance_log.csv", [
            dict(date=source, student_id=sid, kind="absence", memo="架空の欠席")
            for sid in ("002", "2")
        ])
        self.fixture.write("monthly_schedule.csv", [
            dict(date=source, student_id="002", slot=slot, session_type="授業", reason="通常")
            for slot in ("1", "2")
        ] + [
            dict(date=source, student_id="2", slot="1", session_type="授業", reason="通常"),
            dict(date=destination, student_id="002", slot="3", session_type="授業", reason="通常"),
            dict(date=destination, student_id="2", slot="3", session_type="授業", reason="通常"),
        ])
        self.fixture.write("schedule_overrides.csv", [
            dict(date=source, student_id=sid, slot=slot, action="キャンセル", note="架空の欠席")
            for sid, slot in (("002", "1"), ("002", "2"), ("2", "1"))
        ])
        unchanged = self.snapshot(
            "attendance_log.csv", "monthly_schedule.csv", "seat_assignments.csv", "schedule_overrides.csv",
        )
        self.launch_attendance()
        self.open_transfer()
        self.app.date_input(key="absence_transfer_source_date").set_value(self.last_month).run()
        self.app.selectbox(key="absence_transfer_student").set_value("002").run()
        slots = self.app.selectbox(key="absence_transfer_source_slot")
        self.assertIn(slots.value, (None, ""))
        self.assertEqual(self.snapshot(*unchanged), unchanged)
        slots.set_value("2").run()
        self.assertTrue(any("要確認" in node.value for node in self.app.warning))
        self.app.radio(key="absence_transfer_mode").set_value("既存の予定と結び付ける").run()
        self.choose_destination(self.next_month, "3")
        self.save()

        self.assertEqual(self.snapshot(*unchanged), unchanged)
        self.assertTrue(any("振替済み" in node.value for node in self.app.success))
        self.app.selectbox(key="absence_transfer_source_slot").set_value("1").run()
        self.assertTrue(any("要確認" in node.value for node in self.app.warning))
        self.app.radio(key="absence_transfer_mode").set_value("新しい予定を登録").run()
        self.choose_destination(self.next_month, "4")
        self.assertTrue(self.app.button(key="absence_transfer_save").disabled)
        self.app.checkbox(key="absence_transfer_reviewed").set_value(True).run()
        self.assertFalse(self.app.button(key="absence_transfer_save").disabled)
        self.app.selectbox(key="absence_transfer_destination_slot").set_value("1").run()
        self.assertFalse(self.app.checkbox(key="absence_transfer_reviewed").value)
        self.assertTrue(self.app.button(key="absence_transfer_save").disabled)
        self.assertEqual(self.snapshot(*unchanged), unchanged)


class AbsenceTransferStorageTests(RegressionCase):
    today = date(2026, 11, 1)
    historical = date(2026, 10, 5)
    destination = date(2026, 12, 10)

    def setUp(self):
        super().setUp()
        self.headers = json.loads((Path(__file__).parent / "fixtures/csv_headers.json").read_text())
        for name in (
            "students.csv", "student_schedule.csv", "timeslots.csv", "attendance_log.csv",
            "schedule_overrides.csv", "monthly_schedule.csv", "seat_assignments.csv", "transfer_inbox.csv",
        ):
            self.write(name, [])
        self.write("students.csv", [
            dict(student_id=sid, display_name=f"テスト {sid}（架空）", is_active="true")
            for sid in ("002", "2")
        ])
        self.write("timeslots.csv", [
            dict(weekday=weekday, slot=slot, start=f"1{int(slot) + 3}:00", end=f"1{int(slot) + 4}:00")
            for weekday in "月火水木金土日"
            for slot in ("1", "2", "3", "4")
        ])
        self.write("attendance_log.csv", [
            dict(date=day.isoformat(), student_id=sid, kind="absence", memo="架空の欠席")
            for day, sid in ((self.historical, "002"), (self.historical, "2"), (self.today, "002"))
        ])
        source_points = ((self.historical, "002", "1"), (self.historical, "002", "2"),
                         (self.historical, "2", "1"), (self.today, "002", "1"))
        self.write("monthly_schedule.csv", [
            dict(date=day.isoformat(), student_id=sid, slot=slot, session_type="授業", reason="通常")
            for day, sid, slot in source_points + ((self.destination, "002", "3"), (self.destination, "2", "3"))
        ])
        self.write("schedule_overrides.csv", [
            dict(date=day.isoformat(), student_id=sid, slot=slot, action="キャンセル", note="架空の欠席")
            for day, sid, slot in source_points
        ])
        self.ledger = self.data / "absence_makeups.json"
        self.overrides = self.data / "schedule_overrides.csv"
        self.ns["MONTHLY_SCHEDULE_CONFIRMATION_JSON"] = self.data / "monthly_schedule_confirmation.json"

    def write(self, name, rows):
        pd.DataFrame(rows).reindex(columns=self.headers[name], fill_value="").to_csv(self.data / name, index=False)

    def service(self, publish=None):
        from absence_makeup import AbsenceMakeup
        from classroom_csv import write_csv_batch

        return AbsenceMakeup(
            data_dir=self.data,
            today=self.today,
            normalize_slot=self.ns["normalize_slot"],
            normalize_action=self.ns["normalize_action_value"],
            resolve_overrides=self.ns["resolve_schedule_override_history"],
            build_plan=self.ns["build_daily_plan_for_date"],
            prepare_days=self.ns["prepare_monthly_calendar_days"],
            active_plan=self.ns["_active_plan_rows"],
            validate_destination=self.ns["validate_schedule_destination"],
            publish=publish or write_csv_batch,
        )

    def snapshots(self):
        return {
            name: (self.data / name).read_bytes()
            for name in ("monthly_schedule.csv", "attendance_log.csv", "seat_assignments.csv", "schedule_overrides.csv")
        }

    def read_links(self):
        return json.loads(self.ledger.read_text(encoding="utf-8"))["links"]

    def test_review_requires_confirmation_and_existing_attachment_only_writes_ledger(self):
        service = self.service()
        self.assertEqual(set(service.absence_days()), {self.today, self.historical})
        self.assertEqual(set(service.absences(self.historical)), {"002", "2"})
        self.assertEqual(set(service.sources(self.historical, "002")), {"1", "2"})
        self.assertEqual(set(service.sources(self.historical, "2")), {"1"})
        self.assertEqual(service.status("002", self.historical, "2").state, "review")
        initial = self.snapshots()

        with self.assertRaises(ValueError):
            service.save("002", self.historical, "2", self.destination, "4", existing=False)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.snapshots(), initial)

        service.save("002", self.historical, "2", self.destination, "3", existing=True)
        link = self.read_links()[0]
        self.assertEqual(
            [link[name] for name in ("student_id", "source_date", "source_slot", "target_date", "target_slot")],
            ["002", self.historical.isoformat(), "2", self.destination.isoformat(), "3"],
        )
        self.assertEqual(self.snapshots(), initial)
        self.assertEqual(self.service().status("002", self.historical, "2").state, "linked")
        self.assertEqual(self.service().status("2", self.historical, "1").state, "review")

    def test_registered_source_and_claimed_destination_cannot_be_used_twice(self):
        service = self.service()
        service.save("002", self.historical, "1", self.destination, "3", existing=True)
        before = self.snapshots()
        ledger_before = self.ledger.read_bytes()

        with self.assertRaises(ValueError):
            self.service().save("002", self.historical, "1", self.destination, "4",
                                existing=False, confirmed_unregistered=True)
        with self.assertRaises(ValueError):
            self.service().save("002", self.historical, "2", self.destination, "3", existing=True)

        self.assertEqual(self.ledger.read_bytes(), ledger_before)
        self.assertEqual(self.snapshots(), before)

    def test_inbox_pending_transfer_blocks_a_second_registration(self):
        self.write("transfer_inbox.csv", [
            dict(student_id="002", request_type="振替", source_date=self.historical.isoformat(),
                 source_slot="01", requested_date=self.destination.isoformat(), slot="3", status="pending"),
        ])
        service = self.service()
        self.assertEqual(service.status("002", self.historical, "1").state, "pending")
        before = self.snapshots()
        with self.assertRaisesRegex(ValueError, "承認待ち"):
            service.save("002", self.historical, "1", self.destination, "4",
                         existing=False, confirmed_unregistered=True)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.snapshots(), before)

    def test_approved_inbox_relationship_constrains_existing_destination(self):
        self.write("transfer_inbox.csv", [
            dict(student_id="002", request_type="振替", source_date=self.historical.isoformat(),
                 source_slot="1", requested_date=self.destination.isoformat(), slot="3", status="approved"),
        ])
        service = self.service()
        status = service.status("002", self.historical, "1")
        self.assertEqual((status.state, status.target), ("review", (self.destination, "3")))
        before = self.snapshots()
        with self.assertRaisesRegex(ValueError, "過去の振替記録"):
            service.save("002", self.historical, "1", self.destination, "4",
                         existing=False, confirmed_unregistered=True)
        self.assertFalse(self.ledger.exists())
        service.save("002", self.historical, "1", self.destination, "3", existing=True)
        self.assertEqual(self.snapshots(), before)
        self.assertEqual(self.service().status("002", self.historical, "1").state, "linked")

    def test_explicit_import_relationship_constrains_existing_destination(self):
        pd.DataFrame([dict(
            student_id="002", request_type="lesson_transfer", source_date=self.historical.isoformat(),
            source_slot="01", requested_date=self.destination.isoformat(), requested_slot="03",
        )]).to_csv(self.data / "seat_transfer_import_log.csv", index=False)
        service = self.service()
        status = service.status("002", self.historical, "1")
        self.assertEqual((status.state, status.target), ("review", (self.destination, "3")))
        before = self.snapshots()
        with self.assertRaisesRegex(ValueError, "過去の振替記録"):
            service.save("002", self.historical, "1", self.destination, "4", existing=True)
        self.assertFalse(self.ledger.exists())
        service.save("002", self.historical, "1", self.destination, "3", existing=True)
        self.assertEqual(self.snapshots(), before)
        self.assertEqual(self.service().status("002", self.historical, "1").state, "linked")

    def test_unlinked_old_manual_transfer_requires_review_even_for_todays_absence(self):
        rows = pd.read_csv(self.overrides, dtype=str, keep_default_na=False)
        previous = dict(student_id="002", date=self.destination.isoformat(), slot="4", action="追加",
                        session_type="授業", note="月カレンダー手動振替 / 振替追加")
        self.write("schedule_overrides.csv", [*rows.to_dict("records"), previous])
        before = self.snapshots()
        service = self.service()
        status = service.status("002", self.today, "1")
        self.assertEqual((status.state, status.target), ("review", None))
        with self.assertRaisesRegex(ValueError, "振替が未登録"):
            service.save("002", self.today, "1", self.destination, "2", existing=False)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.snapshots(), before)

    def test_occupied_destination_with_same_student_is_rejected_for_new_plan(self):
        before = self.snapshots()
        with self.assertRaises(ValueError):
            self.service().save("002", self.today, "1", self.destination, "3",
                                existing=False, confirmed_unregistered=True)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.snapshots(), before)

    def test_existing_destination_must_belong_to_the_exact_student(self):
        monthly = self.data / "monthly_schedule.csv"
        rows = pd.read_csv(monthly, dtype=str, keep_default_na=False)
        matching = rows["student_id"].eq("002") & rows["date"].eq(self.destination.isoformat())
        rows.loc[~matching].to_csv(monthly, index=False)
        before = self.snapshots()
        with self.assertRaises(ValueError):
            self.service().save("002", self.historical, "1", self.destination, "3", existing=True)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.snapshots(), before)

    def test_confirmed_historical_source_can_create_one_future_plan(self):
        original = self.snapshots()
        self.service().save("002", self.historical, "2", self.destination, "4",
                            existing=False, confirmed_unregistered=True)
        self.assertEqual(len(self.read_links()), 1)
        data = pd.read_csv(self.overrides, dtype=str, keep_default_na=False)
        selected = data.loc[data["date"].eq(self.destination.isoformat())]
        self.assertEqual(selected[["student_id", "slot", "action", "session_type"]].values.tolist(),
                         [["002", "4", "追加", "授業"]])
        original.pop("schedule_overrides.csv")
        self.assertEqual({name: (self.data / name).read_bytes() for name in original}, original)

    def test_deleted_link_target_does_not_allow_second_transfer(self):
        self.service().save("002", self.historical, "1", self.destination, "3", existing=True)
        monthly = self.data / "monthly_schedule.csv"
        rows = pd.read_csv(monthly, dtype=str, keep_default_na=False)
        old_target = rows["student_id"].eq("002") & rows["date"].eq(self.destination.isoformat())
        rows.loc[~old_target].to_csv(monthly, index=False)
        before = self.snapshots()
        ledger_before = self.ledger.read_bytes()

        service = self.service()
        self.assertEqual(service.status("002", self.historical, "1").state, "stale")
        with self.assertRaises(ValueError):
            service.save("002", self.historical, "1", self.destination, "4",
                         existing=False, confirmed_unregistered=True)
        self.assertEqual(self.ledger.read_bytes(), ledger_before)
        self.assertEqual(self.snapshots(), before)

    def test_destination_outside_enrollment_is_rejected_without_writes(self):
        self.write("students.csv", [
            dict(student_id="002", display_name="退会予定（架空）",
                 is_active="true", join_date="2025-01-01", leave_date="2026-11-30"),
            dict(student_id="2", display_name="別生徒（架空）", is_active="true"),
        ])
        before = self.snapshots()
        with self.assertRaises(ValueError):
            self.service().save("002", self.today, "1", self.destination, "4",
                                existing=False, confirmed_unregistered=True)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.snapshots(), before)

    def test_publication_failure_preserves_cancelled_source_and_original_records(self):
        initial = self.snapshots()
        replace = Path.replace
        destination = self.ledger.resolve()

        def fail_ledger(stage, target):
            if target == destination and stage.name.endswith(".stage.tmp"):
                self.assertNotEqual(self.overrides.read_bytes(), initial["schedule_overrides.csv"])
                raise PermissionError("synthetic ledger write failure")
            return replace(stage, target)

        with patch.object(Path, "replace", fail_ledger), self.assertRaisesRegex(OSError, "synthetic ledger write failure"):
            self.service().save("002", self.today, "1", self.destination, "4",
                                existing=False, confirmed_unregistered=True)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.snapshots(), initial)
        self.assertEqual(list(self.data.glob("*.tmp")), [])

    def test_stale_source_signature_stops_publication(self):
        from classroom_csv import write_csv_batch

        initial = self.snapshots()
        attendance = self.data / "attendance_log.csv"

        def changed_before_write(writes, **options):
            changed = pd.read_csv(attendance, dtype=str, keep_default_na=False)
            changed.loc[changed["date"].eq(self.today.isoformat()), "kind"] = "lesson"
            changed.to_csv(attendance, index=False)
            return write_csv_batch(writes, **options)

        with self.assertRaises(OSError):
            self.service(changed_before_write).save("002", self.today, "1", self.destination, "4",
                                                    existing=False, confirmed_unregistered=True)
        self.assertFalse(self.ledger.exists())
        self.assertNotEqual(attendance.read_bytes(), initial.pop("attendance_log.csv"))
        self.assertEqual({name: (self.data / name).read_bytes() for name in initial}, initial)
