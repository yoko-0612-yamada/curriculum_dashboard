"""Attendance-card-only lazy rendering; common safety work stays active."""
from datetime import date, timedelta
import unittest
import pandas as pd
from streamlit.testing.v1 import AppTest


class InputModeTests(unittest.TestCase):
    def setUp(self):
        from .test_progress_ui import ProgressUiTests
        self.f = ProgressUiTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.day = str(date.today()); self.sid = 'DEMO001'
        self.f.write('monthly_schedule.csv', [dict(student_id=self.sid, date=self.day, slot='1', session_type='授業', reason='通常')])
        self.f.write('timeslots.csv', [dict(slot='1',start_time='15:00',end_time='16:00')])
        self.at = AppTest.from_file(str(self.f.app), default_timeout=40)
        self.at.session_state['auth_ok'] = True

    def run_view(self):
        self.at.run(); self.assertFalse(self.at.exception)

    def nav(self, destination):
        self.at.button(key=f'app_nav_{destination}').click().run()
        self.assertFalse(self.at.exception)

    def test_cards_only_hidden_common_warnings_sync_and_hints_remain(self):
        self.f.write('attendance_log.csv',[dict(student_id=self.sid,date=self.day,kind='lesson')])
        self.f.write('kentei_exam_schedule.csv',[dict(student_id=self.sid,grade='4',exam_date=str(date.today()-timedelta(days=1)))])
        self.f.write('sub_curricula.csv',[dict(sub_id='S',sub_name='サブ',is_active='true')])
        self.f.write('sub_curriculum_items.csv',[dict(sub_id='S',item_id='I',item_name='項目',order=1,is_active='true')])
        self.f.write('student_sub_progress.csv',[dict(student_id=self.sid,sub_id='S',current_item_id='I',is_active='true')])
        self.at.session_state['daily_input_mode']='進捗登録'
        self.at.session_state['sidebar_student']='テスト生徒01（架空）'
        self.run_view()
        self.assertTrue(pd.read_csv(self.f.data/'sub_daily_check.csv').status.eq('pending').any())
        self.assertFalse(any(str(b.key).startswith('att_save_') for b in self.at.button))
        self.assertFalse(any(str(w.key).startswith('att_kind_') for w in self.at.selectbox))
        self.assertTrue(any('検定結果未登録' in w.value for w in self.at.warning))
        self.assertFalse(any('今日の未完了タスク' in w.value for w in self.at.warning))
        self.assertTrue(any('最終確認｜今日の入力状況' in m.value for m in self.at.markdown))
        self.assertTrue(any(str(b.key).startswith('typing_done_') for b in self.at.button))
        hints=dict(self.at.session_state['today_task_hint_map'])
        self.nav('出席')
        summary=next(m.value for m in self.at.markdown if '最終確認｜今日の入力状況' in m.value)
        self.assertIn('タイピング',summary)
        self.assertEqual(dict(self.at.session_state['today_task_hint_map']),hints)
        self.nav('進捗')
        self.f.write('kentei_exam_schedule.csv',[])
        # Keep the selected student without entering the unrelated empty-course input selector.
        self.at.radio(key='view_mode_trial').set_value('検定課題').run()
        courses=pd.read_csv(self.f.data/'curriculum_courses.csv');courses['is_active']='false';courses.to_csv(self.f.data/'curriculum_courses.csv',index=False)
        self.run_view();self.assertEqual(dict(self.at.session_state['today_task_hint_map']),{})
        self.nav('出席');self.assertEqual(dict(self.at.session_state['today_task_hint_map']),{})

    def test_attendance_save_jumps_to_progress_normal_and_exam(self):
        for training in [False,True]:
            with self.subTest(training=training):
                self.f.write('attendance_log.csv',[])
                self.f.write('kentei_training_status.csv',[dict(student_id=self.sid,grade='4',is_training='true')] if training else [])
                self.at.session_state['daily_input_mode']='出席登録'
                self.run_view()
                self.assertNotIn(f'att_save_{self.day}_{self.sid}', {b.key for b in self.at.button})
                self.at.button(key=f'att_details_{self.day}_{self.sid}').click().run()
                self.assertIn(f'att_save_{self.day}_{self.sid}', {b.key for b in self.at.button})
                self.at.checkbox(key=f'att_open_after_save_{self.day}').check().run()
                self.at.button(key=f'att_save_{self.day}_{self.sid}').click().run()
                self.assertFalse(self.at.exception)
                self.assertEqual(self.at.button(key='app_nav_進捗').proto.type,'primary')
                self.assertEqual(self.at.radio(key='view_mode_trial').value,'検定課題' if training else 'カリキュラム課題')
                self.assertEqual(self.at.selectbox(key='sidebar_student').value,'テスト生徒01（架空）')
                self.assertFalse(any(str(b.key).startswith('att_save_') for b in self.at.button))
                self.assertTrue(pd.read_csv(self.f.data/'attendance_log.csv').student_id.eq(self.sid).any())

    def test_attendance_save_opens_exam_progress_safely_with_duplicate_task_ids(self):
        day, sid = self.day, self.sid
        other_sid = "DEMO002"
        self.f.write("students.csv", [
            dict(student_id=student_id, display_name=name, is_active="true")
            for student_id, name in ((sid, "テスト生徒01（架空）"), (other_sid, "テスト生徒02（架空）"))
        ])
        self.f.write("monthly_schedule.csv", [
            dict(student_id=sid, date=day, slot="1", session_type="自習", reason="通常"),
        ])
        self.f.write("attendance_log.csv", [dict(student_id=sid, date=day, kind="selfstudy")])
        self.f.write("kentei_training_status.csv", [dict(student_id=sid, grade="4", is_training="true")])
        self.f.write("kentei_tasks.csv", [
            dict(grade="4", task_id="2", task_name="重複の共通課題", order=1, student_id=""),
            dict(grade="4", task_id=" 2 ", task_name="重複の個別課題", order=2, student_id=sid),
            dict(grade="4", task_id="002", task_name="記録できる課題", order=3, student_id=""),
            dict(grade="3", task_id="2", task_name="別の級の課題", order=1, student_id=""),
        ])
        self.f.write("kentei_progress.csv", [
            dict(student_id=sid, grade="4", task_id="2", is_done="true", is_skip="false",
                 done_date="2026-01-01", note="保持する完了メモ"),
            dict(student_id=sid, grade="4", task_id=" 2 ", is_done="false", is_skip="true",
                 note="保持するスキップメモ"),
            dict(student_id=other_sid, grade="4", task_id="2", is_done="true", is_skip="false",
                 done_date="2026-01-02", note="別の生徒のメモ"),
        ])
        progress_path = self.f.data / "kentei_progress.csv"
        before_progress = pd.read_csv(progress_path, dtype=str, keep_default_na=False)
        master_path = self.f.data / "kentei_tasks.csv"
        before_master = master_path.read_bytes()

        self.run_view()
        self.at.checkbox(key=f"att_open_after_save_{day}").check().run()
        self.at.button(key=f"att_details_{day}_{sid}").click().run()
        self.assertEqual(self.at.selectbox(key=f"att_kind_{day}_{sid}").value, "自習")
        self.at.selectbox(key=f"att_kind_{day}_{sid}").set_value("授業").run()
        self.at.checkbox(key=f"att_count_mismatch_confirm_d410_{day}_{sid}_1").check().run()
        self.at.button(key=f"att_save_{day}_{sid}").click().run()

        attendance = pd.read_csv(self.f.data / "attendance_log.csv", dtype=str, keep_default_na=False)
        self.assertEqual(attendance[["student_id", "date", "kind"]].to_dict("records"), [
            dict(student_id=sid, date=day, kind="lesson"),
        ])
        self.assertFalse(self.at.exception, [error.message for error in self.at.exception])
        self.assertEqual(self.at.button(key="app_nav_進捗").proto.type, "primary")
        self.assertEqual(self.at.radio(key="view_mode_trial").value, "検定課題")
        self.assertEqual(self.at.session_state["_sidebar_selected_student_id"], sid)
        self.assertTrue(any("課題ID" in warning.value and "重複" in warning.value
                            for warning in self.at.warning))
        state_key = f"kentei_state_{sid}_4_002"
        self.assertEqual([widget.key for widget in self.at.selectbox
                          if str(widget.key).startswith("kentei_state_")], [state_key])
        order_inputs = [widget for widget in self.at.number_input
                        if str(widget.key).startswith("kentei_order_edit_")]
        self.assertEqual([widget.key for widget in order_inputs], [f"kentei_order_edit_{sid}_4_002"])
        self.assertTrue(order_inputs[0].proto.disabled)
        self.assertTrue(self.at.button(key=f"kentei_order_save_{sid}_4").disabled)

        self.at.selectbox(key=state_key).set_value("完了").run()
        next(button for button in self.at.button
             if button.label == "💾 保存して出席へ戻る（検定課題）").click().run()
        self.assertFalse(self.at.exception, [error.message for error in self.at.exception])
        self.assertEqual(self.at.button(key="app_nav_出席").proto.type, "primary")
        saved = pd.read_csv(progress_path, dtype=str, keep_default_na=False)
        new_record = saved["student_id"].eq(sid) & saved["grade"].eq("4") & saved["task_id"].eq("002")
        self.assertEqual(saved.loc[new_record, ["is_done", "is_skip", "done_date"]].to_dict("records"), [
            dict(is_done="true", is_skip="false", done_date=day),
        ])
        pd.testing.assert_frame_equal(saved.loc[~new_record].reset_index(drop=True), before_progress)
        self.assertEqual(master_path.read_bytes(), before_master)

    def test_unsaved_attendance_reset_progress_retained_and_saved(self):
        self.at.session_state['sidebar_student']='テスト生徒01（架空）'
        self.run_view()
        self.assertEqual(self.at.button(key='app_nav_出席').proto.type,'primary')
        details=f'att_details_{self.day}_{self.sid}'
        self.at.button(key=details).click().run()
        memo=f'att_memo_{self.day}_{self.sid}'
        self.at.text_input(key=memo).set_value('未保存メモ').run()
        self.at.selectbox(key=f'att_lesson_count_d410_{self.day}_{self.sid}').set_value(2).run()
        normal='curr_state_DEMO001_DEMO_C01_DEMO_T01'
        self.assertFalse(any(w.key == normal for w in self.at.selectbox))
        self.nav('進捗')
        self.at.selectbox(key=normal).set_value('完了').run()
        self.assertEqual(self.at.selectbox(key=normal).value,'完了')
        self.nav('出席')
        self.at.button(key=details).click().run()
        self.assertEqual(self.at.text_input(key=memo).value,'')
        self.assertFalse(any(w.key == normal for w in self.at.selectbox))
        self.assertEqual(self.at.selectbox(key=f'att_lesson_count_d410_{self.day}_{self.sid}').value,1)
        self.at.selectbox(key=f'att_kind_{self.day}_{self.sid}').set_value('自習').run()
        self.nav('進捗');self.nav('出席')
        self.at.button(key=details).click().run()
        self.assertEqual(self.at.selectbox(key=f'att_kind_{self.day}_{self.sid}').value,'授業')
        self.nav('進捗')
        next(b for b in self.at.button if b.label=='💾 保存（カリキュラム課題）').click().run()
        self.assertFalse(self.at.exception)
        self.assertTrue(pd.read_csv(self.f.data/'curriculum_progress.csv').is_done.astype(str).str.lower().eq('true').any())
        self.at.radio(key='view_mode_trial').set_value('検定課題').run()
        self.at.selectbox(key='kentei_state_DEMO001_4_DEMO_K01').set_value('完了').run()
        self.nav('出席');self.nav('進捗')
        self.assertEqual(self.at.selectbox(key='kentei_state_DEMO001_4_DEMO_K01').value,'完了')
        next(b for b in self.at.button if b.label=='💾 保存（検定課題）').click().run()
        self.assertFalse(self.at.exception)
        self.assertTrue(pd.read_csv(self.f.data/'kentei_progress.csv').is_done.astype(str).str.lower().eq('true').any())
        self.nav('確認')
        self.assertFalse(any(w.key=='daily_input_mode' for w in self.at.radio))
