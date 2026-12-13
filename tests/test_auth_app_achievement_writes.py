"""Exercise isolated achievement writes through the dashboard forms."""

from datetime import date
import unittest

import pandas as pd

from auth_permissions import Operation, Role
import certification_results
from learning_access import LearningTable
import next_stage
import tech_map_events
from .test_auth_app_achievement_reads import _next_response
from .test_auth_app_isolation import IsolatedDashboardFixture, STUDENT


_FIRST_DAY = date(2025, 10, 2)
_CORRECTED_DAY = date(2025, 10, 3)
_OUTSIDE_DAY = date(2025, 10, 4)
_WRITE_PERMISSIONS = {Operation.REGISTER, Operation.CORRECT, Operation.CANCEL}


class IsolatedAchievementWriteTests(IsolatedDashboardFixture, unittest.TestCase):
    def _ready(self, tables):
        policy = {
            **self.directory.policy,
            Role.INSTRUCTOR: self.directory.policy[Role.INSTRUCTOR] | _WRITE_PERMISSIONS,
        }
        self.change_directory(policy=policy, revision="synthetic-achievement-writes")
        self.configure_tables(tables, enable_writes=True)
        return self.login(self.run_app(self.new_app()))

    def _records(self, table):
        return self.stored_rows(table).to_dict("records")

    def _submit_append(self, app, table, **fields):
        before = self._records(table)
        self.submit_write(app, **fields)
        self.assertFalse(app.error)
        self.assertTrue(app.success)
        after = self._records(table)
        self.assertEqual(after[:-1], before)
        self.assertEqual(after[-1]["student_id"], "002")
        return after[-1]

    def _assert_next_answers_hidden(self, app):
        visible = [
            table.value.to_string(index=False) for table in app.dataframe
        ] + [
            message.value for group in (app.info, app.caption, app.warning, app.error, app.success) for message in group
        ] + [
            field.value or "" for field in app.text_input
        ]
        joined = "\n".join(visible)
        for private in ("非表示の合成回答", "非表示の合成教員メモ", "新しい合成回答"):
            self.assertNotIn(private, joined)
        self.assertFalse(app.get("download_button"))

    def test_tech_register_correct_invalidate_preserves_literal_other_id_and_history(self):
        table = LearningTable.TECH_EVENTS
        outside = tech_map_events.make_event("2", "python", "experienced", _OUTSIDE_DAY, note="合成の対象外メモ")
        app = self._ready({table: pd.DataFrame.from_records([outside], columns=tech_map_events.COLS)})

        self.start_write(app, "TECH MAP", "tech_record", "002")
        first = self._submit_append(
            app, table, technology="Python", milestone="学んだ", event_date=_FIRST_DAY.isoformat(),
        )
        self.assertEqual(first["event_type"], "record")
        self.assertEqual(first["technology_id"], "python")
        self.assertEqual(self._records(table)[0], outside)

        self.start_write(app, "TECH MAP", "tech_correct", "002")
        corrected = self._submit_append(
            app, table, event_id=first["event_id"], event_date=_CORRECTED_DAY.isoformat(), reason="合成日付訂正",
        )
        self.assertEqual(corrected["event_type"], "correction")
        self.assertEqual(corrected["target_event_id"], first["event_id"])
        self.assertEqual(corrected["event_date"], _CORRECTED_DAY.isoformat())

        self.start_write(app, "TECH MAP", "tech_invalidate", "002")
        terminal = self._submit_append(app, table, event_id=corrected["event_id"], reason="合成の無効化")
        self.assertEqual(terminal["event_type"], "invalidation")
        self.assertEqual(terminal["target_event_id"], corrected["event_id"])
        self.assertEqual(self._records(table), [outside, first, corrected, terminal])

    def test_certification_register_correct_cancel_leaves_scratch_and_other_id_intact(self):
        table = LearningTable.CERT_EVENTS
        scratch = pd.DataFrame.from_records(
            [("002", "2", "合格", _FIRST_DAY.isoformat(), "合成点", "合成メモ")],
            columns=("student_id", "grade", "result", "pass_date", "score", "memo"),
        )
        outside = certification_results.make_record("2", "python_3", _OUTSIDE_DAY)
        app = self._ready({
            table: pd.DataFrame.from_records([outside], columns=certification_results.COLS),
            LearningTable.EXAM_RESULTS: scratch,
        })

        self.start_write(app, "CERTIFICATION MAP", "cert_register", "002")
        first = self._submit_append(app, table, certification_id="python_3", exam_date=_FIRST_DAY.isoformat())
        self.assertEqual(first["action"], "record")
        self.assertEqual(first["certification_id"], "python_3")

        self.start_write(app, "CERTIFICATION MAP", "cert_correct", "002")
        corrected = self._submit_append(app, table, event_id=first["event_id"], exam_date=_CORRECTED_DAY.isoformat())
        self.assertEqual(corrected["action"], "correction")
        self.assertEqual(corrected["target_event_id"], first["event_id"])
        self.assertEqual(corrected["exam_date"], _CORRECTED_DAY.isoformat())

        self.start_write(app, "CERTIFICATION MAP", "cert_cancel", "002")
        terminal = self._submit_append(app, table, event_id=corrected["event_id"])
        self.assertEqual(terminal["action"], "cancellation")
        self.assertEqual(terminal["target_event_id"], corrected["event_id"])
        self.assertEqual(self._records(table), [outside, first, corrected, terminal])
        self.assertEqual(self._records(LearningTable.EXAM_RESULTS), scratch.to_dict("records"))

    def test_next_stage_register_date_correct_and_invalidate_never_return_answers_or_memos(self):
        table = LearningTable.NEXT_STAGE
        original = _next_response("002", _FIRST_DAY, "unity")
        outside = _next_response("2", _OUTSIDE_DAY, "javascript")
        app = self._ready({table: pd.DataFrame.from_records([original, outside], columns=next_stage.COLS)})

        self.start_write(app, "NEXT STAGE", "next_register", "002")
        first = self._submit_append(
            app, table, answered_date=_FIRST_DAY.isoformat(), q1_choice="Scratch",
            q2_choice="今回は質問していない", q3_choice="今回は質問していない",
            q4_status="回答あり", q4_memo="新しい合成回答", q5_status="今回は質問していない", q5_memo="",
        )
        self.assertEqual(first["q4_memo"], "新しい合成回答")
        self.assertEqual(first["teacher_memo"], "")

        app.selectbox(key=STUDENT).set_value("002")
        self.run_app(app)
        self._assert_next_answers_hidden(app)
        self.start_write(app, "NEXT STAGE", "next_correct", "002")
        self._assert_next_answers_hidden(app)
        corrected = self._submit_append(
            app, table, event_id=original["response_id"], answered_date=_CORRECTED_DAY.isoformat(), reason="合成日付訂正",
        )
        self.assertEqual(corrected["supersedes_response_id"], original["response_id"])
        self.assertEqual(corrected["answered_date"], _CORRECTED_DAY.isoformat())
        for field in ("q1_answers", "q4_memo", "teacher_memo"):
            self.assertEqual(corrected[field], original[field])
        self._assert_next_answers_hidden(app)

        self.start_write(app, "NEXT STAGE", "next_invalidate", "002")
        terminal = self._submit_append(app, table, event_id=corrected["response_id"], reason="合成の無効化")
        self.assertTrue(next_stage.is_invalidation(terminal))
        self.assertEqual(terminal["supersedes_response_id"], corrected["response_id"])
        for field in ("q1_answers", "q4_memo", "teacher_memo"):
            self.assertEqual(terminal[field], "")
        self.assertEqual(self._records(table), [original, outside, first, corrected, terminal])
        self._assert_next_answers_hidden(app)
