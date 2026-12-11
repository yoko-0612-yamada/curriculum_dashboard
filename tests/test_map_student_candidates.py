"""Both MAPs obey the existing management sidebar; synthetic files only."""
from datetime import date
from unittest import TestCase
import pandas as pd
import certification_map as certification
import certification_results
import tech_map as tech
import tech_map_events as events
from tech_map_update import save_output
from . import support
from . import test_tech_map as fixture


MAPS = (
    ('🧭 TECH MAP確認', 'tech_map_student'),
    ('🏅 検定MAP', 'certification_student'),
)


class CandidateTests(TestCase):
    def setUp(self):
        self.fixture=support.RegressionCase();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.status=self.fixture.ns['student_status_display']
        self.master=pd.DataFrame([
            dict(student_id='A',display_name='同名（架空）',is_active='true'),
            dict(student_id='B',display_name='同名（架空）',is_active='false'),
        ])
        self.history=pd.DataFrame([dict(student_id=sid,grade='3') for sid in ('B','UNKNOWN')])

    def test_shared_filter_runs_after_history_and_uses_ids(self):
        sources=dict(students=tech.Source('ok',self.master),history=tech.Source('ok',self.history))
        before=self.master.copy(deep=True);history=self.history.copy(deep=True)
        options=tech.student_options(sources,self.status,date.today(),excluded_student_ids={'B'})
        cert_options=certification.options((sources['students'],sources['history'],self.history),
                                           self.status,excluded_student_ids={'B'})
        self.assertEqual(set(options),{'A','UNKNOWN'})
        self.assertEqual(cert_options,options)
        self.assertIn('マスタ未登録',options['UNKNOWN']['state'])
        pd.testing.assert_frame_equal(self.master,before);pd.testing.assert_frame_equal(self.history,history)

    def test_unfiltered_options_still_include_retired_and_history_only(self):
        options=tech.student_options(dict(students=tech.Source('ok',self.master),
                                          history=tech.Source('ok',self.history)),self.status,date.today())
        self.assertEqual(set(options),{'A','B','UNKNOWN'})
        self.assertEqual(options['B']['state'],'退会')


class MapCandidateUiTests(TestCase):
    def setUp(self):
        self.fixture=fixture.TechMapUiTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.f=self.fixture.f;self.data=self.f.data
        self.active=dict(student_id='A',display_name='在籍架空',is_active='true')
        self.retired=dict(student_id='B',display_name='退会架空',is_active='false')
        self.f.write('students.csv',[self.active,self.retired])
        self.f.write('kentei_results.csv',[
            dict(student_id=sid,grade='3',result='合格',pass_date='2026-01-01') for sid in ('A','B')])
        for sid in ('A','B'):
            events.save(self.data/'tech_map_events.csv',events.make_event(sid,'python',events.COMPLETION,'2026-01-01'),lambda row:None)
        save_output(self.data,str(self.f.root/'pdfs'))

    def ok(self,a):
        self.assertFalse(a.exception,[x.message for x in a.exception])

    def toggle(self,a,on):
        a.checkbox(key='admin_include_inactive').set_value(on).run();self.ok(a)

    def snapshot(self):
        return {str(p.relative_to(self.data)):(p.read_bytes(),p.stat().st_mtime_ns)
                for p in self.data.rglob('*') if p.is_file()}

    def retired_selected(self,section,key):
        a=self.fixture.launch(section);self.toggle(a,True)
        a.selectbox(key=key).set_value('B').run();self.ok(a)
        return a

    def test_off_on_and_same_setting_after_switching_maps(self):
        before=self.snapshot()
        for section,key in MAPS:
            with self.subTest(map=section):
                a=self.fixture.launch(section)
                self.assertFalse(a.checkbox(key='admin_include_inactive').value)
                self.assertEqual(len(a.selectbox(key=key).options),1)
                self.toggle(a,True)
                self.assertEqual(len(a.selectbox(key=key).options),2)
                a.selectbox(key=key).set_value('B').run();self.ok(a)
                other_section,other_key=next(m for m in MAPS if m[0]!=section)
                a.selectbox(key='admin_section_selector').set_value(other_section).run();self.ok(a)
                self.assertTrue(a.checkbox(key='admin_include_inactive').value)
                self.assertEqual(len(a.selectbox(key=other_key).options),2)
                self.toggle(a,False)
                self.assertEqual(len(a.selectbox(key=other_key).options),1)
                self.assertFalse(any('退会架空' in option for option in a.selectbox(key=other_key).options))
                checkboxes=[c for c in a.checkbox if c.label=='生徒候補に退会済みも含める']
                self.assertEqual(len(checkboxes),1)
        self.assertEqual(before,self.snapshot())

    def test_existing_management_flag_rule_is_unchanged(self):
        rows=[dict(student_id='S'+str(i),display_name='架空'+str(i),is_active=flag)
              for i,flag in enumerate(['true','1','yes','','false','0','no'])]
        self.f.write('students.csv',rows)
        # Keep the histories attached to master IDs: absent-master access is separate.
        self.f.write('kentei_results.csv',[])
        (self.data/'tech_map_events.csv').unlink()
        for section,key in MAPS:
            with self.subTest(map=section):
                a=self.fixture.launch(section)
                self.assertEqual(len(a.selectbox(key=key).options),4)
                self.toggle(a,True);self.assertEqual(len(a.selectbox(key=key).options),7)

    def test_current_active_selection_survives_toggle(self):
        self.f.write('students.csv',[self.active,self.retired,dict(student_id='C',display_name='在籍架空2',is_active='true')])
        for section,key in MAPS:
            with self.subTest(map=section):
                a=self.fixture.launch(section);a.selectbox(key=key).set_value('C').run()
                self.toggle(a,True);self.assertEqual(a.selectbox(key=key).value,'C')
                self.toggle(a,False);self.assertEqual(a.selectbox(key=key).value,'C')

    def test_retired_draft_is_discarded_not_transferred(self):
        before=self.snapshot()
        for section,key in MAPS:
            with self.subTest(map=section):
                a=self.retired_selected(section,key)
                if key=='tech_map_student':
                    a.selectbox(key='tm_new_milestone_B_scratch').set_value('experienced').run()
                    a.button(key='tm_new').click().run();self.ok(a)
                    draft_key='tech_map_event_operation'
                    next(t for t in a.text_area if str(t.key).startswith('tm_note_')).set_value('退会生徒の未保存メモ').run()
                else:
                    draft_key='certification_draft'
                    next(c for c in a.checkbox if str(c.key).startswith('cert_unknown_')).check().run()
                token=a.session_state[draft_key]['token']
                self.toggle(a,False)
                self.assertEqual(a.selectbox(key=key).value,'A')
                if key=='tech_map_student':self.assertNotIn(draft_key,a.session_state)
                else:
                    self.assertNotEqual(a.session_state[draft_key]['token'],token)
                    self.assertEqual(a.session_state[draft_key]['scope'][0],'A')
                    self.assertFalse(next(c for c in a.checkbox if str(c.key).startswith('cert_unknown_')).value)
                self.toggle(a,True);a.selectbox(key=key).set_value('B').run();self.ok(a)
                if key=='tech_map_student':self.assertNotIn(draft_key,a.session_state)
                else:self.assertNotEqual(a.session_state[draft_key]['token'],token)
        self.assertEqual(before,self.snapshot())

    def test_all_retired_can_toggle_through_zero_candidates(self):
        self.f.write('students.csv',[dict(self.active,is_active='false'),self.retired])
        for section,key in MAPS:
            with self.subTest(map=section):
                a=self.fixture.launch(section)
                self.assertFalse(any(s.key==key for s in a.selectbox))
                self.assertFalse(a.get('download_button'))
                self.assertTrue(any('条件に合う生徒がいません' in i.value for i in a.info))
                self.toggle(a,True);self.assertEqual(len(a.selectbox(key=key).options),2)
                if key=='tech_map_student':
                    a.button(key='tm_review_confirm').click().run();self.ok(a)
                    self.assertIn('tech_map_confirmed_review',a.session_state)
                self.toggle(a,False);self.assertNotIn(key,a.session_state)
                for state in ('tech_map_confirmed_review','tech_map_generated_pdf',
                              'tech_map_event_operation','certification_draft'):
                    self.assertNotIn(state,a.session_state)
                self.assertFalse(a.get('download_button'))
                self.toggle(a,True);self.assertEqual(len(a.selectbox(key=key).options),2)

    def test_tech_review_and_pdf_cleared_when_selected_student_excluded(self):
        a=self.retired_selected(*MAPS[0]);before=self.snapshot()
        a.button(key='tm_review_confirm').click().run();self.ok(a)
        sig=a.session_state['tech_map_confirmed_review']['signature']
        a.checkbox(key='tm_pdf_ack_'+sig).check().run()
        a.button(key='tm_pdf_generate').click().run();self.ok(a)
        self.assertTrue(a.get('download_button'))
        self.toggle(a,False)
        self.assertNotIn('tech_map_confirmed_review',a.session_state)
        self.assertNotIn('tech_map_generated_pdf',a.session_state)
        self.assertFalse(a.get('download_button'))
        self.assertFalse(any(b.key=='tm_pdf_generate' for b in a.button))
        self.toggle(a,True);a.selectbox(key='tech_map_student').set_value('B').run();self.ok(a)
        self.assertNotIn('tech_map_confirmed_review',a.session_state)
        self.assertEqual(before,self.snapshot())

    def test_certification_download_changes_target_without_touching_pdf(self):
        a=self.retired_selected(*MAPS[1]);before=self.snapshot()
        a.button(key='cert_publish').click().run();self.ok(a)
        self.assertTrue(a.get('download_button'))
        pdf=next((self.f.root/'pdfs'/'CERTIFICATION_MAP').glob('*.pdf'))
        pdf_before=(pdf.read_bytes(),pdf.stat().st_mtime_ns)
        self.toggle(a,False)
        self.assertEqual(a.selectbox(key='certification_student').value,'A')
        self.assertFalse(a.get('download_button'))
        self.assertFalse(any('退会架空 さんの合格記録' in m.value for m in a.markdown))
        self.toggle(a,True);a.selectbox(key='certification_student').set_value('B').run();self.ok(a)
        self.assertTrue(a.get('download_button'))
        self.assertEqual(pdf_before,(pdf.read_bytes(),pdf.stat().st_mtime_ns))
        self.assertEqual(before,self.snapshot())

    def test_history_only_student_remains_reviewable_not_misclassified_retired(self):
        self.f.write('students.csv',[self.active,self.retired,
                                    dict(student_id='UNKNOWN',display_name='履歴のみ架空',is_active='true')])
        events.save(self.data/'tech_map_events.csv',events.make_event('UNKNOWN','python',events.COMPLETION,None),lambda row:None)
        certification_results.save(self.data,certification_results.make_record('UNKNOWN','pken_3',None))
        self.f.write('students.csv',[self.active,self.retired])
        for section,key in MAPS:
            with self.subTest(map=section):
                a=self.fixture.launch(section);a.selectbox(key=key).set_value('UNKNOWN').run();self.ok(a)
                self.assertTrue(any('マスタ未登録' in label for label in a.selectbox(key=key).options))
                self.assertFalse(any(b.key=='cert_publish' for b in a.button))
                if key=='tech_map_student':
                    a.button(key='tm_review_confirm').click().run();self.ok(a)
                    self.assertEqual(a.session_state['tech_map_confirmed_review']['readiness'],'BLOCKED')
