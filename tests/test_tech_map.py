"""TECH MAP facts: synthetic data only; no production app/data import."""
import ast
from datetime import date
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd
import tech_map as tm
from . import support
from . import test_progress_ui as ui_support


class FactTests(unittest.TestCase):
    def setUp(self):
        self.h=support.RegressionCase();self.h.setUp();self.addCleanup(self.h.doCleanups)
        self.sources={k:tm.Source('empty',pd.DataFrame(columns=v)) for k,v in tm.SPECS.items()}
        self.put('curriculum_courses',[dict(course_id='C',course_name='架空教材',genre_id='G',is_active='true')])
        self.put('curriculum_tasks',[dict(course_id='C',task_id='T1',task_name='課題1',order='1',student_id='',is_active='true'),dict(course_id='C',task_id='T2',task_name='課題2',order='2',student_id='',is_active='true')])
    def put(self,name,rows):
        df=pd.DataFrame(rows)
        for c in tm.SPECS[name]:
            if c not in df:df[c]=''
        self.sources[name]=tm.Source('ok' if rows else 'empty',df.fillna(''))
    def progress(self,rows):
        self.put('curriculum_progress',[dict(student_id='A',course_id='C',task_id='T1',is_done='true',is_skip='false',done_date='2026-01-02',**{})|r for r in rows])
    def events(self,rows):
        self.put('progress_log',[dict(student_id='A',course_id='C',date='2026-01-03',curriculum='G',item='架空教材',note='course_done',status='done')|r for r in rows])
    def facts(self):return tm.extract_facts(self.sources,'A',self.h.ns['resolve_course_history_ids'],self.h.ns['active_curriculum_task_mask'])
    def course(self):return self.facts()['courses'][0]
    def test_no_history(self):
        r=self.course();self.assertEqual(r['active_task_count'],2);self.assertFalse(r['has_records']);self.assertIn('未経験とは判定しません',r['record_label']);self.assertEqual(r['internal_status'],'unassessed')
    def test_one_completion(self):
        self.progress([{}]);r=self.course();self.assertEqual(r['completed_task_ids'],['T1']);self.assertEqual(r['first_completion_date'],'2026-01-02')
    def test_multiple_completion_dates(self):
        self.progress([{},dict(task_id='T2',done_date='2026-02-03')]);r=self.course();self.assertEqual(r['completed_task_count'],2);self.assertEqual(r['last_completion_date'],'2026-02-03')
    def test_all_tasks_does_not_create_course_done(self):
        self.progress([{},dict(task_id='T2')]);r=self.course();self.assertFalse(r['has_course_done']);self.assertEqual(r['internal_status'],'unassessed')
    def test_task_skip_not_completion(self):
        self.progress([dict(is_done='false',is_skip='true',done_date='')]);r=self.course();self.assertEqual(r['completed_task_count'],0);self.assertEqual(r['skipped_task_ids'],['T1'])
    def test_unfinished_row_not_experience(self):
        self.progress([dict(is_done='false',done_date='')]);r=self.course();self.assertTrue(r['has_records']);self.assertEqual(r['record_label'],'記録あり（完了・skip記録なし）')
    def test_explicit_course_done(self):
        self.events([{}]);r=self.course();self.assertTrue(r['has_course_done']);self.assertEqual(r['course_done_dates'],['2026-01-03']);self.assertTrue(any('誤りとは断定しません' in x for x in r['unresolved_flags']))
    def test_course_skip(self):
        self.events([dict(note='course_skip',status='skip')]);r=self.course();self.assertTrue(r['has_course_skip']);self.assertFalse(r['has_course_done'])
    def test_partial_then_skip(self):
        self.progress([{}]);self.events([dict(note='course_skip',status='skip')]);r=self.course();self.assertEqual(r['completed_task_count'],1);self.assertTrue(r['has_course_skip'])
    def test_inactive_history_and_done(self):
        self.sources['curriculum_courses'].frame.loc[0,'is_active']='false'
        self.progress([{}]);self.events([{}]);r=self.course();self.assertFalse(r['current_active']);self.assertTrue(r['has_course_done']);self.assertEqual(r['completed_task_count'],1)
    def test_active_and_legacy_blank(self):
        self.assertTrue(self.course()['current_active']);self.sources['curriculum_courses'].frame.loc[0,'is_active']='';self.assertTrue(self.course()['current_active'])
    def test_personal_tasks_and_inactive_tasks(self):
        rows=self.sources['curriculum_tasks'].frame.to_dict('records')
        rows += [dict(course_id='C',task_id='A1',task_name='個別',student_id='A',is_active='true'),dict(course_id='C',task_id='B1',task_name='別生徒',student_id='B',is_active='true'),dict(course_id='C',task_id='OLD',task_name='過去',student_id='',is_active='false')]
        self.put('curriculum_tasks',rows);self.progress([dict(task_id='OLD')]);r=self.course();self.assertEqual(r['active_task_count'],3);self.assertTrue(r['has_individual_tasks']);self.assertEqual(r['completed_task_ids'],['OLD']);self.assertFalse(any('存在しません' in x for x in r['unresolved_flags']))
    def test_legacy_unique_resolution_no_mutation(self):
        self.events([dict(course_id='')]);before=self.sources['progress_log'].frame.copy(deep=True);r=self.course();self.assertTrue(r['has_course_done']);self.assertEqual(r['history_resolution'],['旧名称から一意に解決']);pd.testing.assert_frame_equal(before,self.sources['progress_log'].frame)
    def test_legacy_ambiguous_unresolved(self):
        self.put('curriculum_courses',[dict(course_id=c,course_name='架空教材',genre_id='G',is_active='true') for c in ['C','D']]);self.events([dict(course_id='')]);f=self.facts();self.assertEqual(len(f['unresolved_history']),1);self.assertFalse(any(r['has_course_done'] for r in f['courses']))
    def test_explicit_id_after_rename(self):
        self.events([dict(item='旧名称')]);self.assertTrue(self.course()['has_course_done']);self.assertEqual(self.course()['history_resolution'],['ID指定'])
    def test_missing_master(self):
        self.progress([dict(course_id='MISSING')]);r=next(x for x in self.facts()['courses'] if x['course_id']=='MISSING');self.assertEqual(r['completed_task_count'],1);self.assertIsNone(r['current_active']);self.assertIsNone(r['active_task_count']);self.assertTrue(any('マスタ欠落' in x for x in r['unresolved_flags']))
    def test_invalid_dates_preserved(self):
        self.progress([dict(done_date='bad-date')]);self.events([dict(date='bad-event')]);r=self.course();self.assertEqual(r['completed_task_count'],1);self.assertEqual(r['first_completion_date'],'');self.assertEqual(r['course_done_dates'],['bad-event']);self.assertTrue(any('不正な日付' in x for x in r['unresolved_flags']))
    def test_course_and_task_conflicts(self):
        self.progress([dict(is_skip='true')]);self.events([{},dict(note='course_skip',status='skip')]);r=self.course();self.assertTrue(r['has_course_done'] and r['has_course_skip']);self.assertTrue(any('同じ課題に' in x for x in r['unresolved_flags']));self.assertTrue(any('両方' in x for x in r['unresolved_flags']))
    def test_missing_task_and_other_owner_evidence(self):
        self.progress([dict(task_id='DELETED')]);self.assertTrue(any('存在しません' in x for x in self.course()['unresolved_flags']))
        self.sources['curriculum_tasks'].frame.loc[0,'student_id']='B';self.progress([{}]);self.assertTrue(any('別生徒向け' in x for x in self.course()['unresolved_flags']))
    def test_duplicate_progress_not_last_row_wins(self):
        self.progress([{},dict(is_done='false',is_skip='true',done_date='')]);a=self.course();self.sources['curriculum_progress'].frame=self.sources['curriculum_progress'].frame.iloc[::-1];b=self.course();self.assertEqual(a['completed_task_ids'],b['completed_task_ids']);self.assertEqual(a['skipped_task_ids'],b['skipped_task_ids']);self.assertTrue(any('複数' in x for x in a['unresolved_flags']))
    def test_mapping_and_unmapped(self):
        mapping=[dict(technology_id='example',technology_name='試験技術',display_order=1,course_ids=['C','UNKNOWN'])]
        groups,other=tm.group_technologies(self.facts(),mapping);self.assertEqual(len(groups[0]['courses']),1);self.assertEqual(other,[]);self.assertEqual(groups[0]['missing_course_ids'],['UNKNOWN'])
        groups,other=tm.group_technologies(self.facts());self.assertEqual(len(groups),8);self.assertEqual(len(other),1);self.assertTrue(all(not g['course_ids'] for g in groups))
    def test_many_to_one_and_one_to_many(self):
        self.events([dict(course_id='D')]);mapping=[dict(technology_id=k,technology_name=k,display_order=i,course_ids=['C','D']) for i,k in enumerate(['one','two'])]
        groups,_=tm.group_technologies(self.facts(),mapping);self.assertEqual([len(g['courses']) for g in groups],[2,2]);self.assertTrue(all(g['internal_status']=='unassessed' for g in groups))
    def test_missing_failed_sources_stop(self):
        for state in ['missing','error']:
            self.sources['curriculum_progress']=tm.Source(state)
            with self.assertRaises(ValueError):self.facts()
    def test_unassigned_progress_and_other_log(self):
        self.progress([dict(course_id='')]);self.events([dict(course_id='',note='other',status='done')]);f=self.facts();self.assertEqual(len(f['unassigned_progress']),1);self.assertEqual(len(f['other_history']),1);self.assertFalse(f['courses'][0]['has_course_done'])
    def test_student_status_all_history_ids(self):
        self.put('students',[dict(student_id='A',display_name='架空A',join_date='2020-01-01',leave_date='2021-01-01',is_active='false'),dict(student_id='B',display_name='架空B',join_date='2099-01-01',leave_date='',is_active='true'),dict(student_id='X',display_name='架空X',join_date='bad',leave_date='',is_active='true')]);self.progress([dict(student_id='UNKNOWN')]);opts=tm.student_options(self.sources,self.h.ns['student_status_display'],date(2026,1,1));self.assertEqual(opts['A']['state'],'退会');self.assertEqual(opts['B']['state'],'入会前');self.assertEqual(opts['X']['state'],'要確認');self.assertIn('UNKNOWN',opts)
    def test_read_states_and_one_read_per_file(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'x.csv';self.assertEqual(tm.read_source(p,['id']).state,'missing');self.assertFalse(p.exists())
            p.write_text('id\n');self.assertEqual(tm.read_source(p,['id']).state,'empty')
            p.write_text('id\na\n');self.assertEqual(tm.read_source(p,['id']).state,'ok')
            for content in ['', 'wrong\n','id\n"broken','id\na,b\n']:
                p.write_text(content);before=(p.read_bytes(),p.stat().st_mtime_ns);self.assertEqual(tm.read_source(p,['id']).state,'error');self.assertEqual(before,(p.read_bytes(),p.stat().st_mtime_ns))
            for name,cols in tm.SPECS.items():pd.DataFrame(columns=cols).to_csv(Path(d)/(name+'.csv'),index=False)
            with patch.object(tm.pd,'read_csv',wraps=pd.read_csv) as reader: tm.read_sources(d);self.assertEqual(reader.call_count,len(tm.SPECS))
    def test_auxiliary_ids_no_automatic_integration(self):
        self.put('kentei_progress',[dict(student_id='K',grade='4',task_id='KT',is_done='true',is_skip='false',done_date='2026-01-01')]);self.put('sub_progress_log',[dict(student_id='S',sub_id='SUB',item_id='I',completed_at='2026-01-01')]);opts=tm.student_options(self.sources,self.h.ns['student_status_display'],date.today());self.assertTrue({'K','S'}<=set(opts));self.assertFalse(self.course()['has_records'])


class TechMapUiTests(unittest.TestCase):
    def setUp(self):
        self.f=ui_support.ProgressUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        shutil.copyfile(Path(tm.__file__),self.f.app.parent/'tech_map.py')
    def launch(self,section='🧭 TECH MAP確認'):
        from streamlit.testing.v1 import AppTest
        a=AppTest.from_file(str(self.f.app),default_timeout=40)
        a.session_state['auth_ok']=True;a.session_state['page_state']='管理（入力）';a.session_state['admin_section_selector']=section
        a.run();self.assertFalse(a.exception,[x.message for x in a.exception]);return a
    def test_readonly_view_and_all_data_unchanged(self):
        self.f.write('curriculum_progress.csv',[dict(student_id='DEMO001',course_id='DEMO_C01',task_id='DEMO_T01',is_done='true',is_skip='false',done_date='2026-01-01')])
        before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.f.data.iterdir()}
        a=self.launch();self.assertTrue(any('未判定' in x.value for x in a.markdown));self.assertTrue(any('未設定教材' in x.label for x in a.expander));self.assertTrue(any('完了課題数：1' in x.value for x in a.markdown));self.assertFalse(any(('保存' in b.label or '訂正' in b.label or '無効化' in b.label) and b.label not in ['全生徒共通の表示設定を保存','表示設定を再読込（未保存の設定編集を破棄）'] for b in a.button))
        after={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.f.data.iterdir()};self.assertEqual(before,after)
    def test_bad_source_warning_not_no_records(self):
        # Auxiliary reader is independent of existing dashboard startup normalization.
        (self.f.data/'sub_progress_log.csv').write_text('wrong\n')
        a=self.launch();self.assertTrue(any('sub_progress_log.csv：読込失敗' in x.value for x in a.warning));self.assertFalse(a.exception)
    def test_primary_failure_stops_facts(self):
        (self.f.data/'curriculum_progress.csv').write_text('wrong\n')
        a=self.launch()
        self.assertTrue(any('通常教材の事実集計を停止' in x.value for x in a.error))
        self.assertFalse(any('未設定教材' in x.label for x in a.expander))

    def test_retired_and_unknown_student_selection(self):
        self.f.write('students.csv',[dict(student_id='DEMO001',display_name='退会済み架空生徒',is_active='false',join_date='2020-01-01',leave_date='2021-01-01')])
        self.f.write('curriculum_progress.csv',[dict(student_id='UNKNOWN',course_id='DEMO_C01',task_id='DEMO_T01',is_done='true',is_skip='false',done_date='2026-01-01')])
        a=self.launch()
        a.checkbox(key='admin_include_inactive').check().run()
        self.assertTrue(any('退会' in x for x in a.selectbox(key='tech_map_student').options))
        a.selectbox(key='tech_map_student').set_value('UNKNOWN').run()
        self.assertFalse(a.exception)
        self.assertTrue(any('完了課題数：1' in x.value for x in a.markdown))
        self.assertTrue(any('マスタと対応' in x.value for x in a.warning))

    def test_unselected_screen_no_tech_map_io(self):
        (self.f.data/'sub_progress_log.csv').write_text('wrong\n')
        with patch.object(tm,'read_sources',side_effect=AssertionError('not called')):
            a=self.launch('ℹ️ 運用メモ')
        self.assertFalse(any('TECH MAP状態' in x.value for x in a.markdown))
