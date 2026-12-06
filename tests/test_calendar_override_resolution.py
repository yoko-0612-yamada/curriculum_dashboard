"""Cancellation history must not suppress a later replacement."""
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
    def test_correction_removal_does_not_invent_replacement(self):
        # Existing correction removes the erroneous addition, preserving cancellation.
        ov=self.history(['キャンセル','追加'])
        corrected=ov.drop(index=1)
        self.assertTrue(self.call('_active_plan_rows',self.plan(corrected)).empty)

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

