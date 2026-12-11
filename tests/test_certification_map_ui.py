"""Synthetic UI flows. No real student, settings or PDF is accessed."""
from datetime import date
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
import certification_results as results
import certification_map_output as output
import certification_map as model
from tech_map_update import save_output


class CertificationUiTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.data=self.root/'data';self.data.mkdir()
        (self.data/'students.csv').write_text('student_id,display_name\nA,架空あお\nB,架空そら\n')
        (self.data/'kentei_results.csv').write_text('student_id,grade,result,pass_date\nA,3,合格,2026-01-01\n')
        save_output(self.data,str(self.root/'pdfs'))
        script='''import streamlit as st
import pandas as pd
from certification_map_ui import render
def status(frame,day):
    return pd.DataFrame({'状態':['在籍']*len(frame),'状態確認':['']*len(frame)},index=frame.index)
render(st,DATA,status)
'''.replace('DATA',repr(str(self.data)))
        self.a=AppTest.from_string(script,default_timeout=20).run();self.ok()
    def ok(self):self.assertFalse(self.a.exception,[x.message for x in self.a.exception])
    def button(self,key):return next(b for b in self.a.button if str(b.key).startswith(key))
    def checkbox(self,key):return next(c for c in self.a.checkbox if str(c.key).startswith(key))
    def day(self):return next(d for d in self.a.date_input if str(d.key).startswith('cert_day_'))
    def rows(self):return results.load(self.data/'additional_certification_results.csv').to_dict('records')
    def save(self):self.button('cert_save_').click().run();self.ok()

    def test_readonly_pass_summary_and_no_creation(self):
        self.assertTrue(any('Bronze' in m.value for m in self.a.markdown))
        self.assertFalse((self.data/'additional_certification_results.csv').exists())
        self.assertFalse((self.root/'pdfs').exists())
        self.assertFalse(self.a.expander[0].proto.expanded)

    def test_unknown_registration_correction_and_cancel(self):
        before=(self.data/'kentei_results.csv').read_bytes()
        self.checkbox('cert_unknown_').check().run();self.save()
        self.assertEqual(len(self.rows()),1);self.assertEqual(self.rows()[0]['exam_date'],'')
        self.a.button(key='cert_correct').click().run()
        self.assertTrue(self.a.expander[0].proto.expanded)
        self.checkbox('cert_unknown_').uncheck().run();self.day().set_value(date(2026,1,2)).run();self.save()
        self.assertEqual([r['action'] for r in self.rows()],['record','correction'])
        self.assertEqual(self.rows()[-1]['exam_date'],'2026-01-02')
        self.a.button(key='cert_cancel').click().run();self.assertTrue(self.button('cert_save_').disabled)
        self.assertTrue(self.a.expander[0].proto.expanded)
        self.checkbox('cert_confirm_').check().run();self.save()
        self.assertEqual(self.rows()[-1]['action'],'cancellation')
        self.assertEqual(before,(self.data/'kentei_results.csv').read_bytes())

    def test_duplicate_controls_and_noop_correction(self):
        self.day().set_value(date(2026,1,2)).run();self.save()
        self.assertFalse(any(str(b.key).startswith('cert_save_') for b in self.a.button))
        self.a.button(key='cert_correct').click().run();self.save();self.assertEqual(len(self.rows()),1)

    def test_student_switch_discards_draft(self):
        self.checkbox('cert_unknown_').check().run()
        self.a.selectbox(key='certification_student').set_value('B').run();self.ok()
        self.assertFalse(self.checkbox('cert_unknown_').value)
        self.day().set_value(date(2026,1,3)).run();self.save()
        self.assertEqual(self.rows()[0]['student_id'],'B')

    def test_pdf_failure_retry_and_student_switch(self):
        self.save();self.a.button(key='cert_publish').click().run();self.ok()
        self.assertTrue(self.a.get('download_button'))
        before=(self.data/'additional_certification_results.csv').read_bytes()
        with patch.object(output,'atomic_bytes',side_effect=PermissionError('open')):
            self.a.button(key='cert_publish').click().run()
        self.ok();self.assertEqual(self.a.button(key='cert_publish').label,'PDF更新を再試行');self.assertTrue(self.a.error)
        self.a.button(key='cert_publish').click().run();self.ok();self.assertEqual(self.a.button(key='cert_publish').label,'PDFを出力・更新')
        self.assertEqual(before,(self.data/'additional_certification_results.csv').read_bytes())
        self.a.selectbox(key='certification_student').set_value('B').run()
        self.assertFalse(self.a.get('download_button'))

    def test_source_edit_hides_stale_download(self):
        self.a.button(key='cert_publish').click().run();self.assertTrue(self.a.get('download_button'))
        (self.data/'kentei_results.csv').write_text('student_id,grade,result,pass_date\nA,3,合格,2026-01-02\n')
        self.a.run();self.assertFalse(self.a.get('download_button'))

    def test_corrupt_data_stops_outside_expander(self):
        (self.data/'additional_certification_results.csv').write_text('broken\n');self.a.run();self.ok()
        self.assertTrue(self.a.error);self.assertFalse(self.a.button)

    def test_empty_passes_guidance_and_pdf_output(self):
        self.a.selectbox(key='certification_student').set_value('B').run();self.ok()
        self.assertTrue(any('氏名・更新日' in x.value for x in self.a.info))
        self.assertFalse(any('項目だけ' in x.value for x in self.a.info))
        self.a.button(key='cert_publish').click().run();self.ok()
        self.assertTrue(self.a.get('download_button'))
        self.assertFalse((self.data/'additional_certification_results.csv').exists())

    def test_old_specification_download_requires_update(self):
        self.a.button(key='cert_publish').click().run();self.ok()
        p=next((self.root/'pdfs'/'CERTIFICATION_MAP').glob('*.pdf'))
        content,raw=p.read_bytes().rsplit(output.MARKER,1);meta=json.loads(raw);meta.pop('output_version')
        p.write_bytes(content+output.MARKER+json.dumps(meta).encode()+b'\n')
        before=(p.read_bytes(),p.stat().st_mtime_ns)
        self.a.run();self.ok();self.assertFalse(self.a.get('download_button'))
        self.assertEqual(before,(p.read_bytes(),p.stat().st_mtime_ns))
        self.a.button(key='cert_publish').click().run();self.ok()
        self.assertTrue(self.a.get('download_button'));self.assertEqual(output.metadata(p)['output_version'],output.OUTPUT_VERSION)

    def test_pken_choices_register_correct_cancel_and_output(self):
        from io import BytesIO
        from pypdf import PdfReader
        choices=self.a.selectbox(key='cert_add_type')
        self.assertIn('P検 ／ 3級',choices.options);self.assertIn('P検 ／ 2級',choices.options)
        original=(self.data/'kentei_results.csv').read_bytes()
        def publish_text():
            self.a.button(key='cert_publish').click().run();self.ok()
            self.assertTrue(self.a.get('download_button'))
            p=next((self.root/'pdfs'/'CERTIFICATION_MAP').glob('*.pdf'))
            return '\n'.join(p.extract_text() for p in PdfReader(BytesIO(p.read_bytes())).pages)
        for key in ('pken_3','pken_2'):
            with self.subTest(certification=key):
                self.a.selectbox(key='cert_add_type').set_value(key).run();self.ok()
                self.day().set_value(date(2026,1,2)).run();self.save()
                self.assertEqual(self.rows()[-1]['certification_id'],key)
                text=publish_text();self.assertIn('P検',text);self.assertIn('受験日：2026-01-02',text)
                self.a.selectbox(key='cert_add_type').set_value(key).run();self.ok()
                self.a.button(key='cert_correct').click().run();self.day().set_value(date(2026,1,3)).run();self.save()
                self.assertEqual(self.rows()[-1]['action'],'correction')
                self.assertIn('受験日：2026-01-03',publish_text())
                self.a.selectbox(key='cert_add_type').set_value(key).run();self.ok()
                self.a.button(key='cert_cancel').click().run();self.checkbox('cert_confirm_').check().run();self.save()
                self.assertEqual(self.rows()[-1]['action'],'cancellation');self.assertNotIn('P検',publish_text())
        self.assertEqual(original,(self.data/'kentei_results.csv').read_bytes())

    def test_switching_pken_grade_discards_unsaved_date_input(self):
        self.a.selectbox(key='cert_add_type').set_value('pken_3').run()
        self.checkbox('cert_unknown_').check().run()
        self.a.selectbox(key='cert_add_type').set_value('pken_2').run();self.ok()
        self.assertFalse(self.checkbox('cert_unknown_').value)
        self.assertEqual(self.rows(),[])


class DashboardEntryTests(TestCase):
    def setUp(self):
        from .test_tech_map import TechMapUiTests
        self.f=TechMapUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
    def test_exam_map_in_management(self):
        a=self.f.launch('🏅 検定MAP')
        self.assertTrue(a.selectbox(key='certification_student'))
        self.assertFalse((self.f.f.data/'additional_certification_results.csv').exists())
    def test_existing_exam_screen_hands_over_student(self):
        a,_=self.f.f.launch('kentei')
        a.button(key='kentei_map_open').click().run()
        self.assertFalse(a.exception,[x.message for x in a.exception])
        self.assertEqual(a.selectbox(key='certification_student').value,'DEMO001')
        self.assertEqual(a.selectbox(key='admin_section_selector').value,'🏅 検定MAP')
    def test_unused_page_does_not_read_certifications(self):
        with patch.object(model,'read_sources',side_effect=AssertionError('unselected')):
            self.f.launch('ℹ️ 運用メモ')
