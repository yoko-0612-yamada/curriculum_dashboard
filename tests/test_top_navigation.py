"""Top shortcuts use the existing routes; all app writes stay in temporary data."""
from datetime import date, timedelta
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
        if label in ('出席', '進捗', '確認'):
            self.assertFalse({'view_mode_group', 'daily_input_mode'} & {r.key for r in self.at.radio})

    def missing_seat_tables(self):
        frames = [table.value for table in self.at.dataframe]
        return [frame for frame in frames if list(frame.columns) == ['コマ', '生徒', '状態']]

    def test_viewer_routes_sidebar_and_progress_draft(self):
        self.nav('進捗')
        self.assertEqual(self.at.radio(key='page_widget').value, '閲覧')
        self.assertEqual(self.at.radio(key='view_mode_trial').options, ['カリキュラム課題', '検定課題'])
        key = 'curr_state_DEMO001_DEMO_C01_DEMO_T01'
        self.at.selectbox(key=key).set_value('完了').run()
        self.nav('出席')
        self.assertNotIn('view_mode_trial', {r.key for r in self.at.radio})
        self.assertNotIn(key, {w.key for w in self.at.selectbox})
        self.nav('進捗')
        self.assertEqual(self.at.selectbox(key=key).value, '完了')
        self.assertEqual(self.at.selectbox(key='sidebar_student').value, 'テスト生徒01（架空）')
        next(b for b in self.at.button if b.label == '💾 保存（カリキュラム課題）').click().run()
        self.check()
        saved = pd.read_csv(self.f.data / 'curriculum_progress.csv', dtype=str)
        self.assertEqual(saved.loc[saved.task_id == 'DEMO_T01', 'is_done'].str.lower().tolist(), ['true'])

        self.at.radio(key='view_mode_trial').set_value('検定課題').run()
        self.check()
        self.assertIn('kentei_state_DEMO001_4_DEMO_K01', {w.key for w in self.at.selectbox})
        self.nav('確認')
        self.assertNotIn('カリキュラム課題', self.at.radio(key='view_mode_trial').options)
        self.at.radio(key='view_mode_trial').set_value('Scratch検定一覧').run()
        self.check()
        self.assertEqual(self.at.radio(key='view_mode_trial').value, 'Scratch検定一覧')
        self.assertNotIn(key, {w.key for w in self.at.selectbox})
        self.assertFalse(any(b.label.startswith('💾 保存（') for b in self.at.button))

    def test_direct_screens_hide_common_details_and_keep_warnings_and_card_info(self):
        today = date.today().isoformat()
        self.f.write('students.csv', [
            dict(student_id='DEMO001', display_name='テスト生徒01（架空）', is_active='true'),
            dict(student_id='DEMO002', display_name='テスト生徒02（架空）', is_active='true'),
        ])
        self.f.write('monthly_schedule.csv', [
            dict(date=today, student_id=sid, slot='1', session_type='授業')
            for sid in ('DEMO001', 'DEMO002')
        ])
        seats = [
            dict(date=today, student_id='DEMO001', slot='1', seat_no='4'),
            dict(date=today, student_id='DEMO002', slot='2', seat_no='3'),
            dict(date=str(date.today() - timedelta(days=1)), student_id='DEMO002', slot='1', seat_no='3'),
        ]
        self.f.write('seat_assignments.csv', seats)
        self.f.write('kentei_exam_schedule.csv', [
            dict(student_id='DEMO002', grade='4', exam_date=today, note='テスト検定明細'),
        ])
        for label in ('出席', '進捗', '確認'):
            with self.subTest(screen=label):
                self.nav(label)
                headings = [w.value for w in self.at.subheader]
                self.assertFalse(any('検定予定（直近）' in value for value in headings))
                self.assertFalse(any('次に見る候補' in value for value in headings))
                self.assertFalse(any('今日の座席' in value for value in headings))
                self.assertFalse(any(today in value and 'の予定' in value for value in headings))
                self.assertFalse(any('限 /' in w.value and '席：' in w.value for w in self.at.markdown))
                self.assertFalse(any('今日の未完了：' in w.value for w in self.at.markdown))
                self.assertFalse(any('テスト検定明細' in table.value.to_string() for table in self.at.dataframe))
                warnings = [w.value for w in self.at.warning]
                self.assertTrue(any('検定結果未登録' in value for value in warnings))
                seat_warnings = [value.removeprefix('⚠ ') for value in warnings if '座席未登録' in value]
                self.assertEqual(seat_warnings, ['座席未登録の予定が 1 件あります。'] if label == '出席' else [])
                seat_tables = self.missing_seat_tables()
                self.assertEqual(seat_tables, [])
                self.assertEqual(any('今日の未完了タスク' in value for value in warnings), label == '出席')
                if label == '出席':
                    unassigned_row = self.at.main.get_by_key(f'att_row_{today}_DEMO002')
                    self.assertTrue(any('1コマ' in item.value and '未配置' in item.value
                                        for item in unassigned_row.markdown))
                    self.assertNotIn(f'att_save_{today}_DEMO001', {b.key for b in self.at.button})
                    row = self.at.main.get_by_key(f'att_row_{today}_DEMO001')
                    self.assertTrue(any('1コマ' in item.value and '席4' in item.value for item in row.markdown))
                    self.at.button(key=f'att_details_{today}_DEMO001').click().run()
                    self.check()
                    self.assertTrue(any('今日やる予定' in w.value for w in self.at.success))
                    self.assertFalse(self.at.button(key=f'att_save_{today}_DEMO001').disabled)
                else:
                    self.assertNotIn(f'att_save_{today}_DEMO001', {b.key for b in self.at.button})

        self.f.write('seat_assignments.csv', [*seats, dict(date=today, student_id='DEMO002', slot='1', seat_no='3')])
        self.nav('出席')
        self.assertFalse(any('座席未登録' in warning.value for warning in self.at.warning))
        self.assertEqual(self.missing_seat_tables(), [])

    def test_shared_review_panels_only_render_on_attendance(self):
        today = date.today()
        past = today - timedelta(days=1)
        self.f.write('monthly_schedule.csv', [
            dict(student_id='DEMO001', date=str(day), slot='1', session_type='授業')
            for day in (past, today)
        ])
        self.f.write('sub_daily_check.csv', [
            dict(student_id='DEMO001', date=str(past), sub_id='SUB', item_id='ITEM', status='pending'),
        ])
        pd.DataFrame([
            dict(feature=feature, pause_start=str(today), resume_date='')
            for feature in ('subtask', 'typing')
        ]).to_csv(self.f.data / 'feature_pause_periods.csv', index=False)

        shared_text = (
            '今日の在籍生徒数',
            '今日の未完了タスク',
            'サブ課題は一時停止中',
            'サブ課題の保存済み履歴',
            'タイピングは一時停止中',
            'タイピングの保存済み履歴',
            'サブ課題確認未（1件）',
        )
        for screen in ('出席', '進捗', '確認'):
            with self.subTest(screen=screen):
                self.nav(screen)
                rendered = [w.value for group in (
                    self.at.caption, self.at.markdown, self.at.warning,
                    self.at.error, self.at.success, self.at.info,
                ) for w in group]
                rendered.extend(w.label for w in self.at.expander)
                self.assertEqual(sum('最終確認｜今日の入力状況' in v for v in rendered), 1)
                for label in shared_text:
                    self.assertEqual(any(label in value for value in rendered), screen == '出席', label)
                self.assertEqual(
                    any('未完了タスク（昨日以前）' in value for value in rendered),
                    screen == '出席' and past.month == today.month,
                )
                if screen == '進捗':
                    self.assertEqual(self.at.radio(key='view_mode_trial').value, 'カリキュラム課題')
                    self.assertFalse(self.at.selectbox(key='curr_state_DEMO001_DEMO_C01_DEMO_T01').disabled)
                    heading = 'カリキュラム課題（進捗チェック）'
                elif screen == '確認':
                    self.at.radio(key='view_mode_trial').set_value('Scratch検定一覧').run()
                    self.check()
                    heading = 'Scratch検定一覧（生徒ごと）'
                else:
                    continue
                main = list(self.at.main)
                start = next(i for i, node in enumerate(main) if node.type == 'subheader' and heading in node.value)
                self.assertFalse(any(
                    node.type == 'divider' or (node.type == 'markdown' and node.value.strip() == '---')
                    for node in main[:start]
                ))

    def test_direct_screens_keep_invalid_enrollment_warning(self):
        self.f.write('students.csv', [
            dict(student_id='DEMO001', display_name='テスト生徒01（架空）', is_active='true', join_date='invalid'),
        ])
        today = date.today().isoformat()
        self.f.write('monthly_schedule.csv', [
            dict(date=today, student_id='DEMO001', slot='1', session_type='授業'),
        ])
        for label in ('出席', '進捗', '確認'):
            with self.subTest(screen=label):
                self.nav(label)
                self.assertTrue(any('在籍日付' in w.value for w in self.at.error))
                self.assertNotIn(f'att_save_{today}_DEMO001', {b.key for b in self.at.button})

    def test_direct_attendance_preserves_mismatch_confirmation_and_saved_record_correction(self):
        today = date.today().isoformat()
        past = (date.today() - timedelta(days=1)).isoformat()
        self.f.write('monthly_schedule.csv', [
            dict(date=today, student_id='DEMO001', slot='1', session_type='授業'),
        ])
        self.f.write('attendance_log.csv', [
            dict(date=past, student_id='DEMO001', kind='lesson', memo='過去分の記録'),
        ])

        self.nav('出席')
        key = f'att_save_{today}_DEMO001'
        month_count = int(past[:7] == today[:7])
        self.assertNotIn(key, {b.key for b in self.at.button})
        self.at.button(key=f'att_details_{today}_DEMO001').click().run()
        self.check()
        self.assertIn(
            f'今月の授業実績回数：{month_count}回（今日の授業後は {month_count + 1}回）',
            [m.value for m in self.at.caption],
        )
        self.at.selectbox(key=f'att_lesson_count_d410_{today}_DEMO001').set_value(2).run()
        self.check()
        self.assertTrue(any('回数不一致' in w.value for w in self.at.warning))
        self.assertTrue(self.at.button(key=key).disabled)
        self.at.checkbox(key=f'att_count_mismatch_confirm_d410_{today}_DEMO001_2').check().run()
        self.at.button(key=key).click().run()
        self.check()
        path = self.f.data / 'attendance_log.csv'
        saved = pd.read_csv(path, dtype=str)
        self.assertEqual(saved.loc[saved.date == today, 'kind'].tolist(), ['lesson', 'lesson'])
        self.assertEqual(saved.loc[saved.date == past, 'memo'].tolist(), ['過去分の記録'])
        self.assertNotIn(key, {b.key for b in self.at.button})

        self.at.button(key=f'att_details_{today}_DEMO001').click().run()
        self.check()
        self.assertEqual(sum(b.key == f'att_details_{today}_DEMO001' for b in self.at.button), 1)
        captions = [m.value for m in self.at.caption]
        self.assertIn(f'今月の授業実績回数：{month_count + 2}回', captions)
        self.assertFalse(any('本日は記録済み' in value for value in captions))
        self.at.selectbox(key=f'att_lesson_count_d410_{today}_DEMO001').set_value(1).run()
        self.at.text_input(key=f'att_memo_{today}_DEMO001').set_value('訂正後').run()
        self.at.checkbox(key=f'att_open_after_save_{today}').check().run()
        self.at.button(key=key).click().run()
        self.check()
        self.assertEqual(self.at.button(key='app_nav_進捗').proto.type, 'primary')
        self.assertNotIn('daily_input_mode', {r.key for r in self.at.radio})
        self.assertIn('curr_state_DEMO001_DEMO_C01_DEMO_T01', {w.key for w in self.at.selectbox})
        saved = pd.read_csv(path, dtype=str)
        self.assertEqual(saved.loc[saved.date == today, ['kind', 'memo']].values.tolist(), [['lesson', '訂正後']])
        self.assertEqual(saved.loc[saved.date == past, 'memo'].tolist(), ['過去分の記録'])

    def test_direct_attendance_can_restore_today_and_correct_a_past_plan(self):
        today = date.today()
        past = today - timedelta(days=1)
        future = today + timedelta(days=1)
        self.f.write('monthly_schedule.csv', [
            dict(date=d.isoformat(), student_id='DEMO001', slot='1', session_type='授業')
            for d in (today, past)
        ])
        self.f.write('schedule_overrides.csv', [
            dict(date=today.isoformat(), student_id='DEMO001', slot='1', action='キャンセル'),
            dict(date=future.isoformat(), student_id='DEMO001', slot='2', action='キャンセル', note='別日の取消'),
        ])
        self.f.write('attendance_log.csv', [
            dict(date=today.isoformat(), student_id='DEMO001', kind='absence'),
            dict(date=str(past - timedelta(days=1)), student_id='DEMO001', kind='lesson', memo='別日の出席'),
        ])
        overrides = self.f.data / 'schedule_overrides.csv'
        attendance = self.f.data / 'attendance_log.csv'
        protected = {
            self.f.data / name: (self.f.data / name).read_bytes()
            for name in ('monthly_schedule.csv', 'seat_assignments.csv', 'curriculum_progress.csv')
        }
        overrides_before = pd.read_csv(overrides, dtype=str, keep_default_na=False)
        attendance_before = pd.read_csv(attendance, dtype=str, keep_default_na=False)

        details_key = f'attendance_restore_details_{today}'
        for screen in ('進捗', '確認', '出席'):
            with self.subTest(screen=screen):
                self.nav(screen)
                expected = screen == '出席'
                self.assertEqual(any('今日の取消済み予定が1件' in w.value for w in self.at.warning), expected)
                self.assertEqual(details_key in {toggle.key for toggle in self.at.toggle}, expected)
                self.assertFalse(any(str(b.key).startswith('today_cancel_restore_') for b in self.at.button))
                self.assertFalse(any('座席未登録' in warning.value for warning in self.at.warning))
                self.assertEqual(self.missing_seat_tables(), [])

        row = self.at.main.get_by_key(f'att_row_{today}_DEMO001')
        self.assertTrue(any('欠席' in item.value for item in row.markdown))
        self.assertIn(f'att_makeup_open_{today}_DEMO001', {b.key for b in row.button})
        self.assertNotIn(f'att_save_{today}_DEMO001', {b.key for b in self.at.button})

        self.assertFalse(self.at.toggle(key=details_key).value)
        self.at.toggle(key=details_key).set_value(True).run()
        self.check()
        restore_buttons = [b for b in self.at.button if str(b.key).startswith('today_cancel_restore_')]
        self.assertEqual(len(restore_buttons), 1)
        self.assertIn(f'today_cancel_restore_{today}_DEMO001_1_', restore_buttons[0].key)
        pd.testing.assert_frame_equal(pd.read_csv(overrides, dtype=str, keep_default_na=False), overrides_before)
        pd.testing.assert_frame_equal(pd.read_csv(attendance, dtype=str, keep_default_na=False), attendance_before)
        self.assertEqual({path: path.read_bytes() for path in protected}, protected)

        self.nav('進捗')
        self.assertNotIn(details_key, {toggle.key for toggle in self.at.toggle})
        self.assertFalse(any(str(b.key).startswith('today_cancel_restore_') for b in self.at.button))
        self.nav('出席')
        self.assertFalse(self.at.toggle(key=details_key).value)
        self.assertFalse(any(str(b.key).startswith('today_cancel_restore_') for b in self.at.button))

        self.at.toggle(key=details_key).set_value(True).run()
        self.check()
        restore = next(b for b in self.at.button if str(b.key).startswith('today_cancel_restore_'))
        restore.click().run()
        self.check()
        self.assertFalse(any('今日の取消済み予定' in w.value for w in self.at.warning))
        self.assertNotIn(details_key, {toggle.key for toggle in self.at.toggle})
        self.assertFalse(any(str(b.key).startswith('today_cancel_restore_') for b in self.at.button))
        pd.testing.assert_frame_equal(
            pd.read_csv(overrides, dtype=str, keep_default_na=False),
            overrides_before.loc[overrides_before['date'] != str(today)].reset_index(drop=True),
        )
        pd.testing.assert_frame_equal(
            pd.read_csv(attendance, dtype=str, keep_default_na=False),
            attendance_before.loc[attendance_before['date'] != str(today)].reset_index(drop=True),
        )
        self.assertEqual({path: path.read_bytes() for path in protected}, protected)
        self.assertIn(f'att_details_{today}_DEMO001', {b.key for b in self.at.button})
        self.assertNotIn(f'att_save_{today}_DEMO001', {b.key for b in self.at.button})
        self.assertTrue(any('座席未登録の予定が 1 件' in warning.value for warning in self.at.warning))
        self.assertEqual(self.missing_seat_tables(), [])
        restored_row = self.at.main.get_by_key(f'att_row_{today}_DEMO001')
        self.assertTrue(any('1コマ' in item.value and '未配置' in item.value
                            for item in restored_row.markdown))
        self.assertNotIn(f'show_legacy_quick_cancel_{today}', {c.key for c in self.at.checkbox})

        self.at.checkbox(key=f'show_date_override_panel_{today}').check().run()
        self.at.date_input(key='ov_target_date').set_value(past).run()
        self.check()
        cancel_key = f'ov_plan_cancel_{past}_DEMO001_1_0'
        self.at.button(key=cancel_key).click().run()
        self.check()
        self.assertEqual(self.at.button(key='app_nav_出席').proto.type, 'primary')
        saved = pd.read_csv(overrides, dtype=str)
        self.assertCountEqual(
            saved[['date', 'student_id', 'slot', 'action']].values.tolist(),
            [[future.isoformat(), 'DEMO001', '2', 'キャンセル'],
             [past.isoformat(), 'DEMO001', '1', 'キャンセル']],
        )

    def test_today_roster_follows_compact_notices_and_recovery_opens_there(self):
        today = date.today().isoformat()
        self.f.write('monthly_schedule.csv', [
            dict(date=today, student_id='DEMO001', slot=slot, session_type='授業')
            for slot in ('1', '2')
        ])
        self.f.write('schedule_overrides.csv', [
            dict(date=today, student_id='DEMO001', slot='2', action='キャンセル'),
        ])
        details_key = f'attendance_restore_details_{today}'
        row_key = f'att_row_{today}_DEMO001'

        self.nav('出席')
        keys = [getattr(node, 'key', None) for node in self.at.main]
        self.assertLess(keys.index('app_navigation'), keys.index('attendance_notices'))
        self.assertLess(keys.index('attendance_notices'), keys.index('attendance_roster'))
        self.assertLess(keys.index('attendance_roster'), keys.index(row_key))
        self.assertLess(keys.index(row_key), keys.index('attendance_review'))
        notices = self.at.main.get_by_key('attendance_notices')
        self.at.main.get_by_key('attendance_roster').get_by_key(row_key)
        self.assertTrue(any('今日の取消済み予定が1件' in w.value for w in notices.warning))
        self.assertFalse(self.at.toggle(key=details_key).value)
        self.assertFalse(any(str(b.key).startswith('today_cancel_restore_') for b in self.at.button))

        self.at.toggle(key=details_key).set_value(True).run()
        self.check()
        notices = self.at.main.get_by_key('attendance_notices')
        restore = [b for b in notices.button if str(b.key).startswith('today_cancel_restore_')]
        self.assertEqual(len(restore), 1)
        self.assertIn(f'today_cancel_restore_{today}_DEMO001_2_', restore[0].key)
        self.at.main.get_by_key('attendance_roster').get_by_key(row_key)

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
        self.assertEqual(self.at.selectbox(key='seat_display_slot').label, '表示するコマ')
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
        self.assertEqual(self.at.selectbox(key='seat_display_slot').label, '表示するコマ')

        self.nav('座席')
        self.assertFalse(any(r.label == '表示する機能' for r in self.at.radio))
        self.at.sidebar.radio(key='page_widget').set_value('閲覧').run()
        self.check()
        self.at.sidebar.radio(key='page_widget').set_value('管理（入力）').run()
        self.check()
        self.assertEqual(self.at.selectbox(key='admin_section_selector').value, '🗓️ 月スケジュール')
        self.assertTrue(any(r.label == '表示する機能' for r in self.at.radio))

    def test_seat_page_omits_single_slot_form_and_preserves_saved_note(self):
        from classroom_csv import classroom_file_signature

        today = date.today().isoformat()
        self.f.write('seat_assignments.csv', [
            dict(date=today, slot='1', seat_no='1', student_id='DEMO001', note='架空の既存席メモ'),
        ])
        path = self.f.data / 'seat_assignments.csv'
        before = path.read_bytes(), path.stat().st_mtime_ns
        note = f'seat_note_{today}_1_1'
        self.at.session_state[f'seat_draft_signature_{today}'] = {
            'grid': classroom_file_signature(path),
            'single': None,
        }
        self.at.session_state[note] = '架空の旧下書き'

        self.nav('座席')
        self.assertNotIn('show_single_slot_seat_registration', {w.key for w in self.at.checkbox})
        self.assertNotIn('seat_register_slot', {w.key for w in self.at.selectbox})
        self.assertNotIn(note, {w.key for w in self.at.text_input})
        self.assertNotIn(f'save_seats_{today}_1', {w.key for w in self.at.button})
        self.assertNotIn(f'reload_seat_draft_{today}', {w.key for w in self.at.button})
        self.assertFalse(any(r.label == '表示する機能' for r in self.at.radio))
        self.assertEqual(self.at.selectbox(key=f'seat_grid_{today}_1_1').value, 'DEMO001')
        self.assertFalse(self.at.button(key=f'save_seat_grid_{today}').disabled)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_daily_seat_registration_works_without_single_slot_form(self):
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
        self.assertNotIn('show_single_slot_seat_registration', {w.key for w in self.at.checkbox})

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
