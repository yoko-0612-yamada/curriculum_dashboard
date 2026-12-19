"""Exercise related classroom writes with synthetic records and injected failures."""
import ast
import json
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

from classroom_csv import write_csv_batch
from .support import APP, RegressionCase


class ClassroomBatchTests(RegressionCase):
    def setUp(self):
        super().setUp()
        self.clear = Mock()
        self.ns.update(write_csv_batch=write_csv_batch, clear_csv_cache=self.clear)
        self.ns["st"].success = self.messages.append
        self.ns["st"].rerun = lambda: None

    def execute_branch(self, expression):
        tree = ast.parse(APP.read_text(encoding="utf-8"))
        branch, = (
            node for node in ast.walk(tree)
            if isinstance(node, ast.If) and ast.unparse(node.test) == expression
        )
        exec(compile(ast.Module(body=[branch], type_ignores=[]), str(APP), "exec"), self.ns)

    def snapshots(self, paths):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}

    def fail_after_publications(self, target, earlier):
        error = PermissionError("Injected replacement failure")
        replace = Path.replace

        def fail_once(stage, path):
            if path == target.resolve() and stage.name.endswith(".stage.tmp"):
                for changed, before in earlier.items():
                    self.assertNotEqual(changed.read_bytes(), before)
                raise error
            return replace(stage, path)

        return error, patch.object(Path, "replace", fail_once)

    def test_absence_rolls_back_attendance_when_plan_cannot_be_published(self):
        attendance = self.ns["ATTENDANCE_LOG_CSV"]
        overrides = self.ns["SCHEDULE_OVERRIDES_CSV"]
        seats = self.ns["SEAT_ASSIGNMENTS_CSV"]
        att_df = pd.DataFrame([dict(date="2026-12-18", student_id="002", kind="lesson", memo="以前の記録")])
        override_df = pd.DataFrame(
            columns=["student_id", "date", "slot", "action", "start", "end", "session_type", "note"]
        )
        seat_df = pd.DataFrame([
            dict(date="2026-12-19", slot="1", seat_no="A1", student_id="002", note=""),
            dict(date="2026-12-19", slot="1", seat_no="A2", student_id="2", note=""),
        ])
        for frame, path in [(att_df, attendance), (override_df, overrides), (seat_df, seats)]:
            frame.to_csv(path, index=False)
        self.ns.update(
            save_kind="absence", memo="連絡あり", _attendance_storage_count=1,
            sid="002", today=date(2026, 12, 19), att_df=att_df,
            schedule_overrides=override_df, seat_assignments=seat_df,
            today_view=pd.DataFrame([{"student_id": "002", "slot": "1"}]),
        )
        before = self.snapshots([attendance, overrides, seats])
        error, fail = self.fail_after_publications(overrides, {attendance: before[attendance][0]})
        with fail, self.assertRaises(PermissionError) as caught:
            self.execute_branch("save_kind == 'absence'")
        self.assertIs(caught.exception, error)
        self.assertEqual(self.snapshots(before), before)
        self.clear.assert_not_called()
        self.assertEqual(list(self.data.glob("*.tmp")), [])

        self.execute_branch("save_kind == 'absence'")
        self.clear.assert_called_once_with()
        actual = pd.read_csv(attendance, dtype=str, keep_default_na=False)
        self.assertEqual(actual["kind"].tolist(), ["lesson", "absence"])
        self.assertEqual(actual["memo"].tolist(), ["以前の記録", "連絡あり"])
        self.assertEqual(pd.read_csv(seats, dtype=str)["student_id"].tolist(), ["2"])

    def test_transfer_rolls_back_seat_and_plan_when_approval_cannot_be_published(self):
        overrides = self.ns["SCHEDULE_OVERRIDES_CSV"]
        seats = self.ns["SEAT_ASSIGNMENTS_CSV"]
        inbox = self.ns["TRANSFER_INBOX_CSV"]
        override_df = pd.DataFrame(
            columns=["student_id", "date", "slot", "action", "start", "end", "session_type", "note"]
        )
        seat_df = pd.DataFrame([dict(date="2026-12-18", slot="1", seat_no="A1", student_id="S1", note="")])
        inbox_df = pd.DataFrame([
            dict(request_id="TR0001", request_type="振替", student_id="S1",
                 source_date="2026-12-18", source_slot="1", requested_date="2026-12-19",
                 slot="2", session_type="授業", note="", status="pending", approved_at="")
        ])
        for frame, path in [(override_df, overrides), (seat_df, seats), (inbox_df, inbox)]:
            frame.to_csv(path, index=False)
        self.ns.update(
            approve_clicked=True, _rtype="振替", _sid="S1", _d="2026-12-19", _slot="2",
            _source_d="2026-12-18", _source_slot="1", _stype="授業", _note="", _rid="TR0001",
            _r=self.call("load_transfer_inbox").iloc[0],
            students=pd.DataFrame(), students_enrollment_source=pd.DataFrame(),
            student_schedule=pd.DataFrame(), monthly_schedule=pd.DataFrame(), timeslots=pd.DataFrame(),
            require_schedule_destination=lambda *_args: None,
            require_unique_schedule_slot=lambda *_args: None,
        )
        before = self.snapshots([seats, overrides, inbox])
        error, fail = self.fail_after_publications(
            inbox, {seats: before[seats][0], overrides: before[overrides][0]},
        )
        with fail, self.assertRaises(PermissionError) as caught:
            self.execute_branch("approve_clicked")
        self.assertIs(caught.exception, error)
        self.assertEqual(self.snapshots(before), before)
        self.clear.assert_not_called()
        self.assertEqual(list(self.data.glob("*.tmp")), [])

        self.execute_branch("approve_clicked")
        self.clear.assert_called_once_with()
        self.assertTrue(pd.read_csv(seats).empty)
        self.assertEqual(pd.read_csv(overrides)["action"].tolist(), ["キャンセル", "追加"])
        self.assertEqual(pd.read_csv(inbox).loc[0, "status"], "approved")

    def test_rollback_removes_a_file_created_by_the_batch(self):
        absent = self.data / "missing.csv"
        blocked = self.data / "blocked.csv"
        blocked.write_bytes(b"old\n")
        error, fail = self.fail_after_publications(blocked, {absent: b""})
        with fail, self.assertRaises(PermissionError) as caught:
            write_csv_batch([(absent, pd.DataFrame({"x": [1]})), (blocked, pd.DataFrame({"x": [2]}))])
        self.assertIs(caught.exception, error)
        self.assertFalse(absent.exists())
        self.assertEqual(blocked.read_bytes(), b"old\n")
        self.assertEqual(list(self.data.glob("*.tmp")), [])

    def test_monthly_correction_rolls_back_records_and_history_on_confirmation_failure(self):
        monthly = self.ns["MONTHLY_SCHEDULE_CSV"]
        overrides = self.ns["SCHEDULE_OVERRIDES_CSV"]
        history = self.ns["SCHEDULE_CORRECTION_LOG_CSV"]
        confirmation = self.ns["MONTHLY_SCHEDULE_CONFIRMATION_JSON"]
        day = "2026-10-05"
        lesson = dict(date=day, slot="1", session_type="授業", reason="通常", note="")
        monthly_rows = pd.DataFrame([dict(lesson, student_id=sid) for sid in ("002", "2")])
        override_rows = pd.DataFrame([
            dict(date=day, student_id=sid, slot="1", action="キャンセル",
                 start="", end="", session_type="授業", note=f"{sid}の例外")
            for sid in ("002", "2")
        ])
        earlier_history = pd.DataFrame([dict(lesson, student_id="002", operation="誤登録を訂正")])
        for path, rows in [(monthly, monthly_rows), (overrides, override_rows), (history, earlier_history)]:
            rows.to_csv(path, index=False)
        confirmation.write_text(json.dumps(dict(version=1, confirmed_months=[], confirmed_dates=[])))
        before = self.snapshots([monthly, overrides, history, confirmation])
        error, fail = self.fail_after_publications(
            confirmation, {path: before[path][0] for path in [monthly, overrides, history]},
        )
        correction = dict(lesson, student_id="2", correction_operation="誤登録を訂正")
        corrected_rows = monthly_rows.iloc[:1]

        with fail, self.assertRaises(PermissionError) as caught:
            self.call("save_monthly_schedule_with_confirmation", corrected_rows, corrections=[correction])
        self.assertIs(caught.exception, error)
        self.assertEqual(self.snapshots(before), before)
        self.clear.assert_not_called()
        self.assertEqual(list(self.data.glob("*.tmp")), [])

        self.call("save_monthly_schedule_with_confirmation", corrected_rows, corrections=[correction])
        self.clear.assert_called_once_with()
        for path, ids in [(monthly, ["002"]), (overrides, ["002"]), (history, ["002", "2"])]:
            self.assertEqual(pd.read_csv(path, dtype=str)["student_id"].tolist(), ids)
        self.assertEqual(json.loads(confirmation.read_text())["confirmed_dates"], [day])

    def test_validation_stops_duplicate_target_before_writing(self):
        target = self.data / "demo.csv"
        target.write_bytes(b"old\n")
        replacement = pd.DataFrame({"x": [1]})
        with self.assertRaisesRegex(ValueError, "Duplicate CSV target"):
            write_csv_batch([(target, replacement), (str(target), replacement)])
        self.assertEqual(target.read_bytes(), b"old\n")
