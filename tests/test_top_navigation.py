"""Top shortcuts use the existing routes; all app writes stay in temporary data."""
from datetime import date
import unittest
import pandas as pd
from streamlit.testing.v1 import AppTest


class TopNavigationTests(unittest.TestCase):
    def setUp(self):
        from .test_progress_ui import ProgressUiTests
        f = ProgressUiTests(); f.setUp(); self.addCleanup(f.doCleanups)
        self.f = f
        self.at = AppTest.from_file(str(f.app), default_timeout=40)
        self.at.session_state['auth_ok'] = True
        self.at.session_state['sidebar_student'] = 'テスト生徒01（架空）'
        self.at.run()
        self.check()

    def check(self):
        self.assertFalse(self.at.exception, [e.message for e in self.at.exception])
        self.assertEqual(len([b for b in self.at.button if str(b.key).startswith('app_nav_')]), 5)

    def nav(self, label):
        self.at.button(key='app_nav_'+label).click().run()
        self.check()
        self.assertEqual(self.at.button(key='app_nav_'+label).proto.type, 'primary')

    def test_viewer_routes_sidebar_and_progress_draft(self):
        self.nav('進捗')
        self.assertEqual(self.at.radio(key='page_widget').value, '閲覧')
        self.assertEqual(self.at.radio(key='daily_input_mode').value, '進捗登録')
        key = 'curr_state_DEMO001_DEMO_C01_DEMO_T01'
        self.at.selectbox(key=key).set_value('完了').run()
        self.nav('出席'); self.nav('進捗')
        self.assertEqual(self.at.selectbox(key=key).value, '完了')
        self.assertEqual(self.at.selectbox(key='sidebar_student').value, 'テスト生徒01（架空）')
        self.nav('確認')
        self.assertEqual(self.at.radio(key='view_mode_group').value, 'たまに見る：確認・一覧')
        self.assertFalse(any(r.key == 'daily_input_mode' for r in self.at.radio))
        self.at.radio(key='view_mode_group').set_value('毎日使う：進捗登録').run()
        self.check()
        self.assertEqual(self.at.button(key='app_nav_進捗').proto.type, 'primary')
        self.at.radio(key='daily_input_mode').set_value('出席登録').run()
        self.assertEqual(self.at.button(key='app_nav_出席').proto.type, 'primary')

    def test_month_seats_staged_data_and_return_selection(self):
        self.f.write('student_schedule.csv', [
            dict(student_id='DEMO001', weekday='月', slot='1', session_type='授業', week_pattern='毎週'),
        ])
        path = self.f.data / 'monthly_schedule.csv'
        before = path.read_bytes(), path.stat().st_mtime_ns
        self.nav('カレンダー')
        self.assertEqual(self.at.radio(key='page_widget').value, '管理（入力）')
        self.assertEqual(self.at.selectbox(key='admin_section_selector').value, '🗓️ 月スケジュール')
        self.at.number_input(key='monthly_schedule_year').set_value(2026)
        self.at.number_input(key='monthly_schedule_month').set_value(12).run()
        mode = 'monthly_view_mode_2026_12'
        self.assertEqual(self.at.radio(key=mode).value, '📅 編集')
        self.at.radio(key=mode).set_value('⚙ 生成').run()
        self.check()
        self.at.button(key='save_monthly_schedule_2026_12').click().run()
        self.check()
        staged = self.at.session_state['monthly_schedule_edit_df'].copy(deep=True)
        self.assertFalse(staged.empty)
        self.assertTrue(self.at.session_state['monthly_schedule_edit_dirty'])
        self.nav('座席')
        self.assertFalse(any(r.label == '表示する機能' for r in self.at.radio))
        self.assertEqual(self.at.selectbox(key='seat_display_slot').label, '座席図に表示するコマ')
        self.at.number_input(key='monthly_schedule_month').set_value(11).run()
        self.check()
        self.assertFalse(any(r.label == '表示する機能' for r in self.at.radio))
        self.assertEqual(self.at.button(key='app_nav_座席').proto.type, 'primary')
        self.at.number_input(key='monthly_schedule_month').set_value(12).run()
        self.check()
        self.nav('カレンダー')
        self.assertEqual(self.at.radio(key=mode).value, '📅 編集')
        pd.testing.assert_frame_equal(self.at.session_state['monthly_schedule_edit_df'], staged)
        self.assertTrue(self.at.session_state['monthly_schedule_edit_dirty'])
        self.nav('進捗')
        self.assertEqual(self.at.selectbox(key='sidebar_student').value, 'テスト生徒01（架空）')
        self.nav('カレンダー')
        self.assertEqual(self.at.number_input(key='monthly_schedule_month').value, 12)
        pd.testing.assert_frame_equal(self.at.session_state['monthly_schedule_edit_df'], staged)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        self.at.radio(key=mode).set_value('🪑 今日の座席').run()
        self.check()
        self.assertEqual(self.at.button(key='app_nav_座席').proto.type, 'primary')
        self.assertEqual(self.at.radio(key=mode).value, '🪑 今日の座席')

    def test_seat_shortcut_does_not_hide_mode_after_manual_navigation(self):
        self.nav('座席')
        self.assertFalse(any(r.label == '表示する機能' for r in self.at.radio))
        self.at.selectbox(key='admin_section_selector').select('👥 生徒管理').run()
        self.check()
        self.at.selectbox(key='admin_section_selector').select('🗓️ 月スケジュール').run()
        self.check()
        mode = next(r for r in self.at.radio if r.label == '表示する機能')
        self.assertEqual(mode.options, ['📅 編集', '🪑 今日の座席', '⚙ 生成'])
        self.at.radio(key=mode.key).set_value('🪑 今日の座席').run()
        self.check()
        self.assertEqual(self.at.radio(key=mode.key).value, '🪑 今日の座席')
        self.assertEqual(self.at.selectbox(key='seat_display_slot').label, '座席図に表示するコマ')

        self.nav('座席')
        self.assertFalse(any(r.label == '表示する機能' for r in self.at.radio))
        self.at.sidebar.radio(key='page_widget').set_value('閲覧').run()
        self.check()
        self.at.sidebar.radio(key='page_widget').set_value('管理（入力）').run()
        self.check()
        self.assertEqual(self.at.selectbox(key='admin_section_selector').value, '🗓️ 月スケジュール')
        self.assertTrue(any(r.label == '表示する機能' for r in self.at.radio))

    def test_single_slot_seat_registration_can_be_revealed_without_writing(self):
        today = date.today().isoformat()
        self.f.write('seat_assignments.csv', [
            dict(date=today, slot='1', seat_no='1', student_id='DEMO001', note='架空の既存席メモ'),
        ])
        path = self.f.data / 'seat_assignments.csv'
        before = path.read_bytes(), path.stat().st_mtime_ns
        toggle = 'show_single_slot_seat_registration'
        note = f'seat_note_{today}_1_1'
        save = f'save_seats_{today}_1'

        self.nav('座席')
        self.assertFalse(self.at.checkbox(key=toggle).value)
        for visible in (False, True, False, True):
            if self.at.checkbox(key=toggle).value != visible:
                self.at.checkbox(key=toggle).set_value(visible).run()
                self.check()
            self.assertEqual(any(w.key == 'seat_register_slot' for w in self.at.selectbox), visible)
            self.assertEqual(any(w.key == note for w in self.at.text_input), visible)
            self.assertEqual(any(w.key == save for w in self.at.button), visible)
            self.assertFalse(any(r.label == '表示する機能' for r in self.at.radio))
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_daily_seat_registration_works_with_single_slot_form_hidden(self):
        today = date.today().isoformat()
        self.f.write('students.csv', [
            dict(student_id=sid, display_name=f'架空生徒{sid}', is_active='true')
            for sid in ('DEMO001', 'DEMO002')
        ])
        self.f.write('monthly_schedule.csv', [
            dict(date=today, slot='1', student_id=sid, session_type='授業')
            for sid in ('DEMO001', 'DEMO002')
        ])
        self.nav('座席')
        self.assertFalse(self.at.checkbox(key='show_single_slot_seat_registration').value)

        self.at.selectbox(key='default_seat_student').set_value('DEMO001').run()
        self.at.selectbox(key='default_seat_no').set_value('1').run()
        self.at.button(key='save_default_seat').click().run()
        self.check()
        defaults = pd.read_csv(self.f.data / 'default_seats.csv', dtype=str)
        self.assertEqual(defaults.set_index('student_id')['default_seat_no'].to_dict(), {'DEMO001': '1'})

        self.at.selectbox(key=f'seat_grid_{today}_1_2').set_value('DEMO002').run()
        self.at.button(key=f'save_seat_grid_{today}').click().run()
        self.check()
        path = self.f.data / 'seat_assignments.csv'
        saved = pd.read_csv(path, dtype=str)
        self.assertEqual(saved[['student_id', 'seat_no']].values.tolist(), [['DEMO002', '2']])

        self.at.button(key=f'auto_assign_default_seats_{today}').click().run()
        self.check()
        self.assertEqual(self.at.selectbox(key=f'seat_grid_{today}_1_1').value, 'DEMO001')
        self.at.selectbox(key=f'seat_grid_{today}_1_3').set_value('DEMO001').run()
        self.check()
        self.assertEqual(self.at.selectbox(key=f'seat_grid_{today}_1_1').value, '')
        self.at.button(key=f'save_seat_grid_{today}').click().run()
        self.check()
        saved = pd.read_csv(path, dtype=str)
        self.assertEqual(saved[['student_id', 'seat_no']].values.tolist(), [
            ['DEMO002', '2'], ['DEMO001', '3'],
        ])

    def test_existing_pending_page_overrides_old_widget_and_admin_menu(self):
        self.at.session_state['pending_page'] = '管理（入力）'
        self.at.run(); self.check()
        self.assertEqual(self.at.radio(key='page_widget').value, '管理（入力）')
        self.at.selectbox(key='admin_section_selector').select('👥 生徒管理').run()
        self.check()
        self.assertTrue(all(b.proto.type == 'secondary' for b in self.at.button if str(b.key).startswith('app_nav_')))
        self.nav('出席')
        self.assertEqual(self.at.session_state['page_state'], '閲覧')
        self.assertEqual(self.at.radio(key='daily_input_mode').value, '出席登録')
