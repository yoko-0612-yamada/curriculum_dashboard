"""Cancellation history must not suppress a later replacement."""
import datetime as dt
import json
from unittest.mock import Mock, patch

import pandas as pd
from .support import RegressionCase, Stopped

class OverrideResolutionTests(RegressionCase):
    def setUp(self):
        super().setUp()
        self.empty=pd.DataFrame()
        self.students=pd.DataFrame([dict(student_id=s,display_name=s,is_active='true') for s in ['A','B']])
        self.month=pd.DataFrame([dict(student_id='A',date=d,slot='1',session_type=t) for d,t in [('2026-12-06','授業'),('2026-12-13','自習')]])
    def history(self,actions,kind='授業',note='手動'):
        return pd.DataFrame([dict(student_id='A',date='2026-12-13',slot='1',action=a,session_type=kind,note=note) for a in actions])
    def plan(self,ov,month=None,day='2026-12-13'):
        return self.call('build_daily_plan_for_date',day,self.students,self.empty,self.month if month is None else month,ov,self.empty,include_inactive=True)
    def test_sequences_and_types(self):
        for actions,expected in [(['追加','キャンセル'],0),(['キャンセル','追加'],1),(['キャンセル','追加','キャンセル'],0),(['追加','キャンセル','追加'],1)]:
            for kind in ['授業','自習']:
                for note in ['手動','座席予約連携 R / 追加']:
                    for month in [self.month,self.empty]:
                        with self.subTest(actions=actions,kind=kind,note=note,monthly=not month.empty):
                            ov=self.history(actions,kind,note);before=ov.copy(deep=True)
                            active=self.call('_active_plan_rows',self.plan(ov,month))
                            self.assertEqual(len(active),expected)
                            if expected:self.assertEqual(active.iloc[0].session_type,kind)
                            pd.testing.assert_frame_equal(ov,before)
    def test_transfer_and_duplicate_guard(self):
        ov=self.history(['キャンセル'],kind='自習')
        for day,action in [('2026-12-06','キャンセル'),('2026-12-13','追加')]:
            ov=self.call('upsert_schedule_override_row',ov,student_id='A',d=day,slot='1',action=action,session_type='授業',note='月カレンダー手動振替 / 振替追加')
        self.assertEqual(len(ov),3)
        self.assertTrue(self.plan(ov,day='2026-12-06').empty)
        self.assertEqual(self.plan(ov).iloc[0].session_type,'授業')
        resolved=self.call('resolve_schedule_override_history',ov)
        self.assertEqual(resolved.loc[resolved.action.eq('キャンセル'),'date'].tolist(),['2026-12-06'])
        with self.assertRaises(Stopped):
            self.call('require_unique_schedule_slot','2026-12-13','A','1',self.students,self.empty,self.month,ov,self.empty)
        counted=self.call('monthly_count_plan',2026,12,self.students,self.month,ov,self.empty)
        self.assertEqual(len(self.call('_active_plan_rows',counted)),1)
    def test_key_isolation_and_source_immutability(self):
        ov=self.history(['キャンセル','追加'])
        others=pd.concat([self.history(['キャンセル']).assign(student_id='B'),self.history(['キャンセル']).assign(date='2026-12-14'),self.history(['キャンセル']).assign(slot='2')],ignore_index=True)
        ov=pd.concat([ov,others],ignore_index=True);before=ov.copy(deep=True)
        resolved=self.call('resolve_schedule_override_history',ov)
        self.assertEqual(len(resolved),4)
        self.assertEqual(len(resolved[resolved.action.eq('キャンセル')]),3)
        pd.testing.assert_frame_equal(ov,before)
    def test_date_parsing_reuses_exact_spellings_without_changing_history(self):
        iso = '2026-12-13'
        slash = '2026/12/13'
        invalid = '日付不明'
        padded_invalid = f' {invalid} '
        history = pd.DataFrame([
            ('002', iso, '1', 'キャンセル'),
            ('2', iso, '1', 'キャンセル'),
            ('002', slash, '01', '追加'),
            ('002', padded_invalid, '2', 'キャンセル'),
            ('002', invalid, '2.0', '時間変更'),
            ('002', padded_invalid, '2', '追加'),
            ('002', '', '3', 'キャンセル'),
            ('2', '', '3', '追加'),
            ('002', '', '3', '追加'),
            ('002', iso, '4', 'キャンセル'),
            ('002', iso, '5', '追加'),
            ('002', iso, '5', 'キャンセル'),
        ], columns=['student_id', 'date', 'slot', 'action'],
           index=[8, 1, 6, 6, 7, 9, 1, 4, 5, 2, 0, 3])
        original = history.copy(deep=True)

        with patch.object(pd, 'to_datetime', wraps=pd.to_datetime) as parse:
            resolved = self.call('resolve_schedule_override_history', history)
        self.assertCountEqual(
            [call.args[0] for call in parse.call_args_list],
            [iso, slash, invalid, padded_invalid, ''],
        )
        pd.testing.assert_frame_equal(resolved, original.iloc[[1, 2, 4, 5, 7, 8, 9, 10, 11]])
        pd.testing.assert_frame_equal(history, original)

        # Removing the later addition makes the earlier cancellation effective again.
        corrected = original.iloc[[0, 1, *range(3, len(original))]]
        with patch.object(pd, 'to_datetime', wraps=pd.to_datetime) as parse:
            resolved = self.call('resolve_schedule_override_history', corrected)
        self.assertCountEqual(
            [call.args[0] for call in parse.call_args_list],
            [iso, invalid, padded_invalid, ''],
        )
        pd.testing.assert_frame_equal(resolved, original.iloc[[0, 1, 4, 5, 7, 8, 9, 10, 11]])

    def test_date_parsing_keeps_non_text_values_distinct_from_text(self):
        history = pd.DataFrame([
            ('002', 1, '1', 'キャンセル'),
            ('002', '1', '1', '追加'),
            ('2', pd.Timestamp('2026-12-13T23:15:00-05:00'), '2', 'キャンセル'),
            ('2', '2026/12/13', '2', '追加'),
        ], columns=['student_id', 'date', 'slot', 'action'])

        resolved = self.call('resolve_schedule_override_history', history)

        pd.testing.assert_frame_equal(resolved, history.iloc[[0, 1, 3]])

    def test_correction_removal_does_not_invent_replacement(self):
        # Existing correction removes the erroneous addition, preserving cancellation.
        ov=self.history(['キャンセル','追加'])
        corrected=ov.drop(index=1)
        self.assertTrue(self.call('_active_plan_rows',self.plan(corrected)).empty)

    def test_prepared_calendar_days_keep_display_and_duplicate_results(self):
        first, second, confirmed_empty, unconfirmed = (
            '2026-12-06', '2026-12-13', '2026-12-20', '2026-12-27',
        )
        students = self.students.replace({'A': '002', 'B': '2'})
        month = pd.DataFrame([
            ('002', first, '01', '授業'),
            ('002', first, '1.0', '自習'),
            ('2', first, '1', '授業'),
            ('002', second, '1', '自習'),
            ('2', '2027-01-03', '3', '授業'),
        ], columns=['student_id', 'date', 'slot', 'session_type'])
        overrides = pd.DataFrame([
            ('002', first, '2', '追加', '授業', '座席予約連携 R1 / 追加'),
            ('002', first, '2', 'キャンセル', '授業', '座席予約連携 R1 / 元予定取消'),
            ('002', second, '1', 'キャンセル', '自習', '手動取消'),
            ('002', second, '1', '追加', '授業', '月カレンダー手動振替 / 振替追加'),
            ('2', second, '3', '追加', '授業', '座席予約連携 R2 / 追加'),
            ('2', second, '3', '時間変更', '自習', '座席予約連携 R2 / 種別変更 / 自習'),
            ('2', '2027-01-03', '3', 'キャンセル', '授業', '別月の取消'),
        ], columns=['student_id', 'date', 'slot', 'action', 'session_type', 'note'],
           index=[22, 4, 98, 16, 1, 70, 35])
        weekly = pd.DataFrame([
            dict(student_id='002', weekday='日', slot='7', session_type='授業'),
        ])
        self.ns['MONTHLY_SCHEDULE_CONFIRMATION_JSON'].write_text(json.dumps({
            'version': 1, 'confirmed_months': [], 'confirmed_dates': [confirmed_empty],
        }), encoding='utf-8')
        confirmation = self.call('load_monthly_schedule_confirmation')

        for slash_dates in (False, True):
            dates = '/' if slash_dates else '-'
            monthly = month.assign(date=month['date'].str.replace('-', dates, regex=False))
            history = overrides.assign(date=overrides['date'].str.replace('-', dates, regex=False))
            resolved = self.call('resolve_schedule_override_history', history)
            monthly_before = monthly.copy(deep=True)
            resolved_before = resolved.copy(deep=True)
            prepared = self.call(
                'prepare_monthly_calendar_days', dt.date(2026, 12, 1), dt.date(2026, 12, 31),
                monthly, resolved, confirmation,
            )
            calendar_inputs = self.call('_prepare_daily_plan_inputs', students, self.empty, include_inactive=True)
            for day in (first, second, confirmed_empty, unconfirmed):
                with self.subTest(day=day, slash_dates=slash_dates):
                    args = (day, students, weekly, monthly, history, self.empty)
                    kwargs = dict(resolved_overrides_df=resolved)
                    base_plan = self.call('_prepare_daily_base_plan', dt.date.fromisoformat(day), weekly,
                                          monthly, calendar_inputs[1], prepared_calendar_day=prepared[day])
                    base_before = base_plan.copy(deep=True)
                    shared = dict(kwargs, prepared_calendar_day=prepared[day],
                                  prepared_calendar_inputs=calendar_inputs, prepared_base_plan=base_plan)
                    guards = {'_prepare_daily_base_plan': Mock(side_effect=AssertionError('基本予定の再計算'))}
                    day_overrides = prepared[day]['overrides']
                    additions = None
                    if not day_overrides.empty:
                        additions = self.call('_prepare_daily_override_additions', dt.date.fromisoformat(day),
                                              day_overrides, calendar_inputs, for_shared_use=True)
                        shared['prepared_calendar_day'] = dict(prepared[day], override_additions=additions)
                    if day == first:
                        self.assertIsNotNone(additions)
                        addition_rows_before = additions[2].copy(deep=True)
                        guards['_prepare_daily_override_additions'] = Mock(side_effect=AssertionError('追加・時間変更の再準備'))
                    elif day == second:
                        self.assertIsNone(additions)
                    if not base_plan.empty and not base_plan.duplicated(['student_id', 'date', 'slot']).any():
                        enriched = self.call('_enrich_daily_base_plan', base_plan, calendar_inputs[0], calendar_inputs[2])
                        enriched_before = enriched.copy(deep=True)
                        shared['prepared_enriched_base_plan'] = enriched
                        guards['_enrich_daily_base_plan'] = Mock(side_effect=AssertionError('生徒情報と時刻の再結合'))
                    with patch.dict(self.ns, guards):
                        display = self.call('build_daily_plan_for_date', *args, include_inactive=True, **shared)
                        warnings = self.call('schedule_duplicate_rows', *args, **shared)
                    for guard in guards.values():
                        guard.assert_not_called()
                    if 'prepared_enriched_base_plan' in shared:
                        pd.testing.assert_frame_equal(enriched, enriched_before)
                    if day == first:
                        pd.testing.assert_frame_equal(additions[2], addition_rows_before)
                    pd.testing.assert_frame_equal(base_plan, base_before)
                    pd.testing.assert_frame_equal(
                        display, self.call('build_daily_plan_for_date', *args, include_inactive=True, **kwargs),
                    )
                    pd.testing.assert_frame_equal(
                        warnings, self.call('schedule_duplicate_rows', *args, **kwargs),
                    )
                    active = self.call('_active_plan_rows', display)
                    if day == first:
                        self.assertEqual(len(active), 2)
                        self.assertEqual(warnings['student_id'].tolist(), ['002', '002'])
                        if not slash_dates:
                            self.assertIn('キャンセル', display['override_status'].tolist())
                    elif day == second:
                        self.assertTrue(warnings.empty)
                        self.assertEqual(set(zip(active['student_id'], active['session_type'])),
                                         {('002', '授業'), ('2', '自習')})
                    elif day == confirmed_empty:
                        self.assertTrue(display.empty)
                        self.assertTrue(warnings.empty)
                    elif day == unconfirmed:
                        self.assertEqual(active['slot'].tolist(), ['7'])
            pd.testing.assert_frame_equal(monthly, monthly_before)
            pd.testing.assert_frame_equal(resolved, resolved_before)

    def test_linked_history_that_changes_warning_candidates_is_not_shared(self):
        day = '2026-12-06'
        students = self.students.replace({'A': '002', 'B': '2'})
        monthly = pd.DataFrame([
            dict(student_id='002', date=day, slot='2', session_type='授業'),
            dict(student_id='002', date=day, slot='2.0', session_type='自習'),
            dict(student_id='2', date=day, slot='2', session_type='授業'),
        ])
        overrides = pd.DataFrame([
            dict(student_id='002', date=day, slot='3', session_type='自習',
                 action='時間変更', note='座席予約連携 R1 / 時間変更'),
            dict(student_id='002', date=day, slot='3.0', session_type='授業',
                 action='追加', note='座席予約連携 R2 / 追加'),
        ], index=[7, 3])
        resolved = self.call('resolve_schedule_override_history', overrides)
        prepared = self.call('prepare_monthly_calendar_days', day, day, monthly, resolved,
                             {'confirmed_months': [], 'confirmed_dates': []})[day]
        calendar_inputs = self.call('_prepare_daily_plan_inputs', students, self.empty, include_inactive=True)
        prepared['override_additions'] = self.call(
            '_prepare_daily_override_additions', dt.date.fromisoformat(day), prepared['overrides'],
            calendar_inputs, for_shared_use=True,
        )
        self.assertIsNone(prepared['override_additions'])
        args = (day, students, self.empty, monthly, overrides, self.empty)
        shared = dict(prepared_calendar_day=prepared, prepared_calendar_inputs=calendar_inputs)
        display = self.call('build_daily_plan_for_date', *args, include_inactive=True, **shared)
        warnings = self.call('schedule_duplicate_rows', *args, **shared)
        self.assertEqual(display.loc[display['student_id'].eq('002'), 'slot'].tolist(), ['3'])
        self.assertEqual(display.loc[display['student_id'].eq('2'), 'slot'].tolist(), ['2'])
        self.assertEqual(warnings[['student_id', 'slot']].values.tolist(), [['002', '2'], ['002', '2']])

    def test_slot_pair_matching_keeps_crossed_pairs_and_applies_cancellation_after_addition(self):
        day = '2026-12-06'
        students = self.students.replace({'A': '002', 'B': '2'})
        monthly = pd.DataFrame([
            dict(student_id=' 002 ', date=day, slot='01', session_type='授業'),
            dict(student_id='002', date=day, slot='2.0', session_type='授業'),
            dict(student_id='002', date=day, slot='2', session_type='自習'),
            dict(student_id='2', date=day, slot='1', session_type='授業'),
            dict(student_id='2', date=day, slot='02', session_type='授業'),
        ], index=[9, 5, 5, 7, 1])
        overrides = pd.DataFrame([
            dict(student_id='002', date=day, slot='1.0', session_type='自習',
                 action='追加', note='月カレンダー手動振替'),
            dict(student_id='002', date=day, slot='1', session_type='授業', action='キャンセル'),
            dict(student_id='2', date=day, slot='2.0', session_type='授業', action='キャンセル'),
        ])

        raw = monthly.assign(student_id_key='旧データ', slot_key='旧データ')
        raw_before = raw.copy(deep=True)
        filtered = self.call('_filter_daily_plan_by_slot_keys', raw, {('002', '1'), ('2', '2')})
        pd.testing.assert_frame_equal(filtered, monthly.iloc[[1, 2, 3]])
        pd.testing.assert_frame_equal(raw, raw_before)

        args = (day, students, self.empty, monthly, overrides, self.empty)
        display = self.call('build_daily_plan_for_date', *args, include_inactive=True)
        warnings = self.call('schedule_duplicate_rows', *args)
        self.assertEqual(display[['student_id', 'slot']].values.tolist(), [['002', '2'], ['2', '1']])
        self.assertEqual(warnings[['student_id', 'slot']].values.tolist(), [['002', '2'], ['002', '2']])

    def test_shared_daily_base_retains_duplicate_student_master_rows(self):
        day = '2026-12-06'
        students = pd.DataFrame([
            dict(student_id='002', display_name='架空マスタ先行'),
            dict(student_id=' 002 ', display_name='架空マスタ後続'),
            dict(student_id='2', display_name='架空別ID'),
        ])
        monthly = pd.DataFrame([
            dict(student_id='002', date=day, slot='1.0', session_type='授業'),
            dict(student_id='2', date=day, slot='1', session_type='自習'),
        ])
        times = pd.DataFrame([
            dict(weekday='日', slot='1', start='13:00', end='14:00'),
            dict(weekday='日', slot='1.0', start='14:00', end='15:00'),
        ])
        calendar_inputs = self.call('_prepare_daily_plan_inputs', students, times, include_inactive=True)
        base_students, active_ids, timeslots = calendar_inputs
        base = self.call('_prepare_daily_base_plan', dt.date.fromisoformat(day), self.empty, monthly, active_ids)
        self.assertFalse(base.duplicated(['student_id', 'date', 'slot']).any())
        enriched = self.call('_enrich_daily_base_plan', base, base_students, timeslots)
        self.assertEqual(enriched['student_id'].tolist(), ['002', '002', '2'])

        args = (day, students, self.empty, monthly, self.empty, times)
        shared = dict(prepared_calendar_inputs=calendar_inputs, prepared_base_plan=base,
                      prepared_enriched_base_plan=enriched)
        display = self.call('build_daily_plan_for_date', *args, include_inactive=True, **shared)
        warnings = self.call('schedule_duplicate_rows', *args, **shared)
        pd.testing.assert_frame_equal(display, self.call('build_daily_plan_for_date', *args, include_inactive=True))
        pd.testing.assert_frame_equal(warnings, self.call('schedule_duplicate_rows', *args))
        self.assertEqual(display['display_name'].tolist(), ['架空マスタ後続', '架空別ID'])
        self.assertEqual(warnings['student_id'].tolist(), ['002', '002'])
        self.assertEqual(warnings['start'].tolist(), ['13:00', '13:00'])

from . import test_student_calendar_list as calendar_fixture
import unittest

class CalendarResolutionUiTests(unittest.TestCase):
    setUp = calendar_fixture.StudentCalendarListTests.setUp
    launch = calendar_fixture.StudentCalendarListTests.launch
    ok = calendar_fixture.StudentCalendarListTests.ok
    select = calendar_fixture.StudentCalendarListTests.select
    rows = calendar_fixture.StudentCalendarListTests.rows
    def test_replacement_calendar_and_student_list(self):
        self.f.write('monthly_schedule.csv',[
            dict(date='2026-12-06',student_id='A',slot='1',session_type='授業'),
            dict(date='2026-12-13',student_id='A',slot='1',session_type='自習')])
        self.f.write('schedule_overrides.csv',[
            dict(date='2026-12-13',student_id='A',slot='1',action='キャンセル',session_type='自習'),
            dict(date='2026-12-06',student_id='A',slot='1',action='キャンセル',session_type='授業',note='月カレンダー手動振替 / 元予定取消'),
            dict(date='2026-12-13',student_id='A',slot='1',action='追加',session_type='授業',note='月カレンダー手動振替 / 振替追加')])
        self.launch()
        self.assertEqual(len(self.rows()),2)
        self.rows()[1].click().run();self.ok()
        self.assertTrue(any('授業' in x.value for x in self.at.caption))

