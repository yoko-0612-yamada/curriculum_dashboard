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
        self.assertIn('入門クリア',text);self.assertIn('完了',text)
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
        self.assertNotEqual(upd.pdf_path(self.out,'A'),p)
        self.assertEqual(upd.pdf_path(self.out,'A').parent,self.out)
        self.assertTrue(p.exists())
    def test_corrupt_pdf_not_current(self):
        self.run_update();p=upd.pdf_path(self.out,'A');p.write_bytes(p.read_bytes().replace(b'%PDF-',b'%BAD-',1))
        self.assertIsNone(upd.current_pdf(self.out,self.current()))
    def test_display_change_marks_stale(self):
        self.run_update();c=settings.default_config();c['technologies'][1]['display_name']='パイソン'
        settings.save(self.data/'tech_map_config/display.json',c,None)
        self.assertIsNone(upd.current_pdf(self.out,self.current()))

    def correct_day(self, day, reason='完了日を訂正'):
        return upd.correct_date_and_update(self.data,'A','python',day,reason,self.current()['signature'],status)
    def pdf_text(self):
        return PdfReader(BytesIO(upd.current_pdf(self.out,self.current()))).pages[0].extract_text()
    def test_named_pdf_collision_and_case_safety(self):
        self.run_update();a=upd.pdf_path(self.out,'A');before=(a.read_bytes(),a.stat().st_mtime_ns)
        self.run_update('B');b=upd.pdf_path(self.out,'B')
        self.assertEqual(a.name,'TECH_MAP_架空_花子.pdf');self.assertEqual(a.parent,self.out)
        self.assertIn(upd.student_key('B')[:12],b.name);self.assertNotEqual(a,b)
        self.assertEqual((a.read_bytes(),a.stat().st_mtime_ns),before)
        self.assertEqual(upd.pdf_path(self.out,'B','架空 花子'),b)
    def test_unmanaged_file_and_normalized_collision_preserved(self):
        self.out.mkdir();p=self.out/'tech_map_架空_花子.PDF';p.write_bytes(b'unmanaged')
        old=(p.read_bytes(),p.stat().st_mtime_ns);self.run_update()
        self.assertEqual((p.read_bytes(),p.stat().st_mtime_ns),old)
        self.assertIn(upd.student_key('A')[:12],upd.pdf_path(self.out,'A').name)
        (self.data/'students.csv').write_text('student_id,display_name\nA,A/B\nB,A:B\n')
        self.run_update(retry=True);self.run_update('B')
        self.assertNotEqual(upd.pdf_path(self.out,'A'),upd.pdf_path(self.out,'B'))
    def test_windows_safe_names(self):
        for name in ['CON','NUL','../A\\B:<>?*|"','A. ','Ａ','A\nB']:
            path=upd.pdf_path(self.out,'A',name)
            self.assertEqual(path.parent,self.out);self.assertTrue(path.name.startswith('TECH_MAP_'))
            self.assertFalse(any(c in path.name for c in '/\\:<>?*|"\n'))
    def test_legacy_migration_keeps_previous_bytes(self):
        self.run_update();named=upd.pdf_path(self.out,'A');legacy=upd.legacy_pdf_path(self.out,'A')
        legacy.parent.mkdir();named.rename(legacy);before=(legacy.read_bytes(),legacy.stat().st_mtime_ns)
        self.assertIsNotNone(upd.current_pdf(self.out,self.current()))
        self.run_update(retry=True)
        self.assertEqual((legacy.read_bytes(),legacy.stat().st_mtime_ns),before)
        self.assertEqual(upd.pdf_path(self.out,'A').parent,self.out);self.assertEqual(len(self.rows()),1)
    def test_old_completion_day_not_today_and_unknown_new_record(self):
        result=upd.complete_and_update(self.data,'A','python','C',date(2026,1,2),self.current()['signature'],status)
        self.assertTrue(result['pdf_updated']);self.assertEqual(self.rows().iloc[0].event_date,'2026-01-02')
        self.assertIn('完了日：2026-01-02',self.pdf_text())
        result=upd.complete_and_update(self.data,'B','python','C',None,self.current('B')['signature'],status)
        text=PdfReader(BytesIO(result['data'])).pages[0].extract_text()
        self.assertNotIn('完了日：',text);self.assertNotIn('経験日：',text)
        self.assertEqual(self.rows().iloc[1].event_date,'')
    def test_unknown_not_allowed_for_experience(self):
        for milestone in ev.EXPERIENCE_MILESTONES:
            for value in ('',None):
                with self.assertRaises(ValueError):ev.make_event('A','python',milestone,value)
    def test_date_correction_unknown_known_preserves_other_fields(self):
        self.run_update();original=self.rows().iloc[0].to_dict()
        for day in [date(2026,1,2),None,date(2026,2,3)]:
            result=self.correct_day(day);self.assertTrue(result['pdf_updated'])
            head=ev.resolve(self.rows())[original['record_id']]
            self.assertEqual(head['event_date'],str(day) if day else '')
            for k in ev.COLS:
                if k not in ['event_id','target_event_id','event_type','event_date','reason','recorded_at']:
                    self.assertEqual(head[k],original[k])
            self.assertEqual(self.rows().iloc[0].to_dict(),original)
            if day:self.assertIn('完了日：'+str(day),self.pdf_text())
            else:self.assertNotIn('完了日：',self.pdf_text())
        self.assertEqual(len(self.rows()),4)
    def test_same_day_no_correction_and_reason_required(self):
        self.run_update();before=self.rows().copy();self.correct_day(date.today(),'')
        pd.testing.assert_frame_equal(self.rows(),before)
        with self.assertRaises(ValueError):self.correct_day(date(2026,1,2),'')
        pd.testing.assert_frame_equal(self.rows(),before)
    def test_correction_pdf_failure_then_pdf_only_retry(self):
        self.run_update();p=upd.pdf_path(self.out,'A');before=(p.read_bytes(),p.stat().st_mtime_ns)
        with patch.object(upd,'generate_pdf',side_effect=ValueError('font')):result=self.correct_day(None)
        self.assertFalse(result['pdf_updated']);self.assertTrue(result['date_corrected'])
        self.assertEqual((p.read_bytes(),p.stat().st_mtime_ns),before)
        self.assertIsNone(upd.current_pdf(self.out,self.current()));rows=self.rows().copy()
        self.run_update(retry=True);pd.testing.assert_frame_equal(self.rows(),rows)
        self.assertNotIn('完了日：',self.pdf_text())
    def test_correction_save_failure_does_not_publish(self):
        self.run_update();p=upd.pdf_path(self.out,'A');before=p.read_bytes()
        with patch.object(ev,'save',side_effect=ValueError('save failure')),patch.object(upd,'publish') as publish:
            with self.assertRaises(ValueError):self.correct_day(None)
        publish.assert_not_called();self.assertEqual(p.read_bytes(),before);self.assertEqual(len(self.rows()),1)
    def test_correction_does_not_change_other_student(self):
        self.run_update('B');self.run_update();b=upd.pdf_path(self.out,'B');before=(b.read_bytes(),b.stat().st_mtime_ns)
        row=self.rows().iloc[0].to_dict();self.correct_day(None)
        self.assertEqual(self.rows().iloc[0].to_dict(),row)
        self.assertEqual((b.read_bytes(),b.stat().st_mtime_ns),before)
    def test_republish_keeps_record_dates(self):
        self.run_update();self.correct_day(date(2026,1,2));rows=self.rows().copy()
        self.run_update(retry=True);pd.testing.assert_frame_equal(self.rows(),rows)
        self.assertIn('完了日：2026-01-02',self.pdf_text())
    def test_completion_and_experience_have_separate_dates(self):
        ev.save(self.data/'tech_map_events.csv',ev.make_event('A','python','experienced','2026-01-01'),lambda r:None)
        self.run_update();self.correct_day(date(2026,2,3));text=self.pdf_text()
        self.assertIn('経験日：2026-01-01',text);self.assertIn('完了日：2026-02-03',text)
        self.correct_day(None);text=self.pdf_text()
        self.assertIn('経験日：2026-01-01',text);self.assertNotIn('完了日：',text)
    def test_permission_failure_preserves_pdf_and_explains_close(self):
        self.run_update();p=upd.pdf_path(self.out,'A');before=(p.read_bytes(),p.stat().st_mtime_ns)
        with patch.object(upd.os,'replace',side_effect=PermissionError('locked')):result=self.run_update(retry=True)
        self.assertFalse(result['pdf_updated']);self.assertIn('PDFを閉じ',result['error'])
        self.assertEqual((p.read_bytes(),p.stat().st_mtime_ns),before)
    def test_stale_date_correction_and_future_rejected(self):
        from datetime import timedelta
        self.run_update();sig=self.current()['signature'];self.correct_day(None)
        with self.assertRaises(ValueError):upd.correct_date_and_update(self.data,'A','python',date(2026,1,1),'訂正',sig,status)
        with self.assertRaises(ValueError):self.correct_day(date.today()+timedelta(days=1))
        self.assertEqual(len(self.rows()),2)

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
        self.assertTrue(any('PDFを' in x.value for x in a.success))
        self.assertTrue(any(b.proto.label == 'Wordをダウンロード' for b in a.get('download_button')))
        from .test_map_word import inspect_docx
        text, cards = inspect_docx(a.session_state['tech_map_update_generated_word'][1])
        self.assertIn('テスト生徒01', text)
        self.assertEqual(len(cards), 1)
        self.assertIn('完了', cards[0])
        self.assertEqual(a.button(key='tm_update_execute').label,'PDFを更新（上書き）')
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
        self.assertNotIn('tech_map_update_generated_word', a.session_state)
        self.assertTrue(any('PDFは更新できていません' in x.value for x in a.warning))
        self.assertEqual(a.button(key='tm_update_execute').label,'PDF更新を再試行')
        a.run();self.assertFalse(a.exception)
        self.assertEqual(a.button(key='tm_update_execute').label,'PDF更新を再試行')
        a.button(key='tm_update_execute').click().run();self.assertFalse(a.exception)
        self.assertTrue(any('PDFを' in x.value for x in a.success))
        self.assertEqual(a.button(key='tm_update_execute').label,'PDFを更新（上書き）')
        self.assertEqual(len(ev.load(self.f.data/'tech_map_events.csv')),1)
    def test_past_date_input_and_inline_correction_flow(self):
        a=self.launch();a.button(key='tech_map_update_open').click().run()
        a.selectbox(key='tm_update_technology_DEMO001_DEMO_C01').set_value('python').run()
        self.assertEqual(a.button(key='tm_update_execute').label,'完了を記録してPDFを出力')
        field=next(x for x in a.date_input if x.key.startswith('tm_update_day_'))
        self.assertEqual(field.value,date.today());field.set_value(date(2026,1,2)).run()
        a.button(key='tm_update_execute').click().run();self.assertFalse(a.exception)
        self.assertTrue(any('PDFを出力しました' in x.value for x in a.success))
        self.assertEqual(ev.load(self.f.data/'tech_map_events.csv').iloc[0].event_date,'2026-01-02')
        a.button(key='tm_update_edit_date').click().run()
        field=next(x for x in a.date_input if x.key.startswith('tm_update_day_'));field.set_value(date(2026,2,3)).run()
        self.assertEqual(a.button(key='tm_update_execute').label,'保存してPDFを更新')
        self.assertTrue(a.button(key='tm_update_execute').disabled)
        next(x for x in a.text_input if x.key.startswith('tm_update_reason_')).set_value('日付の誤記').run()
        a.button(key='tm_update_execute').click().run();self.assertFalse(a.exception)
        self.assertTrue(any('完了日を修正し' in x.value for x in a.success))
        rows=ev.load(self.f.data/'tech_map_events.csv');self.assertEqual(len(rows),2)
        self.assertEqual(rows.iloc[1].event_date,'2026-02-03')
    def test_unknown_correction_pdf_failure_retry_ui(self):
        a=self.launch();a.button(key='tech_map_update_open').click().run()
        a.selectbox(key='tm_update_technology_DEMO001_DEMO_C01').set_value('python').run()
        a.button(key='tm_update_execute').click().run()
        a.button(key='tm_update_edit_date').click().run()
        next(x for x in a.checkbox if x.key.startswith('tm_update_unknown_')).check().run()
        next(x for x in a.text_input if x.key.startswith('tm_update_reason_')).set_value('正確な日付が不明').run()
        with patch.object(upd,'generate_pdf',side_effect=ValueError('font')):
            a.button(key='tm_update_execute').click().run()
        self.assertFalse(a.exception)
        self.assertTrue(any('完了日は保存しましたが' in x.value for x in a.warning))
        self.assertEqual(a.button(key='tm_update_execute').label,'PDF更新を再試行')
        before=ev.load(self.f.data/'tech_map_events.csv');self.assertEqual(before.iloc[-1].event_date,'')
        a.button(key='tm_update_execute').click().run();self.assertFalse(a.exception)
        self.assertEqual(a.button(key='tm_update_execute').label,'PDFを更新（上書き）')
        pd.testing.assert_frame_equal(before,ev.load(self.f.data/'tech_map_events.csv'))


class CourseCompletionMapUiTests(TestCase):
    def setUp(self):
        self.f = fixture.ProgressUiTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.write('students.csv', [
            dict(student_id='002', display_name='架空生徒A', is_active='true'),
            dict(student_id='2', display_name='架空生徒B', is_active='true'),
        ])
        self.f.write('curriculum_courses.csv', [
            dict(course_id='001', genre_id='G', genre_name='架空教材',
                 course_name='前の教材', course_order=1, is_active='true'),
            dict(course_id='1', genre_id='G', genre_name='架空教材',
                 course_name='次の教材', course_order=2, is_active='true'),
        ])
        self.f.write('curriculum_tasks.csv', [
            dict(course_id=cid, task_id=tid, task_name=label, order=1, is_active='true')
            for cid, tid, label in [('001', 'T01', '前の課題'), ('1', 'T02', '次の課題')]
        ])
        self.log = self.f.data / 'progress_log.csv'
        self.events = self.f.data / 'tech_map_events.csv'
        self.output = self.f.root / 'maps'
        upd.save_output(self.f.data, str(self.output))

    def open_progress(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_file(str(self.f.app), default_timeout=40)
        app.session_state['auth_ok'] = True
        app.session_state['sidebar_student'] = '架空生徒A'
        app.run()
        self.check(app.button(key='app_nav_進捗').click().run())
        return self.check(app.sidebar.checkbox(key='override_done_lock').check().run())

    def check(self, app):
        self.assertFalse(app.exception, [error.message for error in app.exception])
        return app

    def count_completion_notices(self, app):
        return sum('コース完了を保存しました。必要に応じて' in text.value for text in app.caption)

    def count_cancel_notices(self, app):
        return sum('TECH MAPの完了記録があります' in text.value for text in app.info)

    def append_event(self, sid, course_id, milestone):
        event = ev.make_event(sid, 'python', milestone, date.today(), source_course_id=course_id)
        ev.save(self.events, event, lambda _: None)

    def finish_first(self, app):
        self.check(app.checkbox(key='mark_course_done_002_001').check().run())
        self.check(app.button(key='save_course_done_002_001').click().run())

    def test_finish_guides_once_and_explicit_update_keeps_saved_student_and_course(self):
        self.append_event('002', '001', 'experienced')
        original_events = self.events.read_bytes()
        app = self.open_progress()
        self.assertTrue(app.selectbox(key='progress_course_002').value.endswith('[001]'))
        with patch.object(upd, 'generate_pdf', side_effect=AssertionError('PDFは明示操作まで生成しない')):
            self.finish_first(app)
            self.assertTrue(app.selectbox(key='progress_course_002').value.endswith('[1]'))
            self.assertEqual(self.count_completion_notices(app), 1)
            self.assertTrue(any('MAP更新の対象：架空生徒A' in item.value and '[001]' in item.value for item in app.caption))
            self.check(app.run())
            self.assertEqual(self.count_completion_notices(app), 0)
            self.check(app.button(key='tech_map_update_open').click().run())
            self.assertEqual(app.session_state['tech_map_update_context'], ('002', '001', str(date.today())))
            self.check(app.selectbox(key='tm_update_technology_002_001').set_value('python').run())
            self.assertTrue(any('対象教材：前の教材' in item.value for item in app.caption))
            self.assertEqual(self.events.read_bytes(), original_events)
            self.assertFalse(self.output.exists())

        milestone = next(item for item in app.radio if item.label == 'MAPに残す内容')
        self.check(milestone.set_value('experienced').run())
        self.assertEqual(app.button(key='tm_update_execute').label, 'PDFを更新（上書き）')
        self.check(app.button(key='tm_update_execute').click().run())
        self.assertEqual(self.events.read_bytes(), original_events)
        pdf_path = upd.pdf_path(self.output, '002', '架空生徒A')
        original_pdf = pdf_path.read_bytes()
        original_log = self.log.read_bytes()
        with patch.object(upd, 'generate_pdf', side_effect=ValueError('合成PDF失敗')):
            self.check(app.button(key='tm_update_execute').click().run())
        self.assertEqual(pdf_path.read_bytes(), original_pdf)
        self.assertEqual(self.log.read_bytes(), original_log)
        self.assertEqual(self.events.read_bytes(), original_events)
        self.assertTrue(any('PDFは更新できていません' in item.value for item in app.warning))
        saved = pd.read_csv(self.log, dtype=str)
        self.assertEqual(saved[['student_id', 'course_id', 'note']].values.tolist(), [['002', '001', 'course_done']])
        self.check(app.button(key='tm_update_close').click().run())
        self.check(app.selectbox(key='progress_course_002').select('架空教材｜前の教材  [001]').run())
        self.assertNotIn('save_course_done_002_001', {button.key for button in app.button})
        self.assertEqual(self.count_completion_notices(app), 0)
        self.check(app.selectbox(key='sidebar_student').set_value('架空生徒B').run())
        self.check(app.button(key='tech_map_update_open').click().run())
        self.assertEqual(app.session_state['tech_map_update_context'][:2], ('2', '001'))

    def test_task_skip_and_course_save_failure_show_no_new_completion_reminder(self):
        app = self.open_progress()
        self.check(app.selectbox(key='curr_state_002_001_T01').set_value('完了').run())
        task_save = next(button for button in app.button if button.label == '💾 保存（カリキュラム課題）')
        self.check(task_save.click().run())
        self.assertEqual(self.count_completion_notices(app), 0)
        self.check(app.selectbox(key='progress_course_002').select('架空教材｜前の教材  [001]').run())
        self.check(app.checkbox(key='mark_course_done_002_001').check().run())
        original_replace = Path.replace

        def reject_log_replace(path, target):
            if Path(target).resolve() == self.log.resolve():
                raise OSError('合成保存失敗')
            return original_replace(path, target)

        before = self.log.read_bytes()
        with patch.object(Path, 'replace', reject_log_replace):
            app.button(key='save_course_done_002_001').click().run()
        self.assertTrue(any('合成保存失敗' in error.message for error in app.exception))
        self.assertEqual(self.log.read_bytes(), before)
        self.assertEqual(self.count_completion_notices(app), 0)
        self.assertNotIn('tech_map_saved_course_context', app.session_state)
        self.check(app.run())
        self.check(app.checkbox(key='mark_course_done_002_001').uncheck().run())
        self.check(app.checkbox(key='mark_course_skip_002_001').check().run())
        self.check(app.button(key='save_course_skip_002_001').click().run())
        self.assertEqual(self.count_completion_notices(app), 0)
        self.assertFalse(self.events.exists())
        self.assertFalse(self.output.exists())

    def test_progress_cancel_notifies_only_for_exact_linked_completion(self):
        self.append_event('002', '001', 'experienced')
        self.append_event('2', '001', ev.COMPLETION)
        app = self.open_progress()
        self.finish_first(app)
        self.check(app.selectbox(key='progress_course_002').select('架空教材｜前の教材  [001]').run())
        self.check(app.checkbox(key='confirm_cancel_course_done_here_002_001').check().run())
        self.check(app.button(key='cancel_course_done_here_002_001').click().run())
        self.assertEqual(self.count_cancel_notices(app), 0)
        self.assertNotIn('tech_map_saved_course_context', app.session_state)

        self.append_event('002', '001', ev.COMPLETION)
        original_events = self.events.read_bytes()
        self.finish_first(app)
        self.check(app.selectbox(key='progress_course_002').select('架空教材｜前の教材  [001]').run())
        self.check(app.checkbox(key='confirm_cancel_course_done_here_002_001').check().run())
        self.check(app.button(key='cancel_course_done_here_002_001').click().run())
        self.assertEqual(self.count_cancel_notices(app), 1)
        self.assertEqual(self.count_completion_notices(app), 0)
        self.assertEqual(self.events.read_bytes(), original_events)
        self.assertTrue(pd.read_csv(self.log).empty)
        self.check(app.run())
        self.assertEqual(self.count_cancel_notices(app), 0)

    def test_management_cancel_shows_review_instead_of_removing_map_entry(self):
        self.append_event('002', '001', ev.COMPLETION)
        original_events = self.events.read_bytes()
        app = self.open_progress()
        self.finish_first(app)
        self.check(app.sidebar.radio(key='page_widget').set_value('管理（入力）').run())
        self.check(app.selectbox(key='admin_section_selector').set_value('📘 カリキュラム管理').run())
        self.check(app.checkbox(key='override_done_lock_admin').check().run())
        self.check(app.checkbox(key='confirm_cancel_course_done').check().run())
        self.check(app.button(key='cancel_course_done_btn').click().run())
        self.assertEqual(self.count_cancel_notices(app), 1)
        self.assertTrue(any('生徒ID 002' in item.value for item in app.info))
        self.assertEqual(self.events.read_bytes(), original_events)
        self.assertTrue(pd.read_csv(self.log).empty)
        self.check(app.run())
        self.assertEqual(self.count_cancel_notices(app), 0)
