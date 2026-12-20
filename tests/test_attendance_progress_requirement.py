"""Progress requires an actual lesson, independently of row order or view mode."""
from datetime import date,timedelta
import re
import unittest
import pandas as pd
from streamlit.testing.v1 import AppTest
from .support import RegressionCase
from . import test_progress_ui as fixtures

class RequirementTests(RegressionCase):
    def test_all_kinds_and_order_are_independent(self):
        for kinds,expected in [(['lesson'],True),(['selfstudy'],False),(['absence'],False),(['cancel'],False),(['lesson','selfstudy'],True),(['selfstudy','lesson'],True),(['lesson','absence'],True),(['cancel','lesson'],True),([' 自習 ',' 授業 '],True),(['present'],True)]:
            with self.subTest(kinds=kinds):
                df=pd.DataFrame([dict(student_id=' S ',date='2026-10-20',kind=k) for k in kinds])
                before=df.copy(deep=True)
                self.assertEqual(self.call('attendance_requires_progress',df,'S',date(2026,10,20)),expected)
                self.assertFalse(self.call('attendance_requires_progress',df,'OTHER',date(2026,10,20)))
                self.assertFalse(self.call('attendance_requires_progress',df,'S',date(2026,10,21)))
                pd.testing.assert_frame_equal(df,before)

    def test_empty_and_prepared_frame(self):
        self.assertFalse(self.call('attendance_requires_progress',pd.DataFrame(),'S',date.today()))
        df=pd.DataFrame([dict(student_id='S',date='2026-10-20',kind='selfstudy'),dict(student_id='S',date='2026-10-20',kind='lesson')])
        self.assertTrue(self.call('attendance_requires_progress',df,'S',date(2026,10,20),normalized=True))
        self.assertFalse(self.call('attendance_requires_progress',df.drop(columns='kind'),'S',date(2026,10,20)))

class RequirementUiTests(unittest.TestCase):
    def launch(self):
        f=fixtures.ProgressUiTests();f.setUp();self.addCleanup(f.doCleanups)
        today=date.today();past=today-timedelta(days=1)
        cases={'L':['lesson'],'N':['lesson'],'K':['lesson'],'SK':['lesson'],'S':['selfstudy'],
               'A':['absence'],'C':['cancel'],'M1':['lesson','selfstudy'],'M2':['selfstudy','lesson'],
               'MA':['lesson','absence'],'FALSE':['lesson'],'CSK':['lesson'],'KSK':['lesson']}
        f.write('students.csv',[dict(student_id=s,display_name=s,is_active='true',join_date='2020-01-01') for s in cases])
        f.write('monthly_schedule.csv',[dict(student_id=s,date=str(d),slot=str(i),session_type=t) for s in cases for d in [past,today] for i,t in [(1,'授業'),(2,'自習')]])
        f.write('attendance_log.csv',[dict(student_id=s,date=str(d),kind=k) for s,ks in cases.items() for d in [past,today] for k in ks])
        f.write('curriculum_progress.csv', [
            dict(student_id=sid, course_id='DEMO_C01', task_id='DEMO_T01',
                 is_done=done, is_skip=skipped, done_date=str(today))
            for sid, done, skipped in [('N', 'true', 'false'), ('FALSE', 'false', 'false'),
                                       ('CSK', 'false', 'true')]
        ])
        f.write('kentei_progress.csv', [
            dict(student_id=sid, grade='4', task_id='DEMO_K01',
                 is_done=done, is_skip=skipped, done_date=str(today))
            for sid, done, skipped in [('K', 'true', 'false'), ('KSK', 'false', 'true')]
        ])
        f.write('progress_skip_ok.csv',[dict(student_id='SK',date=str(d),note='保持') for d in [past,today]])
        protected={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in [f.data/n for n in ['attendance_log.csv','curriculum_progress.csv','kentei_progress.csv','progress_skip_ok.csv','monthly_schedule.csv']]}
        # Observe local results in the isolated app, without changing their logic.
        src=f.app.read_text().replace('    overdue_df = pd.DataFrame(overdue_rows)',
            '    st.session_state["audit_unfinished"] = (today_rows, overdue_rows)\n'
            '    st.session_state["audit_summary"] = today_review.message\n'
            '    overdue_df = pd.DataFrame(overdue_rows)',1)
        missing_anchor = '                missing_progress_ids = [sid for sid in done_ids if sid in missing_progress_set]\n'
        self.assertEqual(src.count(missing_anchor), 1)
        src = src.replace(
            missing_anchor,
            missing_anchor + '                st.session_state["audit_missing"] = missing_progress_ids\n',
            1,
        )
        src=src.replace(
            '    today_rows = []\n',
            '    st.session_state["audit_unfinished_days"] = []\n    today_rows = []\n',
            1,
        )
        src, count = re.subn(
            r'(?m)^( +)(plan_day = build_daily_plan_for_date\(\n)'
            r'(?= +d_date,\n +students,\n +_schedule_for_unfinished,)',
            r'\1st.session_state["audit_unfinished_days"].append(d_str)\n\1\2',
            src,
        )
        self.assertEqual(count, 1)
        # Count completion filtering only inside the unfinished-list calculation.
        start = '    show_progress_warning = False\n'
        end = '    if is_attendance_input and show_progress_warning:'
        self.assertEqual(src.count(start), 1)
        self.assertEqual(src.count(end), 1)
        src = src.replace(start, start + (
            '    st.session_state["audit_unfinished_completion_checks"] = 0\n'
            '    _original_progress_completion_check = is_progress_task_completed\n'
            '    def _audit_progress_completion_check(row):\n'
            '        st.session_state["audit_unfinished_completion_checks"] += 1\n'
            '        return _original_progress_completion_check(row)\n'
            '    is_progress_task_completed = _audit_progress_completion_check\n'
        ), 1).replace(end, '    is_progress_task_completed = _original_progress_completion_check\n' + end, 1)
        needle='        next_candidates = today_view.copy()'
        src = src.replace(needle, (
            '        st.session_state["audit_status"] = today_view[["student_id", "進捗完了"]].to_dict("records")\n'
            '        st.session_state["audit_card_uses_summary_completion"] = (\n'
            '            curr_done_df is _summary_curr_done, kentei_done_df is _summary_kentei_done,\n'
            '        )\n'
        ) + needle, 1)
        f.app.write_text(src)
        at=AppTest.from_file(str(f.app),default_timeout=60);at.session_state['auth_ok']=True
        return f,at,protected,past,today

    def assert_consistent(self,at,expected,past,today,*,unfinished=True):
        at.run();self.assertFalse(at.exception,[e.message for e in at.exception])
        summary=at.session_state['audit_summary']
        self.assertIn(f'進捗 {len(expected)} /',summary)
        self.assertEqual(set(at.session_state['audit_missing']),expected)
        self.assertEqual({r['student_id'] for r in at.session_state['audit_status'] if not r['進捗完了']},expected)
        current,previous=at.session_state['audit_unfinished']
        days = at.session_state['audit_unfinished_days']
        if not unfinished:
            self.assertEqual((current, previous, days), ([], [], []))
            return

        self.assertEqual(days, [day.date().isoformat() for day in pd.date_range(today.replace(day=1), today)])
        self.assertEqual({r['student_id'] for r in current},expected)
        if past.month==today.month:
            self.assertEqual({r['student_id'] for r in previous if r['日付']==str(past)},expected)

    def test_all_views_and_past_rules_match(self):
        f,at,protected,past,today=self.launch();expected={'L','M1','M2','MA','FALSE','CSK','KSK'}
        self.assert_consistent(at,expected,past,today)
        self.assertEqual(at.session_state['audit_unfinished_completion_checks'], 0)
        self.assertEqual(at.session_state['audit_card_uses_summary_completion'], (True, True))
        past_errors = [
            message.value for message in at.error if '未完了タスク（昨日以前）' in message.value
        ]
        details_key = f'attendance_overdue_details_{today}'
        self.assertFalse(any(str(button.key).startswith('overdue_') for button in at.button))
        self.assertFalse(any('昨日以前の進捗登録がまだです' in message.value for message in at.warning))
        if past.month == today.month:
            self.assertEqual(len(past_errors), 1)
            self.assertIn(f'未完了タスク（昨日以前）：{len(expected)}件', past_errors[0])
            self.assertIn('昨日以前の進捗登録がまだです', past_errors[0])
            self.assertFalse(at.toggle(key=details_key).value)
            at.toggle(key=details_key).set_value(True)
            self.assert_consistent(at,expected,past,today)
            self.assertTrue(any(
                str(button.key).startswith(f'overdue_focus_{past}_L_') for button in at.button
            ))
        else:
            self.assertFalse(past_errors)
            self.assertNotIn(details_key, {toggle.key for toggle in at.toggle})
        at.button(key='app_nav_進捗').click()
        self.assert_consistent(at,expected,past,today,unfinished=False)
        self.assertNotIn(details_key, {toggle.key for toggle in at.toggle})
        self.assertFalse(any(str(button.key).startswith('overdue_') for button in at.button))
        at.radio(key='view_mode_trial').set_value('検定課題')
        self.assert_consistent(at,expected,past,today,unfinished=False)
        at.button(key='app_nav_確認').click()
        self.assert_consistent(at,expected,past,today)
        self.assertGreater(at.session_state['audit_unfinished_completion_checks'], 0)
        self.assertEqual(at.session_state['audit_card_uses_summary_completion'], (False, False))
        for p,state in protected.items():self.assertEqual((p.read_bytes(),p.stat().st_mtime_ns),state)

    def test_progress_views_save_and_keep_attendance_check_without_unfinished_scan(self):
        f, at, protected, _, today = self.launch()
        at.run()
        at.button(key='app_nav_進捗').click().run()

        for sid, view, task_key, file, group_column, group_id, task_id in (
            ('L', 'カリキュラム課題', 'curr_state_L_DEMO_C01_DEMO_T01',
             'curriculum_progress.csv', 'course_id', 'DEMO_C01', 'DEMO_T01'),
            ('FALSE', '検定課題', 'kentei_state_FALSE_4_DEMO_K01',
             'kentei_progress.csv', 'grade', '4', 'DEMO_K01'),
        ):
            with self.subTest(view=view):
                at.sidebar.selectbox(key='sidebar_student').set_value(sid)
                at.radio(key='view_mode_trial').set_value(view).run()
                self.assertFalse(at.exception, [e.message for e in at.exception])
                self.assertEqual(at.session_state['audit_unfinished_days'], [])
                check_key = f'today_no_progress_{today}_{sid}'
                self.assertFalse(at.button(key=check_key).disabled)

                at.selectbox(key=task_key).set_value('完了').run()
                next(button for button in at.button if button.label == f'💾 保存（{view}）').click().run()
                self.assertFalse(at.exception, [e.message for e in at.exception])
                self.assertEqual(at.session_state['audit_unfinished_days'], [])
                self.assertNotIn(check_key, {button.key for button in at.button})
                self.assertTrue(any('今日の進捗は登録済み' in message.value for message in at.success))

                stored = pd.read_csv(f.data / file, dtype=str, keep_default_na=False)
                saved = stored.loc[
                    stored['student_id'].eq(sid) & stored[group_column].eq(group_id)
                    & stored['task_id'].eq(task_id),
                ]
                self.assertEqual(saved[['is_done', 'done_date']].to_dict('records'), [
                    {'is_done': 'true', 'done_date': today.isoformat()},
                ])

        for name in ('attendance_log.csv', 'monthly_schedule.csv', 'progress_skip_ok.csv'):
            path = f.data / name
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), protected[path])

    def test_self_only_no_alert_even_with_lesson_plans(self):
        f,at,_,past,today=self.launch()
        student_ids = ['L', 'N', 'K', 'SK', 'S', 'A', 'C', 'M1', 'M2', 'MA', 'FALSE', 'CSK', 'KSK']
        f.write('attendance_log.csv', [dict(student_id=s, date=str(d), kind='selfstudy')
                                       for s in student_ids for d in [past, today]])
        self.assert_consistent(at,set(),past,today)
        self.assertFalse(any('最優先：進捗未登録' in m.value for m in at.markdown))
