"""Phase C: synthetic evidence and isolated UI, never production data."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import pandas as pd
import tech_map_events as ev
import tech_map_settings as cfg
import tech_map_review as review
from . import test_tech_map as fixture

class ReviewTests(TestCase):
    def setUp(self):
        self.config=cfg.default_config()
        self.student=dict(name='架空生徒',state='在籍',warning='',master_known=True)
        self.rows=[]
    def add(self,milestone='experienced',**kw):
        row=ev.make_event('A','python',milestone,'2026-01-01',criteria_version='python_criteria_draft_v1',**kw)
        self.rows.append(row);return row
    def result(self):
        return review.build_review('A',self.student,self.config,pd.DataFrame(self.rows,columns=ev.COLS))
    def python(self):return next(r for r in self.result()['items'] if r['technology_id']=='python')
    def test_experienced(self):self.add();self.assertEqual(self.python()['display_status'],'学んだ')
    def test_intro_only(self):self.add('intro_completed');self.assertEqual(self.python()['display_status'],'入門クリア');self.assertEqual(len(self.rows),1)
    def test_priority(self):self.add();self.add('intro_completed');self.assertEqual(self.python()['current_milestone'],'intro_completed')
    def test_invalidation_fallback(self):
        self.add();r=self.add('intro_completed');self.rows.append(ev.make_event('A','python','intro_completed','2026-01-01',source=r,event_type='invalidation',reason='誤登録'))
        self.assertEqual(self.python()['display_status'],'学んだ')
    def test_no_record_not_unexperienced(self):
        r=self.python();self.assertEqual(r['record_status'],'no_explicit_record');self.assertEqual(r['display_status'],'明示記録なし');self.assertEqual(self.result()['readiness'],'REVIEW')
    def test_hidden_retains_events(self):
        self.add();before=deepcopy(self.rows);self.config['technologies'][1]['include']=False
        r=self.result();self.assertFalse(any(x['technology_id']=='python' for x in r['items']));self.assertEqual(r['hidden_items'][0]['display_status'],'学んだ');self.assertEqual(self.rows,before)
    def test_unknown_technology_blocks(self):self.add()['technology_id']='unknown';self.assertEqual(self.result()['readiness'],'BLOCKED')
    def test_broken_chain_blocks(self):
        r=self.add();self.rows.append(ev.make_event('A','python','experienced','2026-01-01',source=r,event_type='correction',reason='訂正'));self.rows[-1]['target_event_id']='missing';self.assertEqual(self.result()['readiness'],'BLOCKED')
    def test_missing_master_blocks(self):self.student=None;self.assertIn('student_unknown',self.result()['blocking_errors'])
    def test_draft_warning_not_invalid(self):self.add();r=self.python();self.assertIn('criteria_unapproved',r['warning_codes']);self.assertEqual(r['record_status'],'explicit_record')
    def test_mapping_warning_not_invalid(self):self.add();self.assertIn('mapping_unset',self.python()['warning_codes']);self.assertEqual(self.python()['display_status'],'学んだ')
    def test_retired(self):self.student['state']='退会';self.assertIn('retired_student',self.result()['warning_codes'])
    def test_future_student(self):self.student['state']='入会前';self.assertIn('student_needs_review',self.result()['warning_codes'])
    def test_label_change(self):
        self.add()
        with patch.dict(ev.MILESTONE_LABELS,experienced='体験した'):
            self.assertEqual(self.python()['display_status'],'体験した');self.assertEqual(self.python()['current_milestone'],'experienced')
    def test_signature_stable(self):self.add();self.assertEqual(self.result()['signature'],self.result()['signature'])
    def test_signature_event_change(self):
        r=self.add();old=self.result()['signature'];self.rows.append(ev.make_event('A','python','experienced','2026-01-02',source=r,event_type='correction',reason='訂正'));self.assertNotEqual(old,self.result()['signature'])
    def test_signature_display_change(self):
        self.add();old=self.result()['signature'];self.config['technologies'][1]['display_name']='パイソン';self.assertNotEqual(old,self.result()['signature'])
    def test_signature_other_student_unchanged(self):
        self.add();old=self.result()['signature'];self.rows.append(ev.make_event('B','python','experienced','2026-01-01'));self.assertEqual(old,self.result()['signature'])
    def test_signature_student_name(self):
        old=self.result()['signature'];self.student['name']='別表示';self.assertNotEqual(old,self.result()['signature'])
    def test_ready_only_approved_complete(self):
        self.add(mapping_version='approved_v1')
        for item in self.config['technologies']:item['include']=item['technology_id']=='python'
        criteria=deepcopy(review.CRITERIA);criteria['python']['approval_status']='approved'
        with patch.object(review,'CRITERIA',criteria):self.assertEqual(self.result()['readiness'],'READY')
    def test_inactive_source_warning(self):
        self.add(source_course_id='C');courses=pd.DataFrame([dict(course_id='C',is_active='false')])
        r=review.build_review('A',self.student,self.config,pd.DataFrame(self.rows),courses)
        self.assertIn('inactive_source',r['warning_codes'])
    def test_load_failures_and_missing_readonly(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            def status(df,today):return pd.DataFrame({'状態':['在籍']*len(df),'状態確認':['']*len(df)},index=df.index)
            (root/'students.csv').write_text('student_id,display_name\nA,架空\n')
            r=review.load_review(root,'A',status);self.assertEqual(r['readiness'],'REVIEW');self.assertFalse((root/'tech_map_events.csv').exists())
            (root/'tech_map_events.csv').write_text('bad\n');self.assertIn('events_failed',review.load_review(root,'A',status)['blocking_errors'])
            (root/'tech_map_config').mkdir();(root/'tech_map_config/display.json').write_text('{bad')
            self.assertIn('config_failed',review.load_review(root,'A',status)['blocking_errors'])

class ReviewUiTests(TestCase):
    def setUp(self):
        self.f=fixture.TechMapUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
    def test_explicit_confirm_and_student_change(self):
        self.f.f.write('students.csv',[dict(student_id=s,display_name=s,is_active='true') for s in ['DEMO001','OTHER']])
        a=self.f.launch();self.assertNotIn('tech_map_confirmed_review',a.session_state)
        a.button(key='tm_review_confirm').click().run();self.assertFalse(a.exception);self.assertEqual(a.session_state['tech_map_confirmed_review']['student_id'],'DEMO001')
        a.selectbox(key='tech_map_student').set_value('OTHER').run();self.assertNotIn('tech_map_confirmed_review',a.session_state)
    def test_setting_change_invalidates(self):
        a=self.f.launch();a.button(key='tm_review_confirm').click().run()
        c=cfg.default_config();c['technologies'][0]['display_name']='スクラッチ'
        cfg.save(self.f.f.data/'tech_map_config/display.json',c,None)
        a.run();self.assertFalse(a.exception);self.assertNotIn('tech_map_confirmed_review',a.session_state)
        a.button(key='tm_review_confirm').click().run();self.assertEqual(a.session_state['tech_map_confirmed_review']['items'][0]['technology_display_name'],'スクラッチ')
    def test_event_change_invalidates(self):
        a=self.f.launch();a.button(key='tm_review_confirm').click().run()
        r=ev.make_event('DEMO001','python','experienced','2026-01-01')
        ev.save(self.f.f.data/'tech_map_events.csv',r,lambda r:None)
        a.run();self.assertNotIn('tech_map_confirmed_review',a.session_state)
    def test_event_only_student_and_no_pdf(self):
        ev.save(self.f.f.data/'tech_map_events.csv',ev.make_event('HISTORY','python','experienced','2026-01-01'),lambda r:None)
        a=self.f.launch();a.selectbox(key='tech_map_student').set_value('HISTORY').run();a.button(key='tm_review_confirm').click().run()
        self.assertFalse(a.exception);self.assertEqual(a.session_state['tech_map_confirmed_review']['readiness'],'BLOCKED')
        self.assertFalse(any('PDF作成' in b.label for b in a.button))
    def test_no_selected_confirmation_disabled(self):
        from streamlit.testing.v1 import AppTest
        a=AppTest.from_string("import streamlit as st\nfrom tech_map_review import render\nrender(st,'.','',None)").run()
        self.assertTrue(a.button(key='tm_review_confirm').disabled)
