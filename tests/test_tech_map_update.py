"""Synthetic-only individual publication tests, including failure and stale-PDF protection."""
from copy import deepcopy
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import pandas as pd
from pypdf import PdfReader
import tech_map_events as ev
import tech_map_update as upd
import tech_map_review as review
import tech_map_settings as settings
from tech_map_pdf import prepare_pdf, generate_pdf


def status(df, day):
    return pd.DataFrame({'状態':['在籍']*len(df), '状態確認':['']*len(df)},index=df.index)


class UpdateTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.data=self.root/'data';self.data.mkdir()
        self.out=self.root/'output'
        (self.data/'students.csv').write_text('student_id,display_name\nA,架空 花子\nB,架空 花子\n',encoding='utf-8')
        (self.data/'curriculum_courses.csv').write_text('course_id,course_name,is_active\nC,架空教材,true\n',encoding='utf-8')
        upd.save_output(self.data,str(self.out))
    def current(self,sid='A'):return review.load_review(self.data,sid,status)
    def run_update(self,sid='A',tech='python',retry=False):
        return upd.complete_and_update(self.data,sid,tech,'C',date.today(),self.current(sid)['signature'],status,retry_only=retry)
    def rows(self):return ev.load(self.data/'tech_map_events.csv')
    def test_initial_and_add_technology_only_changes_A(self):
        self.assertTrue(self.run_update('B')['pdf_updated'])
        b=upd.pdf_path(self.out,'B');before=(b.read_bytes(),b.stat().st_mtime_ns)
        self.assertTrue(self.run_update()['pdf_updated']);self.assertTrue(self.run_update(tech='scratch')['pdf_updated'])
        self.assertEqual((b.read_bytes(),b.stat().st_mtime_ns),before)
        self.assertNotEqual(upd.pdf_path(self.out,'A'),b)
        self.assertEqual(self.rows().groupby('student_id').size().to_dict(),{'A':2,'B':1})
    def test_same_stamp_does_not_duplicate(self):
        self.run_update();before=self.rows().copy();self.run_update(retry=True);self.run_update()
        pd.testing.assert_frame_equal(before,self.rows())
    def test_failure_keeps_old_pdf_and_record_retry_only(self):
        self.run_update();p=upd.pdf_path(self.out,'A');before=(p.read_bytes(),p.stat().st_mtime_ns)
        with patch.object(upd,'generate_pdf',side_effect=ValueError('font')):
            result=self.run_update(tech='scratch')
        self.assertTrue(result['record_saved']);self.assertFalse(result['pdf_updated'])
        self.assertEqual((p.read_bytes(),p.stat().st_mtime_ns),before);self.assertEqual(len(self.rows()),2)
        self.assertIsNone(upd.current_pdf(self.out,self.current()))
        self.assertTrue(self.run_update(tech='scratch',retry=True)['pdf_updated']);self.assertEqual(len(self.rows()),2)
    def test_write_failure_preserves_previous(self):
        self.run_update();p=upd.pdf_path(self.out,'A');before=p.read_bytes()
        with patch.object(upd.os,'replace',side_effect=OSError('locked')):
            result=self.run_update(retry=True)
        self.assertFalse(result['pdf_updated']);self.assertEqual(p.read_bytes(),before)
        self.assertFalse(list(p.parent.glob('*.tmp')))
    def test_event_failure_no_pdf(self):
        with patch.object(ev,'save',side_effect=ValueError('write failed')),patch.object(upd,'generate_pdf') as generate:
            with self.assertRaises(ValueError):self.run_update()
        generate.assert_not_called();self.assertFalse(upd.pdf_path(self.out,'A').exists())
    def test_legacy_records_not_converted_and_displayed_separately(self):
        for m in ev.EXPERIENCE_MILESTONES:
            ev.save(self.data/'tech_map_events.csv',ev.make_event('A','python',m,date.today()),lambda row:None)
        before=self.rows().copy();result=self.run_update();pd.testing.assert_frame_equal(self.rows().iloc[:2],before)
        text=''.join(p.extract_text() for p in PdfReader(BytesIO(result['data'])).pages)
        self.assertIn('入門クリア',text);self.assertIn('完了（一区切り）',text)
        for hidden in ['learning_completed','intro_completed','experienced','REVIEW','これから']:self.assertNotIn(hidden,text)
    def test_correction_and_invalidation_stale_pdf(self):
        self.run_update();row=self.rows().iloc[0].to_dict()
        corrected=ev.make_event('A','python',ev.COMPLETION,date.today(),source=row,event_type='correction',note='訂正',reason='誤記',source_course_id='C')
        ev.save(self.data/'tech_map_events.csv',corrected,lambda row:None)
        self.assertIsNone(upd.current_pdf(self.out,self.current()));self.run_update(retry=True)
        ev.save(self.data/'tech_map_events.csv',ev.make_event('A','python',ev.COMPLETION,date.today(),source=corrected,event_type='invalidation',reason='誤登録'),lambda row:None)
        self.assertIsNone(upd.current_pdf(self.out,self.current()))
        with self.assertRaises(ValueError):self.run_update(retry=True)
    def test_generation_race_does_not_replace(self):
        self.run_update();p=upd.pdf_path(self.out,'A');before=p.read_bytes()
        original=upd.generate_pdf
        def race(doc):
            data=original(doc)
            ev.save(self.data/'tech_map_events.csv',ev.make_event('A','scratch',ev.COMPLETION,date.today()),lambda row:None)
            return data
        with patch.object(upd,'generate_pdf',side_effect=race):result=self.run_update(retry=True)
        self.assertFalse(result['pdf_updated']);self.assertEqual(p.read_bytes(),before)
    def test_changed_selection_or_signature_rejected(self):
        with self.assertRaises(ValueError):upd.complete_and_update(self.data,'B','python','C',date.today(),self.current()['signature'],status)
        self.assertTrue(self.rows().empty)
    def test_broken_events_stop(self):
        (self.data/'tech_map_events.csv').write_text('broken\n')
        with self.assertRaises(ValueError):self.run_update()
        self.assertFalse(self.out.exists())
    def test_hidden_technology_rejected(self):
        c=settings.default_config();c['technologies'][1]['include']=False
        settings.save(self.data/'tech_map_config/display.json',c,None)
        with self.assertRaises(ValueError):self.run_update()
        self.assertTrue(self.rows().empty)
    def test_unknown_student_and_course_rejected(self):
        with self.assertRaises(ValueError):self.run_update('unknown')
        with self.assertRaises(ValueError):upd.complete_and_update(self.data,'A','python','missing',date.today(),self.current()['signature'],status)
        self.assertTrue(self.rows().empty)
    def test_output_missing_does_not_create_or_save_record(self):
        upd.config_path(self.data).unlink()
        with self.assertRaises(ValueError):self.run_update()
        self.assertFalse(self.out.exists());self.assertTrue(self.rows().empty)
    def test_invalid_config_stops(self):
        upd.config_path(self.data).write_text('{bad')
        with self.assertRaises(ValueError):self.run_update()
    def test_student_folder_path_safe(self):
        for sid in ['../B','CON','A/B','A\\B']:
            p=upd.pdf_path(self.out,sid);self.assertEqual(p.parent.parent,self.out);self.assertEqual(len(p.parent.name),64)
    def test_rename_keeps_same_destination(self):
        self.run_update();p=upd.pdf_path(self.out,'A')
        (self.data/'students.csv').write_text('student_id,display_name\nA,新しい架空名\nB,架空 花子\n')
        self.assertIsNone(upd.current_pdf(self.out,self.current()));self.run_update(retry=True)
        self.assertEqual(upd.pdf_path(self.out,'A'),p)
    def test_corrupt_pdf_not_current(self):
        self.run_update();p=upd.pdf_path(self.out,'A');p.write_bytes(p.read_bytes().replace(b'%PDF-',b'%BAD-',1))
        self.assertIsNone(upd.current_pdf(self.out,self.current()))
    def test_display_change_marks_stale(self):
        self.run_update();c=settings.default_config();c['technologies'][1]['display_name']='パイソン'
        settings.save(self.data/'tech_map_config/display.json',c,None)
        self.assertIsNone(upd.current_pdf(self.out,self.current()))

from . import test_progress_ui as fixture
import tech_map_update_ui as ui

class UpdateUiTests(TestCase):
    def setUp(self):
        self.f=fixture.ProgressUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        upd.save_output(self.f.data,str(self.f.root/'maps'))
    def launch(self):
        a,_=self.f.launch('curriculum')
        a.session_state['view_mode_group']='毎日使う：進捗登録'
        a.session_state['daily_input_mode']='進捗登録';a.session_state['view_mode_trial']='カリキュラム課題'
        a.run();self.assertFalse(a.exception);return a
    def test_closed_no_pdf_work(self):
        with patch.object(upd,'generate_pdf',side_effect=AssertionError('must stay lazy')),patch.object(ui,'load_output',side_effect=AssertionError('must stay lazy')):
            a=self.launch();self.assertTrue(a.button(key='tech_map_update_open'))
    def test_one_button_update_then_pdf_only_retry(self):
        a=self.launch();a.button(key='tech_map_update_open').click().run();self.assertFalse(a.exception)
        a.selectbox(key='tm_update_technology_DEMO001_DEMO_C01').set_value('python').run()
        self.assertTrue(any('テスト生徒01' in x.value and 'Python' in x.value for x in a.markdown))
        a.button(key='tm_update_execute').click().run();self.assertFalse(a.exception)
        self.assertTrue(any('MAPを更新しました' in x.value for x in a.success))
        self.assertEqual(a.button(key='tm_update_execute').label,'MAPを更新')
        self.assertEqual(len(ev.load(self.f.data/'tech_map_events.csv')),1)
        a.button(key='tm_update_execute').click().run();self.assertFalse(a.exception)
        self.assertEqual(len(ev.load(self.f.data/'tech_map_events.csv')),1)
    def test_student_context_change_closes_input(self):
        a=self.launch();a.button(key='tech_map_update_open').click().run()
        a.session_state['tech_map_update_context']=('OTHER','DEMO_C01',str(date.today()))
        a.run();self.assertFalse(a.exception);self.assertNotIn('tech_map_update_context',a.session_state)
    def test_pdf_failure_message_and_retry(self):
        a=self.launch();a.button(key='tech_map_update_open').click().run()
        a.selectbox(key='tm_update_technology_DEMO001_DEMO_C01').set_value('python').run()
        with patch.object(upd,'generate_pdf',side_effect=ValueError('test font failure')):
            a.button(key='tm_update_execute').click().run()
        self.assertTrue(any('PDFは更新できていません' in x.value for x in a.warning))
        self.assertEqual(a.button(key='tm_update_execute').label,'MAP更新を再試行')
        a.run();self.assertFalse(a.exception)
        self.assertEqual(a.button(key='tm_update_execute').label,'MAP更新を再試行')
        a.button(key='tm_update_execute').click().run();self.assertFalse(a.exception)
        self.assertTrue(any('MAPを更新しました' in x.value for x in a.success))
        self.assertEqual(a.button(key='tm_update_execute').label,'MAPを更新')
        self.assertEqual(len(ev.load(self.f.data/'tech_map_events.csv')),1)
