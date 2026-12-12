from datetime import date, timedelta
import unittest

import pandas as pd
from streamlit.testing.v1 import AppTest


class SidebarNavigationTests(unittest.TestCase):
    def test_switch_keeps_staged_data_and_single_sidebar_control(self):
        from .test_progress_ui import ProgressUiTests
        f=ProgressUiTests();f.setUp();self.addCleanup(f.doCleanups)
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in f.data.glob('*.csv')}
        at=AppTest.from_file(str(f.app),default_timeout=40)
        at.session_state['auth_ok']=True
        at.run()
        self.assertFalse(at.exception,[e.message for e in at.exception])
        self.assertEqual([w.key for w in at.sidebar.radio],['page_widget'])
        self.assertEqual(at.button(key='app_nav_出席').proto.type,'primary')
        self.assertFalse(any(w.key == 'view_mode_trial' for w in at.radio))
        at.button(key='app_nav_確認').click().run()
        self.assertIn(at.radio(key='view_mode_trial').value,['未来予測（試算）','コース別（件数）','Scratch検定一覧','生徒ごと一覧','生徒別（done）','詳細（最新状態）'])
        at.button(key='app_nav_進捗').click().run()
        self.assertEqual(at.radio(key='view_mode_trial').value,'カリキュラム課題')
        self.assertEqual([w.key for w in at.sidebar.radio],['page_widget'])
        self.assertEqual(len([w for w in at.radio if w.key=='page_widget']),1)
        self.assertTrue(any(w.label=='👤 生徒' for w in at.sidebar.selectbox))
        at.sidebar.radio(key='page_widget').set_value('管理（入力）').run()
        self.assertEqual(at.session_state['page_state'],'管理（入力）')
        self.assertFalse(any(w.key=='view_mode_group' for w in at.radio))
        at.selectbox(key='admin_section_selector').select('👥 生徒管理').run()
        self.assertTrue(any(w.key=='admin_include_inactive' for w in at.sidebar.checkbox))
        [w for w in at.text_input if w.label=='表示名'][-1].set_value('編集済み架空')
        next(b for b in at.button if b.label=='🟠 一覧へ反映（未保存）').click().run()
        staged=at.session_state['students_batch_edit_df'].copy(deep=True)
        self.assertEqual(staged.display_name.tolist(),['編集済み架空'])
        self.assertTrue(at.session_state['students_batch_edit_dirty'])
        [w for w in at.text_input if w.label=='表示名'][-1].set_value('未反映の入力')
        at.sidebar.radio(key='page_widget').set_value('閲覧').run()
        pd.testing.assert_frame_equal(at.session_state['students_batch_edit_df'],staged)
        at.sidebar.radio(key='page_widget').set_value('管理（入力）').run()
        at.selectbox(key='admin_section_selector').select('👥 生徒管理').run()
        pd.testing.assert_frame_equal(at.session_state['students_batch_edit_df'],staged)
        self.assertTrue(at.session_state['students_batch_edit_dirty'])
        self.assertEqual([w for w in at.text_input if w.label=='表示名'][-1].value,'編集済み架空')
        self.assertFalse(at.exception,[e.message for e in at.exception])
        self.assertEqual(len([w for w in at.radio if w.key=='page_widget']),1)
        self.assertFalse(any('display: none !important' in m.value and 'stSidebar' in m.value for m in at.markdown))
        self.assertEqual({p:(p.read_bytes(),p.stat().st_mtime_ns) for p in before},before)

    def test_pending_page_uses_existing_transition(self):
        from .test_progress_ui import ProgressUiTests
        f=ProgressUiTests();f.setUp();self.addCleanup(f.doCleanups)
        at=AppTest.from_file(str(f.app),default_timeout=40)
        at.session_state['auth_ok']=True
        at.session_state['pending_page']='管理（入力）'
        at.run()
        self.assertEqual(at.sidebar.radio(key='page_widget').value,'管理（入力）')
        self.assertFalse(at.exception,[e.message for e in at.exception])


class ScopedSidebarNavigationTests(unittest.TestCase):
    STUDENT_TODAY = '当日受講（架空）'
    STUDENT_CANCELLED = '当日取消（架空）'
    STUDENT_OTHER_DAY = '別日受講（架空）'

    def setUp(self):
        from .test_progress_ui import ProgressUiTests

        self.fixture = ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = AppTest.from_file(str(self.fixture.app), default_timeout=40)
        self.app.session_state['auth_ok'] = True

    def assert_no_exception(self):
        self.assertFalse(self.app.exception, [error.message for error in self.app.exception])

    def navigate(self, label):
        self.app.button(key=f'app_nav_{label}').click().run()
        self.assert_no_exception()

    def open_check_view(self, label):
        self.app.radio(key='view_mode_trial').set_value(label).run()
        self.assert_no_exception()

    def assert_sidebar(self, selectboxes=(), checkboxes=(), detail_filters=False):
        self.assertEqual([widget.key for widget in self.app.sidebar.radio], ['page_widget'])
        self.assertEqual({widget.key for widget in self.app.sidebar.selectbox}, set(selectboxes))
        self.assertEqual({widget.key for widget in self.app.sidebar.checkbox}, set(checkboxes))
        self.assertEqual(
            [element.label for element in self.app.sidebar.expander],
            ['詳細な絞り込み'] if detail_filters else [],
        )

    def seed_check_records(self):
        today = date.today()
        rows = [
            ('002', self.STUDENT_TODAY, '小3'),
            ('2', self.STUDENT_CANCELLED, '小2'),
            ('DEMO003', self.STUDENT_OTHER_DAY, '小2'),
        ]
        self.fixture.write('students.csv', [
            dict(student_id=student_id, display_name=name, grade=grade,
                 number_of_times='4', join_date=str(today - timedelta(days=60)), is_active='true')
            for student_id, name, grade in rows
        ])
        self.fixture.write('monthly_schedule.csv', [
            dict(student_id='002', date=str(today), slot='1', session_type='授業'),
            dict(student_id='2', date=str(today), slot='2', session_type='授業'),
            dict(student_id='DEMO003', date=str(today + timedelta(days=1)), slot='1', session_type='授業'),
        ])
        self.fixture.write('schedule_overrides.csv', [
            dict(student_id='2', date=str(today), slot='2', action='キャンセル'),
        ])
        self.fixture.write('kentei_results.csv', [
            dict(student_id=student_id, grade='4', result='不合格', score='30',
                 pass_date=str(today - timedelta(days=2)))
            for student_id, _, _ in rows
        ])
        self.fixture.write('progress_log.csv', [
            dict(student_id=student_id, curriculum=curriculum, item=item, status=status,
                 date=str(today - timedelta(days=2)))
            for student_id, curriculum, item, status in [
                ('002', '教材甲', '当日の甲完了', 'done'),
                ('002', '教材乙', '当日の乙完了', 'done'),
                ('002', '教材乙', '当日の乙保留', 'pending'),
                ('2', '教材乙', '取消の乙完了', 'done'),
                ('2', '教材乙', '取消の乙保留', 'pending'),
                ('DEMO003', '教材甲', '別日の甲完了', 'done'),
            ]
        ])

    def check_result(self):
        frames = [
            frame.value for frame in self.app.dataframe if 'display_name' in frame.value.columns
        ]
        self.assertEqual(len(frames), 1)
        return frames[0]

    def test_each_screen_and_confirmation_view_show_only_relevant_sidebar_controls(self):
        self.app.run()
        self.assert_no_exception()
        self.assert_sidebar(('sidebar_student',), ('include_inactive',))

        self.navigate('進捗')
        self.assert_sidebar(
            ('sidebar_student',), ('include_inactive', 'override_done_lock', 'override_passed_lock')
        )
        self.app.radio(key='view_mode_trial').set_value('検定課題').run()
        self.assert_no_exception()
        self.assert_sidebar(
            ('sidebar_student',), ('include_inactive', 'override_done_lock', 'override_passed_lock')
        )

        self.navigate('確認')
        for label, detail_keys in [
            ('未来予測（試算）', ()),
            ('コース別（件数）', ()),
            ('Scratch検定一覧', ('sidebar_grade',)),
            ('生徒ごと一覧', ('sidebar_grade',)),
            ('生徒別（done）', ('sidebar_grade', 'sidebar_curriculum')),
            ('詳細（最新状態）', ('sidebar_grade', 'sidebar_curriculum', 'sidebar_status')),
        ]:
            with self.subTest(view=label):
                self.open_check_view(label)
                checkboxes = ('include_inactive', 'today_only') if detail_keys else ('include_inactive',)
                self.assert_sidebar(('sidebar_student', *detail_keys), checkboxes, bool(detail_keys))

        for label in ('座席', 'カレンダー'):
            with self.subTest(page=label):
                self.navigate(label)
                self.assert_sidebar()
                self.assertEqual(self.app.sidebar.radio(key='page_widget').value, '管理（入力）')

        self.app.selectbox(key='admin_section_selector').select('👥 生徒管理').run()
        self.assert_no_exception()
        self.assert_sidebar(checkboxes=('admin_include_inactive',))
        self.app.sidebar.checkbox(key='admin_include_inactive').check().run()
        self.assert_no_exception()
        self.navigate('座席')
        self.assert_sidebar()
        self.navigate('カレンダー')
        self.assert_sidebar()
        self.app.selectbox(key='admin_section_selector').select('👥 生徒管理').run()
        self.assert_no_exception()
        self.assertTrue(self.app.sidebar.checkbox(key='admin_include_inactive').value)

    def test_only_today_filters_results_by_the_active_schedule(self):
        self.seed_check_records()
        self.app.run()
        self.assert_no_exception()
        self.navigate('確認')
        for view in ('Scratch検定一覧', '生徒ごと一覧', '生徒別（done）', '詳細（最新状態）'):
            with self.subTest(view=view):
                self.open_check_view(view)
                self.app.sidebar.checkbox(key='today_only').uncheck().run()
                self.assert_no_exception()
                self.assertEqual(set(self.check_result()['display_name']), {
                    self.STUDENT_TODAY, self.STUDENT_CANCELLED, self.STUDENT_OTHER_DAY,
                })
                self.app.sidebar.checkbox(key='today_only').check().run()
                self.assert_no_exception()
                self.assertEqual(set(self.check_result()['display_name']), {self.STUDENT_TODAY})

        self.fixture.write('monthly_schedule.csv', [])
        self.app.run()
        self.assert_no_exception()
        self.assertTrue(self.check_result().empty)

    def test_detail_filters_apply_clear_and_do_not_override_a_selected_student(self):
        self.seed_check_records()
        self.app.run()
        self.assert_no_exception()
        self.navigate('確認')
        self.open_check_view('詳細（最新状態）')

        self.app.sidebar.selectbox(key='sidebar_grade').select('小2').run()
        self.assert_no_exception()
        self.assertEqual(set(self.check_result()['display_name']), {
            self.STUDENT_CANCELLED, self.STUDENT_OTHER_DAY,
        })
        self.app.sidebar.selectbox(key='sidebar_curriculum').select('教材乙').run()
        self.assert_no_exception()
        self.assertEqual(set(self.check_result()['item']), {'取消の乙完了', '取消の乙保留'})
        self.app.sidebar.selectbox(key='sidebar_status').select('done').run()
        self.assert_no_exception()
        self.assertEqual(self.check_result()['item'].tolist(), ['取消の乙完了'])
        self.assertTrue(any(
            caption.value == '適用中の詳細条件｜学年＝小2 / カリキュラム＝教材乙 / 状態＝done'
            for caption in self.app.sidebar.caption
        ))

        self.open_check_view('生徒ごと一覧')
        self.assertEqual(set(self.check_result()['display_name']), {
            self.STUDENT_CANCELLED, self.STUDENT_OTHER_DAY,
        })
        self.open_check_view('詳細（最新状態）')
        self.app.sidebar.selectbox(key='sidebar_curriculum').select('教材乙').run()
        self.assert_no_exception()
        self.app.sidebar.selectbox(key='sidebar_status').select('done').run()
        self.assert_no_exception()
        self.app.sidebar.selectbox(key='sidebar_student').select(self.STUDENT_TODAY).run()
        self.assert_no_exception()
        self.assertTrue(self.app.sidebar.selectbox(key='sidebar_grade').disabled)
        self.assertEqual(self.check_result()['item'].tolist(), ['当日の乙完了'])
        self.app.sidebar.checkbox(key='today_only').check().run()
        self.app.sidebar.button(key='clear_check_detail_filters').click().run()
        self.assert_no_exception()
        self.assertEqual(self.app.sidebar.selectbox(key='sidebar_student').value, self.STUDENT_TODAY)
        self.assertTrue(self.app.sidebar.checkbox(key='today_only').value)
        for key in ('sidebar_grade', 'sidebar_curriculum', 'sidebar_status'):
            self.assertEqual(self.app.sidebar.selectbox(key=key).value, '（全て）')
        self.assertFalse(any(
            caption.value.startswith('適用中の詳細条件') for caption in self.app.sidebar.caption
        ))
        self.assertEqual(set(self.check_result()['item']), {'当日の甲完了', '当日の乙完了', '当日の乙保留'})

    def test_edit_overrides_reset_when_leaving_progress(self):
        self.app.run()
        self.assert_no_exception()
        self.navigate('進捗')
        lock_keys = ('override_passed_lock', 'override_done_lock')
        for destination in ('出席', '確認', '座席', 'カレンダー', '管理（入力）'):
            with self.subTest(destination=destination):
                for key in lock_keys:
                    self.app.sidebar.checkbox(key=key).check()
                self.app.run()
                self.assert_no_exception()
                self.assertTrue(all(self.app.sidebar.checkbox(key=key).value for key in lock_keys))
                if destination == '管理（入力）':
                    self.app.sidebar.radio(key='page_widget').set_value(destination).run()
                    self.assert_no_exception()
                else:
                    self.navigate(destination)
                self.assertFalse(set(lock_keys) & {widget.key for widget in self.app.sidebar.checkbox})
                self.navigate('進捗')
                self.assertTrue(all(not self.app.sidebar.checkbox(key=key).value for key in lock_keys))
