"""Synthetic-only Phase E mapping, persistence, and real Streamlit integration."""
from datetime import date
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import tech_map_progress as entry
import tech_map_events as events
from tech_map_settings import default_config
from . import test_progress_ui as progress_fixture


def mapping(*technologies, tasks=()):
    return {t:dict(approval_status='approved', course_ids=['DEMO_C01'], task_ids=tasks,
                   mapping_version='test_mapping_v1') for t in technologies}


class MappingTests(TestCase):
    def get(self, maps, tasks=('DEMO_T01',), config=None):
        return entry.candidates(config or default_config(), maps, 'DEMO_C01', tasks)
    def test_single(self):
        self.assertEqual([x['technology_id'] for x in self.get(mapping('python'))], ['python'])
    def test_multiple(self):
        self.assertEqual(len(self.get(mapping('scratch','python'))), 2)
    def test_task_restriction(self):
        m=mapping('python',tasks=['DEMO_T02'])
        self.assertEqual(self.get(m),[])
        self.assertEqual(self.get(m,['DEMO_T01','DEMO_T02'])[0]['source_task_ids'],['DEMO_T02'])
    def test_missing(self):self.assertEqual(self.get({}),[])
    def test_unapproved(self):
        m=mapping('python');m['python']['approval_status']='unapproved';self.assertEqual(self.get(m),[])
    def test_wrong_course(self):
        m=mapping('python');m['python']['course_ids']=['OTHER'];self.assertEqual(self.get(m),[])
    def test_hidden(self):
        c=default_config()
        next(x for x in c['technologies'] if x['technology_id']=='python')['include']=False
        self.assertEqual(self.get(mapping('python'),config=c),[])


class EntryTests(TestCase):
    def setUp(self):
        self.f=progress_fixture.ProgressUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.day=date.today();self.data=self.f.data;self.path=self.data/'tech_map_events.csv'
        self.maps=mapping('python')
        self.patcher=patch.object(entry,'MAPPING_DRAFTS',self.maps);self.patcher.start();self.addCleanup(self.patcher.stop)
    def progress(self):
        self.f.write('curriculum_progress.csv',[dict(student_id='DEMO001',course_id='DEMO_C01',task_id='DEMO_T01',is_done='true',is_skip='false',done_date=str(self.day))])
    def operation(self):return dict(context=('DEMO001','DEMO_C01',str(self.day)),technology='python')
    def row(self,milestone='experienced'):
        return events.make_event('DEMO001','python',milestone,self.day,source_course_id='DEMO_C01',source_task_ids=['DEMO_T01'],criteria_version=entry.CRITERIA['python']['criteria_version'],mapping_version='test_mapping_v1')
    def save(self,m='experienced',op=None):return entry.save_record(self.data,op or self.operation(),self.row(m),self.day)
    def test_experienced(self):
        self.progress();self.save();self.assertEqual(events.load(self.path).iloc[0].milestone,'experienced')
    def test_intro_no_automatic_experience(self):
        self.progress();self.save('intro_completed');df=events.load(self.path)
        self.assertEqual(list(df.milestone),['intro_completed'])
    def test_duplicate(self):
        self.progress();self.save()
        with self.assertRaises(ValueError):self.save()
        self.assertEqual(len(events.load(self.path)),1)
    def test_milestones_independent(self):
        self.progress();self.save();self.save('intro_completed');self.assertEqual(len(events.load(self.path)),2)
    def test_retry_idempotence(self):
        self.progress();op=self.operation();self.save(op=op);self.save(op=op)
        self.assertEqual(len(events.load(self.path)),1)
    def test_wrong_student(self):
        self.progress();r=self.row();r['student_id']='OTHER'
        with self.assertRaises(ValueError):entry.save_record(self.data,self.operation(),r,self.day)
        self.assertFalse(self.path.exists())
    def test_no_saved_progress(self):
        with self.assertRaises(ValueError):self.save()
        self.assertFalse(self.path.exists())
    def test_mapping_changed_before_save(self):
        self.progress();self.maps['python']['approval_status']='unapproved'
        with self.assertRaises(ValueError):self.save()
        self.assertFalse(self.path.exists())
    def test_progress_untouched_on_failure(self):
        self.progress();p=self.data/'curriculum_progress.csv';before=(p.read_bytes(),p.stat().st_mtime_ns)
        with patch.object(events,'atomic_write',side_effect=OSError('test failure')):
            with self.assertRaises(OSError):self.save()
        self.assertEqual(before,(p.read_bytes(),p.stat().st_mtime_ns));self.assertFalse(self.path.exists())
    def test_failed_progress_cannot_trigger_event(self):
        (self.data/'curriculum_progress.csv').write_text('broken\n')
        with self.assertRaises(ValueError):self.save()
        self.assertFalse(self.path.exists())
    def launch(self):
        a,_=self.f.launch('curriculum')
        # Existing app defaults may initially be attendance rather than progress.
        a.session_state['view_mode_group']='毎日使う：進捗登録'
        a.session_state['daily_input_mode']='進捗登録'
        a.session_state['view_mode_trial']='カリキュラム課題'
        a.run();self.ok(a);return a
    def ok(self,a):self.assertFalse(a.exception,[x.message for x in a.exception])
    def widget(self,a,kind,prefix):return next(x for x in getattr(a,kind) if str(x.key).startswith(prefix))
    def test_closed_entrance_no_io(self):
        with patch.object(entry,'context',side_effect=AssertionError('must be lazy')),patch.object(events,'load',side_effect=AssertionError('must be lazy')):
            a=self.launch();self.assertTrue(a.button(key='tech_map_update_open'))
            self.assertFalse(any(b.key=='tech_map_progress_open' for b in a.button))
        self.assertFalse(self.path.exists())
    def legacy_ui(self):
        # Preserve coverage of the retained Phase E API without restoring its daily entrance.
        from streamlit.testing.v1 import AppTest
        code = """import streamlit as st
from datetime import date
from tech_map_progress import render_entry
if 'legacy_initialized' not in st.session_state:
    st.session_state['legacy_initialized']=True
    st.session_state['tech_map_progress_operation']={'context':('DEMO001','DEMO_C01',str(date.today()))}
render_entry(st,DATA,'DEMO001','テスト生徒01（架空）','DEMO_C01',date.today())
""".replace('DATA',repr(str(self.data)))
        a=AppTest.from_string(code,default_timeout=40).run();self.ok(a);return a

    def test_full_progress_save_then_record(self):
        a=self.launch()
        a.selectbox(key='curr_state_DEMO001_DEMO_C01_DEMO_T01').set_value('完了').run()
        next(b for b in a.button if b.label=='💾 保存（カリキュラム課題）').click().run()
        self.ok(a);self.assertFalse(self.path.exists())
        a=self.legacy_ui();self.ok(a)
        self.assertTrue(any('対象：テスト生徒01' in x.value for x in a.markdown))
        self.widget(a,'selectbox','tm_progress_milestone_').set_value('experienced').run()
        self.widget(a,'multiselect','tm_progress_tasks_').set_value(['DEMO_T01']).run()
        self.assertTrue(self.widget(a,'button','tm_progress_save_').disabled)
        self.widget(a,'checkbox','tm_progress_confirm_').check().run()
        self.widget(a,'button','tm_progress_save_').click().run();self.ok(a)
        self.assertTrue(any('Pythonを「学んだ」' in x.value for x in a.success))
        self.assertEqual(events.load(self.path).iloc[0].student_id,'DEMO001')
        self.assertNotIn('experienced',self.widget(a,'selectbox','tm_progress_milestone_').options)
        self.assertFalse(any('experienced' in str(x.value) for x in a.markdown))
    def test_mapping_missing_ui(self):
        self.maps.clear();a=self.launch();a=self.legacy_ui();self.ok(a)
        self.assertTrue(any('対応が未設定' in x.value for x in a.info));self.assertFalse(self.path.exists())
        self.assertFalse(any(str(x.key).startswith('tm_progress_save_') for x in a.button))
    def test_unsaved_task_not_offered(self):
        a=self.launch();a.selectbox(key='curr_state_DEMO001_DEMO_C01_DEMO_T01').set_value('完了').run()
        a=self.legacy_ui();self.ok(a)
        self.assertTrue(any('保存済みの完了課題がありません' in x.value for x in a.info));self.assertFalse(self.path.exists())
    def test_saved_scope_filters_other_student_day_course_and_personal(self):
        self.progress()
        import pandas as pd
        p=self.data/'curriculum_progress.csv';df=pd.read_csv(p,dtype=str,keep_default_na=False)
        rows=[df.iloc[0].to_dict()]
        for change in [dict(student_id='OTHER',task_id='DEMO_T02'),dict(done_date='2000-01-01',task_id='DEMO_T02'),dict(course_id='OTHER',task_id='DEMO_T02')]:
            rows.append(dict(rows[0],**change))
        self.f.write('curriculum_progress.csv',rows)
        _,tasks=entry.context(self.data,'DEMO001','DEMO_C01',self.day)
        self.assertEqual(list(tasks),['DEMO_T01'])
    def test_close_does_not_save(self):
        self.progress();a=self.launch();a=self.legacy_ui()
        a.button(key='tm_progress_close').click().run();self.ok(a)
        self.assertFalse(any(str(x.key).startswith('tm_progress_save_') for x in a.button));self.assertFalse(self.path.exists())
    def test_multi_technology_ui(self):
        self.maps.update(mapping('scratch'));self.progress();a=self.launch()
        a=self.legacy_ui();self.ok(a)
        self.assertEqual(a.selectbox(key='tm_progress_technology').options,['Scratch','Python'])
        a.selectbox(key='tm_progress_technology').set_value('python').run();self.ok(a)
        self.assertEqual(a.session_state['tech_map_progress_operation']['technology'],'python')
    def test_student_context_mismatch_stops_before_read(self):
        class Fake:
            session_state={'tech_map_progress_operation':dict(context=('OTHER','DEMO_C01',str(self.day)))}
        with patch.object(entry,'context',side_effect=AssertionError('must not read')):
            entry.render_entry(Fake(),self.data,'DEMO001','架空','DEMO_C01',self.day)
        self.assertNotIn('tech_map_progress_operation',Fake.session_state)
