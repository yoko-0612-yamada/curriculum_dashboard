"""Two existing milestones in the individual entrance; synthetic records and output only."""
from datetime import date
from pathlib import Path
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
import pandas as pd
from pypdf import PdfReader
from streamlit.testing.v1 import AppTest
import tech_map_events as events
import tech_map_update as update
from tech_map_criteria import CRITERIA
from . import test_tech_map_update as fixture


class ChoiceServiceTests(TestCase):
    def setUp(self):
        self.f=fixture.UpdateTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
    def record(self,milestone='experienced',sid='A',tech='python',day=date(2026,1,2),retry=False):
        f=self.f
        return update.complete_and_update(f.data,sid,tech,'C',day,f.current(sid)['signature'],fixture.status,
                                          milestone=milestone,retry_only=retry)
    def test_experienced_pdf_and_criteria_without_approval_or_tasks(self):
        result=self.record();self.assertTrue(result['pdf_updated'])
        row=self.f.rows().iloc[0];self.assertEqual(row.milestone,'experienced')
        self.assertEqual(row.criteria_version,CRITERIA['python']['criteria_version'])
        self.assertEqual(row.source_task_ids,'[]');self.assertEqual(row.mapping_version,'')
        text=PdfReader(BytesIO(result['data'])).pages[0].extract_text()
        self.assertIn('学んだ',text);self.assertIn('経験日：2026-01-02',text);self.assertNotIn('完了日：',text)
    def test_completion_does_not_add_experience(self):
        self.record(events.COMPLETION);self.assertEqual(list(self.f.rows().milestone),[events.COMPLETION])
    def test_experience_then_completion_keeps_original(self):
        self.record();original=self.f.rows().copy();r=self.record(events.COMPLETION,day=date(2026,2,3))
        self.assertEqual(list(self.f.rows().milestone),['experienced',events.COMPLETION])
        pd.testing.assert_frame_equal(self.f.rows().iloc[:1],original)
        text=PdfReader(BytesIO(r['data'])).pages[0].extract_text()
        for value in ['学んだ','完了','経験日：2026-01-02','完了日：2026-02-03']:self.assertIn(value,text)
    def test_experience_does_not_replace_completion(self):
        self.record(events.COMPLETION);original=self.f.rows().copy();self.record()
        pd.testing.assert_frame_equal(self.f.rows().iloc[:1],original)
        self.assertEqual({r['milestone'] for r in events.resolve(self.f.rows()).values()},{events.COMPLETION,'experienced'})
    def test_duplicates_and_reoutput_do_not_change_dates_or_events(self):
        for milestone in [events.COMPLETION,'experienced']:self.record(milestone)
        original=self.f.rows().copy()
        for milestone in [events.COMPLETION,'experienced']:
            self.assertTrue(self.record(milestone,day=date(2026,3,4))['pdf_updated'])
            self.assertTrue(self.record(milestone,day=None,retry=True)['pdf_updated'])
        pd.testing.assert_frame_equal(self.f.rows(),original)
    def test_failed_pdf_and_retry_preserve_previous_and_other_student(self):
        self.record(sid='B');bp=update.pdf_path(self.f.out,'B');b=(bp.read_bytes(),bp.stat().st_mtime_ns)
        self.record(events.COMPLETION);ap=update.pdf_path(self.f.out,'A');old=(ap.read_bytes(),ap.stat().st_mtime_ns)
        with patch.object(update,'generate_pdf',side_effect=ValueError('test PDF error')):result=self.record()
        self.assertTrue(result['record_saved']);self.assertFalse(result['pdf_updated'])
        self.assertEqual((ap.read_bytes(),ap.stat().st_mtime_ns),old)
        rows=self.f.rows().copy();self.assertTrue(self.record(retry=True)['pdf_updated'])
        pd.testing.assert_frame_equal(rows,self.f.rows());self.assertEqual((bp.read_bytes(),bp.stat().st_mtime_ns),b)
    def test_event_save_failure_does_not_publish(self):
        with patch.object(events,'save',side_effect=ValueError('save failed')),patch.object(update,'publish') as publish:
            with self.assertRaises(ValueError):self.record()
        publish.assert_not_called();self.assertTrue(self.f.rows().empty)
    def test_experience_requires_date_but_completion_allows_unknown(self):
        for value in [None,'',date(2999,1,1)]:
            with self.assertRaises(ValueError):self.record(day=value)
        self.assertTrue(self.f.rows().empty)
        self.assertTrue(self.record(events.COMPLETION,day=None)['pdf_updated']);self.assertEqual(self.f.rows().iloc[0].event_date,'')
    def test_intro_not_available_through_this_entrance(self):
        for milestone in ['intro_completed','unknown']:
            with self.assertRaises(ValueError):self.record(milestone)
        self.assertTrue(self.f.rows().empty)
    def test_existing_intro_is_not_changed(self):
        path=self.f.data/'tech_map_events.csv';row=events.make_event('A','python','intro_completed','2026-01-01')
        events.save(path,row,lambda row:None);r=self.record()
        self.assertEqual(self.f.rows().iloc[0].to_dict(),row)
        self.assertIn('入門クリア',PdfReader(BytesIO(r['data'])).pages[0].extract_text())
    def test_grouped_legacy_experience_is_not_combined_experience(self):
        events.save(self.f.data/'tech_map_events.csv',events.make_event('A','html','experienced','2026-01-01'),lambda row:None)
        self.record(tech='html_css')
        self.assertEqual(list(self.f.rows().technology_id),['html','html_css'])
    def test_stale_signature_cannot_write_selected_milestone(self):
        old=self.f.current()['signature'];self.record(events.COMPLETION)
        with self.assertRaises(ValueError):update.complete_and_update(self.f.data,'A','python','C',date(2026,1,2),old,fixture.status,milestone='experienced')
        self.assertEqual(len(self.f.rows()),1)


class ChoiceUiTests(TestCase):
    def setUp(self):
        self.f=fixture.UpdateTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        (self.f.data/'curriculum_courses.csv').write_text('course_id,course_name,genre_id,is_active\nC,架空教材,G,true\n')
        (self.f.data/'curriculum_tasks.csv').write_text('course_id,task_id,task_name,order,student_id\nC,T,架空課題,1,\n')
        (self.f.data/'curriculum_progress.csv').write_text('student_id,course_id,task_id,is_done,is_skip,done_date\n')
        # Direct UI fixture, no normal progress writes. Actual dashboard reopening is tested separately.
        source="""import streamlit as st
from datetime import date
from pathlib import Path
from tests.test_tech_map_update import status
from tech_map_update_ui import render
sid=st.session_state.get('test_student','A')
st.session_state['tech_map_update_context']=(sid,'C','2026-01-10')
render(st,Path(DATA),sid,'架空 花子','C',date(2026,1,10),status)
""".replace('DATA',repr(str(self.f.data)))
        self.a=AppTest.from_string(source,default_timeout=30).run()
        self.choose_tech('python')
    def choose_tech(self,tech):
        sid=self.a.session_state['test_student'] if 'test_student' in self.a.session_state else 'A'
        self.a.selectbox(key='tm_update_technology_'+sid+'_C').set_value(tech).run()
        self.assertFalse(self.a.exception)
    def radio(self):return next(x for x in self.a.radio if x.label=='MAPに残す内容')
    def choose_kind(self,value):self.radio().set_value(value).run();self.assertFalse(self.a.exception)
    def day(self):return next(x for x in self.a.date_input if x.key.startswith('tm_update_day_'))
    def save(self):self.a.button(key='tm_update_execute').click().run();self.assertFalse(self.a.exception)
    def test_default_completion_and_existing_labels(self):
        self.assertEqual(self.radio().value,events.COMPLETION);self.assertEqual(self.radio().options,['完了','学んだ'])
        self.assertEqual(self.day().label,'完了日');self.assertEqual(self.a.button(key='tm_update_execute').label,'完了を記録してPDFを出力')
        self.assertTrue(self.f.rows().empty)
    def test_choice_and_date_survive_same_input_rerun(self):
        self.choose_kind('experienced');self.day().set_value(date(2026,1,2)).run();self.a.run()
        self.assertEqual(self.radio().value,'experienced');self.assertEqual(self.day().value,date(2026,1,2))
        self.assertEqual(self.day().label,'経験日');self.assertEqual(self.a.button(key='tm_update_execute').label,'学んだことを記録してPDFを出力')
        self.assertTrue(self.f.rows().empty)
    def test_technology_switch_resets_selection_and_unsaved_date(self):
        self.choose_kind('experienced');self.day().set_value(date(2026,1,2)).run()
        self.choose_tech('scratch');self.assertEqual(self.radio().value,events.COMPLETION);self.assertEqual(self.day().value,date(2026,1,10))
        self.choose_tech('python');self.assertEqual(self.radio().value,events.COMPLETION);self.assertEqual(self.day().value,date(2026,1,10))
    def test_student_switch_resets_selection_and_unsaved_date(self):
        self.choose_kind('experienced');self.day().set_value(date(2026,1,2)).run()
        self.a.session_state['test_student']='B';self.a.run();self.choose_tech('python')
        self.assertEqual(self.radio().value,events.COMPLETION);self.assertEqual(self.day().value,date(2026,1,10))
        self.assertTrue(self.f.rows().empty)
    def test_unknown_completion_never_becomes_today_for_experience(self):
        next(x for x in self.a.checkbox if x.label=='日付不明').check().run()
        self.choose_kind('experienced')
        self.assertIsNone(self.day().value);self.assertTrue(self.a.button(key='tm_update_execute').disabled)
        self.assertFalse(any(x.label=='日付不明' for x in self.a.checkbox))
        self.day().set_value(date(2026,1,2)).run();self.assertFalse(self.a.button(key='tm_update_execute').disabled)
        self.save();self.assertEqual(self.f.rows().iloc[0].event_date,'2026-01-02')
    def test_experienced_save_then_completion_add_and_pdf_only_retry(self):
        self.choose_kind('experienced');self.save()
        self.assertTrue(any('学んだことを記録し' in x.value for x in self.a.success))
        self.assertEqual(self.radio().value,'experienced');self.assertEqual(self.a.button(key='tm_update_execute').label,'PDFを更新（上書き）')
        original=self.f.rows().copy();self.save();pd.testing.assert_frame_equal(original,self.f.rows())
        self.choose_kind(events.COMPLETION);self.save();self.assertEqual(list(self.f.rows().milestone),['experienced',events.COMPLETION])
        self.choose_kind('experienced');self.save();self.assertEqual(len(self.f.rows()),2)
    def test_experienced_failure_and_retry_messages_no_duplicate(self):
        self.save();p=update.pdf_path(self.f.out,'A');old=(p.read_bytes(),p.stat().st_mtime_ns)
        self.choose_kind('experienced')
        with patch.object(update,'generate_pdf',side_effect=ValueError('test PDF failure')):self.save()
        self.assertTrue(any('「学んだ」の記録は保存済み' in x.value for x in self.a.warning))
        self.assertEqual(self.a.button(key='tm_update_execute').label,'PDF更新を再試行')
        self.assertEqual((p.read_bytes(),p.stat().st_mtime_ns),old);rows=self.f.rows().copy()
        self.a.run();self.assertEqual(self.radio().value,'experienced');self.save()
        pd.testing.assert_frame_equal(rows,self.f.rows());self.assertEqual(self.a.button(key='tm_update_execute').label,'PDFを更新（上書き）')
    def test_failure_notice_does_not_follow_other_technology(self):
        self.choose_kind('experienced')
        with patch.object(update,'generate_pdf',side_effect=ValueError('test PDF failure')):self.save()
        self.choose_tech('scratch');self.assertEqual(self.radio().value,events.COMPLETION)
        self.assertFalse(any('PDFは更新できていません' in x.value for x in self.a.warning))
        self.assertEqual(self.a.button(key='tm_update_execute').label,'完了を記録してPDFを出力')
    def test_shared_label_definition_is_used(self):
        with patch.dict(events.MILESTONE_LABELS,experienced='体験した'):
            self.a.run()
            self.choose_kind('experienced')
            self.assertEqual(self.radio().options,['完了','体験した'])
            self.assertEqual(self.a.button(key='tm_update_execute').label,'体験したことを記録してPDFを出力')


class DashboardChoiceTests(TestCase):
    def test_close_and_reopen_resets_to_completion(self):
        f=fixture.UpdateUiTests();f.setUp();self.addCleanup(f.doCleanups)
        app=f.launch();app.button(key='tech_map_update_open').click().run()
        app.selectbox(key='tm_update_technology_DEMO001_DEMO_C01').set_value('python').run()
        next(x for x in app.radio if x.label=='MAPに残す内容').set_value('experienced').run()
        next(x for x in app.date_input if x.key.startswith('tm_update_day_')).set_value(date(2026,1,2)).run()
        app.button(key='tm_update_close').click().run();app.button(key='tech_map_update_open').click().run()
        app.selectbox(key='tm_update_technology_DEMO001_DEMO_C01').set_value('python').run()
        self.assertFalse(app.exception)
        self.assertEqual(next(x for x in app.radio if x.label=='MAPに残す内容').value,events.COMPLETION)
        self.assertEqual(next(x for x in app.date_input if x.key.startswith('tm_update_day_')).value,date.today())
        self.assertFalse((f.f.data/'tech_map_events.csv').exists())
