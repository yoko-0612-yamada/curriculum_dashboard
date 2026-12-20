"""Today's shared progress reminder uses actual attendance and keeps records intact."""
from datetime import date
import pandas as pd
from .support import RegressionCase


class SummaryAttendanceNormalizationTests(RegressionCase):
    def test_today_requires_a_lesson_regardless_of_row_order(self):
        today = date(2026, 10, 14)
        path = self.ns["ATTENDANCE_LOG_CSV"]
        pd.DataFrame([
            [str(today), " 002 ", " LESSON "],
            [str(today), "002", "absence"],
            [str(today), "2", "selfstudy"],
            [str(today), "K", " lesson "],
            [str(today), "N", "授業"],
            [str(today), "M", "授業"],
            [str(today), "S", "授業"],
            ["2026-10-13", "P", "lesson"],
            [str(today), "OUT", "lesson"],
        ], columns=["date", "student_id", "kind"]).to_csv(path, index=False)
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        plan = pd.DataFrame([
            [sid, slot, "", name]
            for sid, slot, name in (
                ("002", "10", "同名"), ("2", "2", "同名"), ("002", "2", "同名"),
                ("K", "1", "検定完了"), ("N", "1", "課題完了"), ("M", "1", "要対応"),
                ("S", "3", "進捗なし"), ("P", "1", "前日出席"),
            )
        ], columns=["student_id", "slot", "join_date", "display_name"])
        curriculum = pd.DataFrame([{"student_id": "N", "done_date": str(today)}])
        exam = pd.DataFrame([{"student_id": "K", "date": str(today)}])
        skips = pd.DataFrame([{"student_id": "S", "date": str(today)}])
        attendance = self.call("load_attendance_log", read_only=True)
        original = attendance.copy(deep=True)

        attended, missing = self.call(
            "collect_today_progress_status", plan, today, attendance, curriculum, exam, skips,
        )
        self.assertEqual(attended, {"002", "2", "K", "N", "M", "S", "OUT"})
        self.assertEqual(missing, ["M", "002"])
        pd.testing.assert_frame_equal(attendance, original)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_status_readers_leave_missing_files_absent(self):
        for pathname, loader in [
            ("ATTENDANCE_LOG_CSV", "load_attendance_log"),
            ("PROGRESS_SKIP_OK_CSV", "load_progress_skip_ok"),
            ("TYPING_LOG_CSV", "load_typing_log"),
            ("SUB_DAILY_CHECK_CSV", "load_sub_daily_check"),
        ]:
            with self.subTest(loader=loader):
                self.assertTrue(self.call(loader, read_only=True).empty)
                self.assertFalse(self.ns[pathname].exists())

    def test_attendance_loader_still_distinguishes_read_errors_and_missing_file(self):
        path = self.ns["ATTENDANCE_LOG_CSV"]
        for data in [b"", b"\xff\xfa", b'date,student_id,kind\n"broken']:
            path.write_bytes(data)
            before = (path.read_bytes(), path.stat().st_mtime_ns)
            with self.assertRaises((pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeError)):
                self.call("load_attendance_log", read_only=True)
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        path.write_text("date,student_id,kind,memo\n")
        self.assertTrue(self.call("load_attendance_log", read_only=True).empty)
        path.unlink()
        self.assertTrue(self.call("load_attendance_log").empty)
        self.assertTrue(path.exists())
