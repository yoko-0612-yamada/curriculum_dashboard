"""Monthly counts share date eligibility, preserve history, and never prorate."""
import builtins
import datetime as dt
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import pandas as pd
from streamlit.testing.v1 import AppTest
from .support import RegressionCase


class MonthlyCountTests(RegressionCase):
    def context(self, students, plans=None, attendance=None, confirmation=None, month=10, overrides=None,
                **kwargs):
        plans = pd.DataFrame(plans or [])
        return self.call('monthly_count_data', 2026, month, pd.DataFrame(students), plans,
                         plans, pd.DataFrame(overrides or []), pd.DataFrame(attendance or []), confirmation or {},
                         **kwargs)

    def test_boundaries_flags_contracts_and_history_ids(self):
        students = [
            dict(student_id='JOIN', is_active='true', join_date='2026-10-15', number_of_times='4'),
            dict(student_id='LEAVE', is_active='true', leave_date='2026-10-20', number_of_times='4'),
            dict(student_id='OFF', is_active='false', join_date='2026-01-01', leave_date='2026-10-31', number_of_times='4'),
            dict(student_id='ENDED', is_active='true', leave_date='2026-09-30', number_of_times='4'),
            dict(student_id='OLD', is_active='false', number_of_times='4'),
        ]
        plans = [dict(student_id=sid, date=f'2026-10-{day}', slot='1', session_type='授業')
                 for sid in ['JOIN', 'LEAVE', 'OFF', 'ENDED', 'OLD'] for day in ['10','15','20','21']]
        plans += [
            dict(student_id='CANCELED', date='2026-10-21', session_type='授業', override_status='キャンセル'),
            dict(student_id='OFF', date='2026-09-20', session_type='授業'),
        ]
        attendance = [dict(student_id='MISSING', date='2026-10-01', kind='lesson')]*2 + [
            dict(student_id='ENDED', date='2026-10-01', kind='lesson'),
            dict(student_id='ENDED', date='2026-10-02', kind='自習'),
        ]
        overrides = [dict(student_id='OVERRIDE', date='2026-10-02', action='キャンセル')]
        c = self.context(students, plans, attendance, overrides=overrides)
        shared = self.call('calendar_effective_rows', pd.DataFrame(plans), pd.DataFrame(students))
        check_again = Mock(side_effect=AssertionError('有効予定を再判定しました'))
        with patch.dict(self.ns, calendar_effective_rows=check_again):
            reused = self.context(students, plans, attendance, overrides=overrides,
                                  effective_plan_index=shared.index)
        check_again.assert_not_called()
        pd.testing.assert_frame_equal(reused.pop('effective'), c.pop('effective'))
        self.assertEqual(reused, c)
        self.assertEqual(c['planned'], {'JOIN':3, 'LEAVE':3, 'OFF':4})
        self.assertEqual(c['actual'], {'MISSING':2, 'ENDED':1})
        self.assertEqual(c['names']['MISSING'], 'MISSING | （マスタ未登録）')
        self.assertEqual(c['ids'], {'JOIN','LEAVE','OFF','ENDED','OLD','MISSING','CANCELED','OVERRIDE'})
        self.assertEqual(c['targets']['OFF'], '4')
        self.assertEqual(c['targets']['JOIN'], '4')  # no proration
        historical = self.context(students, [dict(student_id='OLD', date='2026-09-01', session_type='授業')],
            [dict(student_id='OLD', date='2026-09-01', kind='lesson')], month=9)
        self.assertIn('OLD', historical['ids'])
        self.assertEqual(historical['actual']['OLD'], 1)

    def test_exclusions_cancellation_multiple_slots_and_no_mutation(self):
        students = [dict(student_id='S', is_active='true', number_of_times='4')]
        rows = [dict(student_id='S', date='2026-10-01', slot=str(i), session_type='授業', reason=reason)
                for i,reason in enumerate(['通常','今月振替','追加授業','確認必要','前月振替','自習','補習・確認','特典追加','その他回数外','回数外','月回数外'])]
        rows += [dict(student_id='S', date='2026-10-02', session_type='授業', note='月回数外'),
                 dict(student_id='S', date='2026-10-03', session_type='自習'),
                 dict(student_id='S', date='2026-10-03', session_type='検定'),
                 dict(student_id='S', date='2026-10-04', session_type='授業', override_status='キャンセル')]
        original = json.dumps(rows)
        c = self.context(students, rows)
        self.assertEqual(c['planned'], {'S':4})
        self.assertEqual(json.dumps(rows), original)

    def test_zero_actual_only_confirmation_and_invalid_dates(self):
        students = [dict(student_id='S', is_active='false', leave_date='2026-09-30', number_of_times='4')]
        att = [dict(student_id='S', date='2026-10-01', kind='lesson')]*2
        c = self.context(students, attendance=att)
        self.assertEqual(c['planned'], {})
        self.assertEqual(c['actual'], {'S':2})
        self.assertEqual(c['state'], '月予定未生成')
        c = self.context(students, attendance=att, confirmation={'confirmed_months':['2026-10']})
        self.assertEqual(c['state'], '確定済み')
        dates = [str(d.date()) for d in pd.date_range('2026-10-01','2026-10-31')]
        self.assertEqual(self.context(students, confirmation={'confirmed_dates':dates})['state'], '確定済み')
        self.assertEqual(self.context(students, confirmation={'confirmed_dates':dates[:1]})['state'], '一部日付のみ確定')
        for change in [dict(join_date='invalid'),dict(join_date='2026-11-01',leave_date='2026-10-01')]:
            for kwargs in ({}, {'effective_plan_index': pd.Index([])}):
                with self.subTest(change=change, shared=bool(kwargs)), self.assertRaises(ValueError):
                    self.context([dict(student_id='S', **change)], **kwargs)


class MonthlyCountUiTests(unittest.TestCase):
    def fixture(self):
        from .test_progress_ui import ProgressUiTests
        f = ProgressUiTests(); f.setUp(); self.addCleanup(f.doCleanups)
        return f

    def launch(self, f, mode='📅 編集'):
        at=AppTest.from_file(str(f.app), default_timeout=40)
        for k,v in dict(auth_ok=True,page_state='管理（入力）',monthly_schedule_year=2026,monthly_schedule_month=10,
                        monthly_count_only_ng_2026_10=False,monthly_cross_count_only_issue_2026_10=False).items():
            at.session_state[k]=v
        at.session_state['monthly_view_mode_2026_10']=mode
        at.run(); self.assertFalse(at.exception,[e.message for e in at.exception])
        return at

    def launch_from_calendar(self, f):
        at = AppTest.from_file(str(f.app), default_timeout=40)
        at.session_state['auth_ok'] = True
        at.run()
        self.assertFalse(at.exception, [e.message for e in at.exception])
        at.button(key='app_nav_カレンダー').click().run()
        self.assertFalse(at.exception, [e.message for e in at.exception])
        at.number_input(key='monthly_schedule_year').set_value(2026)
        at.number_input(key='monthly_schedule_month').set_value(10).run()
        self.assertFalse(at.exception, [e.message for e in at.exception])
        return at

    def assert_confirmation_ui(self, at, status, *, disabled):
        self.assertFalse(at.exception, [e.message for e in at.exception])
        self.assertIn(f'月の確定状態｜{status}', [expander.label for expander in at.expander])
        button = at.button(key='confirm_month_2026-10')
        self.assertEqual(button.label, '予定のない日も含めて、この月を確定する')
        self.assertEqual(button.disabled, disabled)

    def set_adjacent_comparison(self, at, visible):
        at.toggle(key='monthly_cross_count_open_2026_10').set_value(visible).run()
        self.assertFalse(at.exception, [e.message for e in at.exception])

    def observe_count_calls(self, f):
        # Instrument the fixture copy only. Hiding the dataframe would not prove the work was skipped.
        anchor = 'def monthly_count_data('
        prepare_anchor = 'def _prepare_daily_plan_inputs('
        source = f.app.read_text(encoding='utf-8')
        self.assertEqual(source.count(anchor), 1)
        self.assertEqual(source.count(prepare_anchor), 1)
        source = source.replace(anchor, (
            'st.session_state.setdefault("test_adjacent_count_calls", [])\n'
            'st.session_state["test_eligibility_calls"] = 0\n'
            '_original_effective_rows = calendar_effective_rows\n'
            'def calendar_effective_rows(*args, **kwargs):\n'
            '    st.session_state["test_eligibility_calls"] += 1\n'
            '    return _original_effective_rows(*args, **kwargs)\n\n\n'
            '_original_monthly_count_plan = monthly_count_plan\n'
            'def monthly_count_plan(year, month, *args, **kwargs):\n'
            '    st.session_state["test_adjacent_count_calls"].append((int(year), int(month)))\n'
            '    return _original_monthly_count_plan(year, month, *args, **kwargs)\n\n\n'
            + anchor
        ))
        f.app.write_text(source.replace(prepare_anchor, (
            'st.session_state["test_prepared_months"] = []\n'
            '_original_prepare_calendar_days = prepare_monthly_calendar_days\n'
            'def prepare_monthly_calendar_days(start, end, *args, **kwargs):\n'
            '    st.session_state["test_prepared_months"].append((str(start)[:10], str(end)[:10]))\n'
            '    return _original_prepare_calendar_days(start, end, *args, **kwargs)\n\n\n'
            + prepare_anchor
        )), encoding='utf-8')

    def observe_batch_save(self, f):
        # Trace the actual save and first calendar render in the isolated app copy.
        anchor = 'def build_daily_plan_for_date('
        source = f.app.read_text(encoding='utf-8')
        self.assertEqual(source.count(anchor), 1)
        f.app.write_text(source.replace(anchor, (
            'st.session_state.setdefault("test_monthly_save_trace", []).append("run")\n'
            '_original_save_monthly_batch = save_monthly_schedule_with_confirmation\n'
            'def save_monthly_schedule_with_confirmation(*args, **kwargs):\n'
            '    st.session_state["test_monthly_save_trace"].append("save")\n'
            '    if st.session_state.get("test_monthly_save_failure", False):\n'
            '        raise OSError("合成書込エラー")\n'
            '    return _original_save_monthly_batch(*args, **kwargs)\n\n'
            '_original_prepare_monthly = prepare_monthly_calendar_days\n'
            'def prepare_monthly_calendar_days(*args, **kwargs):\n'
            '    st.session_state["test_monthly_save_trace"].append("render")\n'
            '    return _original_prepare_monthly(*args, **kwargs)\n\n\n'
            + anchor
        )), encoding='utf-8')

    def stage_manual_row(self, at):
        # AppTest reruns the script, so stage at the dialog's existing handoff.
        existing = at.session_state['monthly_schedule_edit_df']
        added = pd.DataFrame([
            dict(student_id='DEMO001', date='2026-10-15', slot='1', session_type='授業', reason='通常'),
        ]).reindex(columns=existing.columns, fill_value='')
        staged = pd.concat([existing, added], ignore_index=True)
        at.session_state['monthly_schedule_edit_df'] = staged
        at.session_state['monthly_schedule_edit_dirty'] = True
        at.run()
        self.assertFalse(at.exception, [e.message for e in at.exception])
        return staged

    def click_batch_save(self, at):
        at.session_state['test_monthly_save_trace'] = []
        at.button(key='save_monthly_schedule_batch').click().run()
        self.assertFalse(at.exception, [e.message for e in at.exception])
        return at.session_state['test_monthly_save_trace']

    def test_empty_month_confirmation_waits_for_batch_save(self):
        f = self.fixture()
        f.write('student_schedule.csv', [
            dict(student_id='DEMO001', weekday='月', slot='1', session_type='授業', week_pattern='毎週')
        ])
        csv = f.data / 'monthly_schedule.csv'
        confirmation = f.data / 'monthly_schedule_confirmation.json'
        before = csv.read_bytes(), csv.stat().st_mtime_ns
        at = self.launch_from_calendar(f)
        self.assert_confirmation_ui(at, '未確定', disabled=False)
        self.assertTrue(any('固定予定を補わず' in caption.value for caption in at.caption))

        at.button(key='confirm_month_2026-10').click().run()
        self.assert_confirmation_ui(at, '確定待ち（未保存）', disabled=True)
        self.assertEqual((csv.read_bytes(), csv.stat().st_mtime_ns), before)
        self.assertFalse(confirmation.exists())

        at.button(key='save_monthly_schedule_batch').click().run()
        self.assert_confirmation_ui(at, '確定済み（保存済み）', disabled=True)
        self.assertEqual((csv.read_bytes(), csv.stat().st_mtime_ns), before)
        self.assertEqual(json.loads(confirmation.read_text())['confirmed_months'], ['2026-10'])

    def test_generation_stages_confirmation_without_separate_click(self):
        f = self.fixture()
        self.observe_batch_save(f)
        f.write('student_schedule.csv', [
            dict(student_id='DEMO001', weekday='月', slot='1', session_type='授業', week_pattern='毎週')
        ])
        csv = f.data / 'monthly_schedule.csv'
        confirmation = f.data / 'monthly_schedule_confirmation.json'
        before = csv.read_bytes(), csv.stat().st_mtime_ns
        at = self.launch_from_calendar(f)
        at.radio(key='monthly_view_mode_2026_10').set_value('⚙ 生成').run()
        self.assert_confirmation_ui(at, '未確定', disabled=False)
        self.assertTrue(any('別の確定操作は不要' in caption.value for caption in at.caption))

        reflect_key = 'save_monthly_schedule_2026_10'
        at.button(key=reflect_key).click().run()
        self.assert_confirmation_ui(at, '確定待ち（未保存）', disabled=True)
        staged = at.session_state['monthly_schedule_edit_df'].copy()
        self.assertFalse(staged.empty)
        self.assertEqual((csv.read_bytes(), csv.stat().st_mtime_ns), before)
        self.assertFalse(confirmation.exists())

        self.assertCountEqual(self.click_batch_save(at), ['run', 'save'])
        self.assert_confirmation_ui(at, '確定済み（保存済み）', disabled=True)
        pd.testing.assert_frame_equal(
            pd.read_csv(csv, dtype=str, keep_default_na=False), staged, check_dtype=False
        )
        self.assertEqual(json.loads(confirmation.read_text())['confirmed_months'], ['2026-10'])

        saved = csv.read_bytes(), confirmation.read_bytes()
        at.button(key=reflect_key).click().run()
        self.assert_confirmation_ui(at, '確定済み（保存済み）・一覧の変更は未保存', disabled=True)
        self.assertEqual((csv.read_bytes(), confirmation.read_bytes()), saved)

    def test_saving_manual_rows_confirms_only_the_changed_day(self):
        f = self.fixture()
        self.observe_batch_save(f)
        f.write('monthly_schedule.csv', [
            dict(student_id='DEMO001', date='2026-10-09', slot='2', session_type=kind, reason='通常')
            for kind in ('授業', '自習')
        ])
        overrides = f.data / 'schedule_overrides.csv'
        extra = dict(student_id='DEMO001', date='2026-10-16', slot='3', action='追加', session_type='自習')
        f.write(overrides.name, [extra])
        at = self.launch_from_calendar(f)
        self.assert_confirmation_ui(at, '未確定', disabled=False)
        self.stage_manual_row(at)
        self.assert_confirmation_ui(at, '未確定', disabled=False)
        at.button(key='monthly_week_open_2026_10_open_all').click().run()
        warning = next(w.value for w in at.warning if '重複予定あり' in w.value)
        self.assertTrue(any('3コマ｜自習' in item.value for item in at.markdown))

        # The calendar should refresh the override even when its usual cache key is unchanged.
        stat = overrides.stat()
        f.write(overrides.name, [dict(extra, slot='4')])
        os.utime(overrides, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual((overrides.stat().st_size, overrides.stat().st_mtime_ns),
                         (stat.st_size, stat.st_mtime_ns))

        # An attendance update just before saving must reach both calendar views.
        f.write('attendance_log.csv', [
            dict(student_id='DEMO001', date='2026-10-15', kind='lesson'),
        ])
        unrelated = (
            'curriculum_courses.csv', 'curriculum_tasks.csv', 'curriculum_progress.csv',
            'kentei_exam_schedule.csv', 'kentei_tasks.csv', 'kentei_progress.csv',
            'seat_assignments.csv', 'default_seats.csv',
        )
        expected_reads = {
            'monthly_schedule.csv': 2, 'schedule_overrides.csv': 1, 'attendance_log.csv': 1,
            **dict.fromkeys(unrelated, 0),
        }
        reads = dict.fromkeys((f.data / name for name in expected_reads), 0)

        def observe_open(open_file):
            def count_reads(file, mode='r', *args, **kwargs):
                if mode.startswith('r') and isinstance(file, (str, os.PathLike)):
                    path = Path(file)
                    if path in reads:
                        reads[path] += 1
                return open_file(file, mode, *args, **kwargs)
            return count_reads

        # Path.read_bytes uses io.open, while pandas opens a CSV path via builtins.open.
        with patch.object(builtins, 'open', observe_open(builtins.open)), patch.object(
            io, 'open', observe_open(io.open)
        ):
            trace = self.click_batch_save(at)
        self.assertCountEqual(trace, ['run', 'save', 'render'])
        self.assertLess(trace.index('save'), trace.index('render'))
        self.assertEqual({path.name: count for path, count in reads.items()}, expected_reads)
        self.assertTrue(any('4コマ｜自習' in item.value for item in at.markdown))
        self.assertFalse(any('3コマ｜自習' in item.value for item in at.markdown))
        self.assertTrue(any('1コマ｜授業｜✅出席済' in item.value for item in at.markdown))
        counts = next(item.value for item in at.dataframe if '授業実績回数' in item.value.columns)
        self.assertEqual(counts['授業実績回数'].tolist(), [1])
        self.assertIn('2026-10-15', at.session_state['monthly_schedule_edit_df']['date'].tolist())
        self.assertTrue(any('月スケジュールをまとめて保存しました' in message.value for message in at.success))
        self.assertIn(warning, [w.value for w in at.warning])
        self.assert_confirmation_ui(at, '未確定', disabled=False)
        confirmation = json.loads((f.data / 'monthly_schedule_confirmation.json').read_text())
        self.assertEqual(confirmation['confirmed_months'], [])
        self.assertEqual(confirmation['confirmed_dates'], ['2026-10-15'])
        rows = pd.read_csv(f.data / 'monthly_schedule.csv', dtype=str)
        self.assertEqual(rows['date'].tolist(), ['2026-10-09', '2026-10-09', '2026-10-15'])

        # An unrelated file still gets reloaded if another operation actually changes it.
        reads = dict.fromkeys(reads, 0)
        f.write('curriculum_courses.csv', [])
        with patch.object(builtins, 'open', observe_open(builtins.open)), patch.object(
            io, 'open', observe_open(io.open)
        ):
            at.run()
        self.assertFalse(at.exception, [e.message for e in at.exception])
        self.assertEqual({path.name: count for path, count in reads.items() if count}, {
            'curriculum_courses.csv': 1, 'attendance_log.csv': 1,
        })

    def test_month_batch_conflict_preserves_draft_and_changed_files(self):
        for changed in ('monthly_schedule.csv', 'monthly_schedule_confirmation.json'):
            with self.subTest(changed):
                f = self.fixture()
                self.observe_batch_save(f)
                at = self.launch(f)
                staged = self.stage_manual_row(at)
                csv = f.data / 'monthly_schedule.csv'
                confirmation = f.data / 'monthly_schedule_confirmation.json'
                if changed == 'monthly_schedule.csv':
                    f.write(changed, [dict(student_id='DEMO001', date='2026-10-27', slot='2', session_type='授業')])
                else:
                    confirmation.write_text(json.dumps({
                        'version': 1, 'confirmed_months': ['2026-09'], 'confirmed_dates': [],
                    }))
                current = {p: p.read_bytes() if p.exists() else None for p in (csv, confirmation)}

                self.assertCountEqual(self.click_batch_save(at), ['run', 'render'])
                self.assertTrue(any('別の処理で更新' in message.value for message in at.error))
                self.assertEqual({p: p.read_bytes() if p.exists() else None for p in current}, current)
                pd.testing.assert_frame_equal(at.session_state['monthly_schedule_edit_df'], staged)
                self.assertTrue(at.session_state['monthly_schedule_edit_dirty'])
                self.assertFalse(at.button(key='save_monthly_schedule_batch').disabled)

    def test_month_batch_failure_preserves_draft_and_allows_retry(self):
        f = self.fixture()
        self.observe_batch_save(f)
        at = self.launch(f)
        at.button(key='confirm_month_2026-10').click().run()
        staged = self.stage_manual_row(at)
        csv = f.data / 'monthly_schedule.csv'
        confirmation = f.data / 'monthly_schedule_confirmation.json'
        before_csv = csv.read_bytes()
        self.assertFalse(confirmation.exists())

        at.session_state['test_monthly_save_failure'] = True
        trace = self.click_batch_save(at)
        self.assertCountEqual(trace, ['run', 'save', 'render'])
        self.assertLess(trace.index('save'), trace.index('render'))
        self.assertTrue(any('合成書込エラー' in message.value for message in at.error))
        self.assertEqual(csv.read_bytes(), before_csv)
        self.assertFalse(confirmation.exists())
        pd.testing.assert_frame_equal(at.session_state['monthly_schedule_edit_df'], staged)
        self.assertTrue(at.session_state['monthly_schedule_edit_dirty'])
        self.assert_confirmation_ui(at, '確定待ち（未保存）', disabled=True)
        self.assertFalse(at.button(key='save_monthly_schedule_batch').disabled)

        at.session_state['test_monthly_save_failure'] = False
        trace = self.click_batch_save(at)
        self.assertCountEqual(trace, ['run', 'save', 'render'])
        self.assertLess(trace.index('save'), trace.index('render'))
        self.assert_confirmation_ui(at, '確定済み（保存済み）', disabled=True)
        pd.testing.assert_frame_equal(
            pd.read_csv(csv, dtype=str, keep_default_na=False), staged, check_dtype=False
        )
        self.assertEqual(json.loads(confirmation.read_text())['confirmed_months'], ['2026-10'])

    def test_main_cross_and_generation_share_counts_and_targets(self):
        f=self.fixture()
        self.observe_count_calls(f)
        f.write('students.csv',[dict(student_id=sid,display_name=sid,is_active=flag,join_date=start,leave_date=end,
                                     number_of_times={'OVER':'1','UNSET':'0'}.get(sid,'4'))
            for sid,flag,start,end in [('JOIN','true','2026-10-15',''),('LEAVE','true','','2026-10-20'),
                                     ('OFF','false','2026-01-01','2026-10-31'),('ENDED','true','','2026-09-30'),
                                     ('ZERO','true','',''),('OVER','true','',''),('UNSET','true','','')]])
        rows = [dict(student_id=sid, date=f'2026-10-{day}', slot='1', session_type='授業', reason='通常')
                for sid in ['JOIN','LEAVE','OFF','ENDED'] for day in ['10','15','20','21']]
        rows.extend([
            dict(rows[1]),  # An existing duplicate still triggers a warning and counts once.
            dict(rows[0], student_id='ZERO', date='2026-09-10'),
            dict(rows[0], student_id='ZERO', date='2026-11-10'),
            dict(rows[0], student_id='OVER', date='2026-10-10'),
            dict(rows[0], student_id='OVER', date='2026-10-15'),
        ])
        f.write('monthly_schedule.csv', rows)
        f.write('student_schedule.csv',[dict(student_id='OFF',weekday='水',slot='1',session_type='授業',week_pattern='毎週')])
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in f.data.glob('*.csv')}
        at=self.launch(f)
        table=next(d.value for d in at.dataframe if '予定授業回数' in d.value.columns).set_index('生徒')
        self.assertEqual(at.session_state['test_eligibility_calls'], 1)
        self.assertFalse(at.toggle(key='monthly_cross_count_open_2026_10').value)
        self.assertTrue(any('重複予定あり' in warning.value for warning in at.warning))
        self.assertIn('確認が必要：少ない 4人 / 多い 1人 / 月回数未設定 1人',
                      [warning.value for warning in at.warning])
        self.assertFalse(any('今月(10月)' in item.value.columns for item in at.dataframe))
        self.assertEqual(at.session_state['test_adjacent_count_calls'], [])
        current_month = [('2026-10-01', '2026-10-31')]
        self.assertEqual(at.session_state['test_prepared_months'], current_month)
        self.set_adjacent_comparison(at, True)
        self.assertEqual(at.session_state['test_adjacent_count_calls'], [(2026, 9), (2026, 11)])
        self.assertEqual(at.session_state['test_prepared_months'], current_month + [
            ('2026-09-01', '2026-09-30'), ('2026-11-01', '2026-11-30'),
        ])
        cross=next(d.value for d in at.dataframe if '今月(10月)' in d.value.columns).set_index('生徒')
        for sid,count in [('JOIN',3),('LEAVE',3),('OFF',4),('ENDED',0),('ZERO',0)]:
            self.assertEqual(table.loc[sid,'予定授業回数'],count)
            self.assertTrue(cross.loc[sid,'今月(10月)'].startswith(f'{count}/4 '))
        self.assertEqual(table.loc['JOIN','月回数'],'4')
        self.assertTrue(cross.loc['ZERO', '前月(9月)'].startswith('1/4 '))
        self.assertTrue(cross.loc['ZERO', '来月(11月)'].startswith('1/4 '))
        self.set_adjacent_comparison(at, False)
        self.assertFalse(any('今月(10月)' in item.value.columns for item in at.dataframe))
        self.assertEqual(at.session_state['test_adjacent_count_calls'], [(2026, 9), (2026, 11)])
        self.assertEqual(at.session_state['test_prepared_months'], current_month)
        self.set_adjacent_comparison(at, True)
        self.assertFalse(at.checkbox(key='monthly_cross_count_only_issue_2026_10').value)
        restored_cross = next(d.value for d in at.dataframe if '今月(10月)' in d.value.columns).set_index('生徒')
        pd.testing.assert_frame_equal(restored_cross, cross)
        at=self.launch(f,'⚙ 生成')
        preview=next(d.value for d in at.dataframe if '予定回数' in d.value.columns).set_index('生徒')
        self.assertEqual(preview.loc['OFF','月回数'],'4')
        self.assertEqual(preview.loc['OFF','予定回数'],4)
        self.assertEqual(preview.loc['ZERO','予定回数'],0)
        self.assertEqual({p:(p.read_bytes(),p.stat().st_mtime_ns) for p in before},before)

    def test_invalid_enrollment_keeps_error_with_and_without_plans(self):
        f = self.fixture()
        f.write('students.csv', [dict(student_id='BAD', display_name='架空生徒',
                                      is_active='true', join_date='invalid')])
        f.write('monthly_schedule.csv', [dict(student_id='BAD', date='2026-10-01',
                                              slot='1', session_type='授業')])
        at = self.launch(f)
        errors = [item.value for item in at.error]
        self.assertTrue(any('カレンダーの人数を集計できません' in error for error in errors))
        self.assertTrue(any('回数集計はできません。在籍日付を確認してください' in error for error in errors))

        f.write('monthly_schedule.csv', [])
        at.run()
        self.assertFalse(at.exception, [item.message for item in at.exception])
        errors = [item.value for item in at.error]
        self.assertFalse(any('カレンダーの人数を集計できません' in error for error in errors))
        self.assertTrue(any('回数集計はできません。在籍日付を確認してください' in error for error in errors))
        self.assertFalse(any('予定授業回数' in item.value.columns for item in at.dataframe))

    def test_reason_labels_remain_separated_by_student_and_month(self):
        f = self.fixture()
        f.write('students.csv', [
            dict(student_id='002', display_name='架空A', is_active='true', number_of_times=3),
            dict(student_id='2', display_name='架空B', is_active='true', number_of_times=2),
            dict(student_id='EMPTY', display_name='架空C', is_active='true', number_of_times=0),
            dict(student_id='OLD', display_name='架空D', is_active='false',
                 leave_date='2026-09-30', number_of_times=4),
        ])
        f.write('monthly_schedule.csv', [
            dict(student_id=sid, date=day, slot='1', session_type='授業', reason=reason)
            for sid, day, reason in [
                ('002', '2026-09-07', '追加授業'),
                ('002', '2026-10-01', '今月振替'),
                ('002', '2026-10-02', '前月振替'),
                ('002', '2026-10-03', ' 今月振替 '),
                ('002', '2026-10-04', '特別追加'),
                ('002', '2026-10-05', '通常'),
                ('002', '2026-10-06', '特典追加'),
                ('002', '2026-11-07', '自習'),
                ('2', '2026-10-01', '追加授業'),
                ('EMPTY', '2026-10-01', ''),
                ('OLD', '2026-10-03', '確認必要'),
            ]
        ])
        f.write('schedule_overrides.csv', [
            dict(student_id='002', date='2026-10-06', slot='1', action='キャンセル'),
        ])
        f.write('attendance_log.csv', [
            dict(student_id='OLD', date='2026-10-01', kind='lesson'),
        ])

        at = self.launch(f)
        table = next(item.value for item in at.dataframe if '予定授業回数' in item.value.columns)
        table = table.set_index('生徒')
        labels = '↑今月振替、↑特別追加(旧)、−前月振替'
        self.assertEqual(table['例外区分'].to_dict(), {
            '架空A': labels, '架空B': '↑追加授業', '架空C': '', '架空D': '',
        })
        self.assertEqual(table['予定授業回数'].to_dict(), {'架空A': 4, '架空B': 1, '架空C': 1, '架空D': 0})
        self.assertEqual(table.loc['架空D', '授業実績回数'], 1)
        self.assertIn('確認が必要：少ない 2人 / 多い 1人 / 月回数未設定 1人',
                      [warning.value for warning in at.warning])

        self.set_adjacent_comparison(at, True)
        cross = next(item.value for item in at.dataframe if '回数区分メモ' in item.value.columns)
        self.assertEqual(cross.set_index('生徒')['回数区分メモ'].to_dict(), {
            '架空A': f'前月:↑追加授業 / 今月:{labels} / 来月:−自習',
            '架空B': '今月:↑追加授業', '架空C': '', '架空D': '',
        })

    def test_actual_only_missing_master_confirmed_zero_and_adjacent_history(self):
        f=self.fixture()
        f.write('students.csv',[dict(student_id='OLD',display_name='退会済み',is_active='false',leave_date='2026-09-30',number_of_times='4')])
        f.write('attendance_log.csv',[dict(student_id='OLD',date='2026-10-01',kind='lesson')]*2+
                [dict(student_id='MISSING',date='2026-10-02',kind='lesson')])
        f.write('monthly_schedule.csv',[dict(student_id='OLD',date='2026-09-15',slot='1',session_type='授業',reason='通常')])
        confirmation=f.data/'monthly_schedule_confirmation.json'
        confirmation.write_text(json.dumps({'version':1,'confirmed_months':['2026-10'],'confirmed_dates':[]}))
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in f.data.iterdir() if p.is_file()}
        at=self.launch(f)
        table=next(d.value for d in at.dataframe if '授業実績回数' in d.value.columns).set_index('生徒')
        self.assertEqual(table.loc['退会済み','授業実績回数'],2)
        self.assertEqual(table.loc['退会済み','予定授業回数'],0)
        self.assertEqual(table.loc['MISSING | （マスタ未登録）','授業実績回数'],1)
        self.set_adjacent_comparison(at, True)
        cross=next(d.value for d in at.dataframe if '今月(10月)' in d.value.columns).set_index('生徒')
        self.assertTrue(cross.loc['退会済み','前月(9月)'].startswith('1/4 '))
        self.assertIn('確定済み',cross.loc['退会済み','今月(10月)'])
        self.assertTrue(any('月予定の状態：確定済み' in c.value for c in at.caption))
        self.assertEqual({p:(p.read_bytes(),p.stat().st_mtime_ns) for p in before},before)
        # With no current-month population at all, adjacent history remains reachable.
        f.write('attendance_log.csv',[])
        at=self.launch(f)
        self.set_adjacent_comparison(at, True)
        cross=next(d.value for d in at.dataframe if '今月(10月)' in d.value.columns).set_index('生徒')
        self.assertTrue(cross.loc['退会済み','前月(9月)'].startswith('1/4 '))
