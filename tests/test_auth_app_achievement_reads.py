"""Exercise scoped achievement reads through the isolated dashboard entry point."""

from datetime import date
import json
import unittest

import pandas as pd

import certification_results
from learning_access import LearningTable
import next_stage
import tech_map_events
from .test_auth_app_isolation import (
    IsolatedDashboardFixture, PASSWORD_A, PASSWORD_B, STUDENT, STUDENT_A, STUDENT_B,
)


_DAY_A = date(2025, 11, 3)
_DAY_B = date(2025, 11, 4)
_ACCOUNTS = (
    ("002", "Instructor", PASSWORD_A, STUDENT_A, STUDENT_B, _DAY_A, _DAY_B),
    ("2", "Administrator", PASSWORD_B, STUDENT_B, STUDENT_A, _DAY_B, _DAY_A),
)


def _next_response(student_id, day, answer_id):
    row = dict.fromkeys(next_stage.COLS, "")
    row.update(
        response_id=f"synthetic-response-{student_id}",
        session_id=f"synthetic-session-{student_id}",
        student_id=student_id,
        answered_date=day.isoformat(),
        recorded_at=f"{day.isoformat()}T08:00:00+09:00",
        questionnaire_version=next_stage.VERSION,
        schema_version="1",
        recorded_by="synthetic-recorded-by",
        q1_status="answered",
        q1_answers=json.dumps([{"answer_id": answer_id, "interest_level": 2}]),
        q2_status="not_asked",
        q2_answers="[]",
        q3_status="not_asked",
        q3_answers="[]",
        q4_status="answered",
        q4_memo="非表示の合成回答",
        q5_status="not_asked",
        teacher_memo="非表示の合成教員メモ",
    )
    return row


class IsolatedAchievementReadsTests(IsolatedDashboardFixture, unittest.TestCase):
    def _select_from_page(self, page, account, tables):
        student_id, username, password, name, outside_name, day, outside_day = account
        app = self.login(self.run_app(self.new_app()), username, password)
        app = self.open_page(app, page)
        picker = app.selectbox(key=STUDENT)
        self.assertIsNone(picker.value)
        self.assertEqual(list(picker.options), [name])
        self.assertFalse(app.dataframe)
        self.assertTrue(set(tables).isdisjoint(self.reads))

        picker.set_value(student_id)
        self.run_app(app)
        self.assertEqual(app.selectbox(key=STUDENT).value, student_id)
        self.assertTrue(set(tables).issubset(self.reads))
        self.assertFalse(app.error)
        self.assertFalse(app.warning)
        self.assertEqual({button.label for button in app.button}, {"ログアウト", "アカウント切替"})
        self.assertFalse(app.get("download_button"))
        self.assertFalse(app.get("file_uploader"))
        visible = "\n".join(table.value.to_string(index=False) for table in app.dataframe)
        displayed = "\n".join(
            message.value
            for group in (app.info, app.caption, app.subheader, app.warning, app.error)
            for message in group
        )
        self.assertIn(day.isoformat(), visible)
        self.assertNotIn(outside_day.isoformat(), visible)
        self.assertNotIn(outside_name, visible + displayed)
        return app, visible + displayed

    def test_tech_map_views_only_selected_students_structured_events(self):
        self.configure_tables({
            LearningTable.TECH_EVENTS: pd.DataFrame.from_records([
                tech_map_events.make_event("002", "python", "experienced", _DAY_A, note="非表示のTECH合成メモA"),
                tech_map_events.make_event("2", "python", "intro_completed", _DAY_B, note="非表示のTECH合成メモB"),
            ], columns=tech_map_events.COLS),
        })
        for account, milestone, outside_milestone in (
            (_ACCOUNTS[0], "学んだ", "入門クリア"),
            (_ACCOUNTS[1], "入門クリア", "学んだ"),
        ):
            with self.subTest(student_id=account[0]):
                app, visible = self._select_from_page("TECH MAP", account, (LearningTable.TECH_EVENTS,))
                self.assertEqual(list(app.dataframe[1].value.columns), ["技術", "操作", "状態", "記録日"])
                self.assertEqual(len(app.dataframe[1].value), 1)
                self.assertIn(milestone, visible)
                self.assertNotIn(outside_milestone, visible)
                self.assertNotIn("非表示のTECH合成メモ", visible)

    def test_certification_map_views_scoped_passes_without_memos_or_warnings(self):
        self.configure_tables({
            LearningTable.EXAM_RESULTS: pd.DataFrame.from_records([
                ("002", "2", "合格", _DAY_A.isoformat(), "非表示の検定合成メモA"),
                ("2", "1", "合格", _DAY_B.isoformat(), "非表示の検定合成メモB"),
                ("2", "未定義の合成級", "合格", _DAY_B.isoformat(), "非表示の検定合成メモB"),
            ], columns=("student_id", "grade", "result", "pass_date", "memo")),
            LearningTable.CERT_EVENTS: pd.DataFrame.from_records([
                certification_results.make_record("002", "pken_2", _DAY_A),
                certification_results.make_record("2", "python_3", _DAY_B),
            ], columns=certification_results.COLS),
        })
        for account, label, outside_label in (
            (_ACCOUNTS[0], "Silver（2級）", "Gold（1級）"),
            (_ACCOUNTS[1], "Gold（1級）", "Silver（2級）"),
        ):
            with self.subTest(student_id=account[0]):
                app, visible = self._select_from_page(
                    "CERTIFICATION MAP", account, (LearningTable.EXAM_RESULTS, LearningTable.CERT_EVENTS),
                )
                self.assertEqual(len(app.dataframe[0].value), 2)
                self.assertEqual(len(app.dataframe[1].value), 1)
                self.assertIn(label, visible)
                self.assertNotIn(outside_label, visible)
                for excluded in ("非表示の検定合成メモ", "未定義の合成級", "対応が未設定のScratch級"):
                    self.assertNotIn(excluded, visible)

    def test_next_stage_views_scoped_metadata_without_any_response_content(self):
        self.configure_tables({
            LearningTable.NEXT_STAGE: pd.DataFrame.from_records([
                _next_response("002", _DAY_A, "unity"),
                _next_response("2", _DAY_B, "javascript"),
            ], columns=next_stage.COLS),
        })
        for account in _ACCOUNTS:
            with self.subTest(student_id=account[0]):
                app, visible = self._select_from_page("NEXT STAGE", account, (LearningTable.NEXT_STAGE,))
                self.assertEqual(list(app.dataframe[0].value.columns), ["回答日", "設問版", "記録種別"])
                self.assertEqual(len(app.dataframe[0].value), 1)
                self.assertIn(next_stage.VERSION, visible)
                for excluded in (
                    "unity", "javascript", "非表示の合成回答", "非表示の合成教員メモ",
                    "synthetic-recorded-by", "synthetic-response-", "synthetic-session-",
                ):
                    self.assertNotIn(excluded, visible)
