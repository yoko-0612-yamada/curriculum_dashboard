"""Synthetic UI flows. No real student, settings or PDF is accessed."""
from datetime import date, timedelta
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import pandas as pd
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
        old_pdf=next((self.root/'pdfs'/'CERTIFICATION_MAP').glob('*.pdf'))
        old_bytes=old_pdf.read_bytes()
        with patch.object(output,'generate_pdf',side_effect=ValueError('generation failed')):
            self.a.button(key='cert_publish').click().run()
        self.ok();self.assertEqual(old_pdf.read_bytes(),old_bytes)
        self.assertNotIn('certification_generated_word', self.a.session_state)
        self.assertEqual(before,(self.data/'additional_certification_results.csv').read_bytes())
        with patch.object(output,'atomic_bytes',side_effect=PermissionError('open')):
            self.a.button(key='cert_publish').click().run()
        self.ok();self.assertEqual(self.a.button(key='cert_publish').label,'PDF更新を再試行');self.assertTrue(self.a.error)
        self.assertEqual(old_pdf.read_bytes(),old_bytes)
        self.a.button(key='cert_publish').click().run();self.ok();self.assertEqual(self.a.button(key='cert_publish').label,'PDFを出力・更新')
        self.assertEqual(before,(self.data/'additional_certification_results.csv').read_bytes())
        self.a.selectbox(key='certification_student').set_value('B').run()
        self.assertFalse(self.a.get('download_button'))

    def test_source_edit_hides_stale_download(self):
        self.a.button(key='cert_publish').click().run();self.assertTrue(self.a.get('download_button'))
        (self.data/'kentei_results.csv').write_text('student_id,grade,result,pass_date\nA,3,合格,2026-01-02\n')
        self.a.run();self.assertFalse(self.a.get('download_button'))
        self.assertNotIn('certification_generated_word', self.a.session_state)

    def test_word_failure_preserves_current_pdf_download(self):
        with patch('map_word_ui.generate_word', side_effect=ValueError('synthetic Word failure')):
            self.a.button(key='cert_publish').click().run()
        self.ok()
        self.assertEqual([button.proto.label for button in self.a.get('download_button')], ['検定MAPを開く・ダウンロード'])
        self.assertTrue(any('Wordを作成できません' in msg.value for msg in self.a.warning))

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


class SavedScratchMapUiTests(TestCase):
    new_notice = '合格を保存しました。「検定MAPを開く」'
    recheck_notice = '検定MAPに掲載される合格・受験日が変わりました。'

    def setUp(self):
        from .test_progress_ui import ProgressUiTests
        self.fixture = ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.today = date.today()
        self.exam_day = self.today - timedelta(days=2)
        self.result_path = self.fixture.data / 'kentei_results.csv'
        self.pdfs = self.fixture.root / 'pdfs'
        save_output(self.fixture.data, str(self.pdfs))

    def launch(self, student='テスト生徒01（架空）', include_inactive=False):
        app = AppTest.from_file(str(self.fixture.app), default_timeout=40)
        app.session_state['auth_ok'] = True
        app.session_state['sidebar_student'] = student
        app.session_state['include_inactive'] = include_inactive
        app.run()
        self.ok(app)
        app.button(key='app_nav_進捗').click().run()
        self.ok(app)
        app.radio(key='view_mode_trial').set_value('検定課題').run()
        self.ok(app)
        return app

    def ok(self, app):
        self.assertFalse(app.exception, [error.message for error in app.exception])

    def rows(self):
        return pd.read_csv(self.result_path, dtype=str, keep_default_na=False).to_dict('records')

    def notices(self, app):
        return [
            item.value for item in app.caption
            if item.value.startswith((self.new_notice, self.recheck_notice))
        ]

    def save_result(self, app, grade, result, day=None):
        app.text_input(key='pass_new_grade').set_value(grade)
        app.radio(key='pass_new_result').set_value(result)
        app.date_input(key='pass_new_date').set_value(day or self.exam_day).run()
        self.ok(app)
        self.assertFalse(app.button(key='pass_add_btn').disabled)
        app.button(key='pass_add_btn').click().run()
        self.ok(app)

    def test_saved_scheduled_pass_preserves_numeric_target_and_does_not_rerun_notice(self):
        self.fixture.write('students.csv', [
            dict(student_id='002', display_name='架空ゼロ付き', is_active='true', join_date='2020-01-01'),
            dict(student_id='2', display_name='架空別人', is_active='true', join_date='2020-01-01'),
        ])
        self.fixture.write('kentei_results.csv', [
            dict(student_id='2', grade='2', result='合格', pass_date=str(self.exam_day), score='080'),
        ])
        self.fixture.write('kentei_exam_schedule.csv', [
            dict(student_id='002', grade='4', exam_date=str(self.exam_day), exam_type='架空検定'),
        ])
        before = self.rows()
        app = self.launch('架空ゼロ付き')
        next(button for button in app.button if str(button.key).startswith('pass_from_exam_002_')).click().run()
        self.ok(app)
        self.assertEqual(app.text_input(key='pass_new_grade').value, '4')
        self.assertEqual(app.date_input(key='pass_new_date').value, self.exam_day)
        app.button(key='pass_add_btn').click().run()
        self.ok(app)
        self.assertEqual(len(self.notices(app)), 1)
        self.assertTrue(self.notices(app)[0].startswith(self.new_notice))
        after = self.rows()
        self.assertEqual(after[0], before[0])
        self.assertEqual([row['student_id'] for row in after], ['2', '002'])
        self.assertFalse(self.pdfs.exists())

        app.run()
        self.ok(app)
        self.assertEqual(self.notices(app), [])
        app.button(key='pass_add_btn').click().run()
        self.ok(app)
        self.assertEqual(self.notices(app), [])
        self.assertEqual(self.rows(), after)
        self.assertTrue(any('登録済みです' in item.value for item in app.info))
        self.assertTrue(app.selectbox(key='pass_edit_pick'))

        app.button(key='kentei_map_open').click().run()
        self.ok(app)
        self.assertEqual(app.selectbox(key='certification_student').value, '002')
        self.assertTrue(any(item.value.endswith('Entry（4級）：合格') for item in app.markdown))
        self.assertFalse(any(item.value.endswith('Silver（2級）：合格') for item in app.markdown))
        self.assertFalse(self.pdfs.exists())
        self.assertEqual(self.rows(), after)

    def test_ineligible_saved_target_requires_explicit_selection(self):
        self.fixture.write('students.csv', [
            dict(student_id='002', display_name='架空退会', is_active='false',
                 join_date='2020-01-01', leave_date=str(self.today - timedelta(days=1))),
            dict(student_id='2', display_name='架空別人', is_active='true', join_date='2020-01-01'),
        ])
        app = self.launch('架空退会', include_inactive=True)
        self.save_result(app, '4', '合格')
        self.assertEqual([row['student_id'] for row in self.rows()], ['002'])
        app.button(key='kentei_map_open').click().run()
        self.ok(app)
        for _ in range(2):
            self.assertIsNone(app.selectbox(key='certification_student').value)
            self.assertTrue(any('ID 002' in warning.value for warning in app.warning))
            self.assertNotIn('cert_publish', {button.key for button in app.button})
            self.assertFalse(app.get('download_button'))
            app.run()
            self.ok(app)

        app.checkbox(key='admin_include_inactive').check().run()
        self.ok(app)
        self.assertEqual(app.selectbox(key='certification_student').value, '002')
        self.assertIn('cert_publish', {button.key for button in app.button})
        app.checkbox(key='admin_include_inactive').uncheck().run()
        self.ok(app)
        self.assertIsNone(app.selectbox(key='certification_student').value)
        self.assertNotIn('cert_publish', {button.key for button in app.button})

        app.selectbox(key='certification_student').set_value('2').run()
        self.ok(app)
        self.assertEqual(app.selectbox(key='certification_student').value, '2')
        self.assertFalse(any('ID 002' in warning.value for warning in app.warning))
        self.assertFalse(self.pdfs.exists())

    def test_only_new_supported_achievement_prompts(self):
        app = self.launch()
        self.save_result(app, '4', '後で登録')
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.notices(app), [])
        self.save_result(app, '4', '不合格')
        self.assertEqual(self.notices(app), [])
        self.save_result(app, '4', '合格')
        self.assertTrue(self.notices(app)[0].startswith(self.new_notice))
        self.assertEqual([row['result'] for row in self.rows()], ['不合格', '合格'])
        self.save_result(app, '4', '合格', self.exam_day + timedelta(days=1))
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(self.notices(app), [])
        self.save_result(app, '4', '合格', self.exam_day - timedelta(days=1))
        self.assertEqual(len(self.rows()), 4)
        self.assertTrue(self.notices(app)[0].startswith(self.recheck_notice))
        self.save_result(app, '99', '合格')
        self.assertEqual(self.notices(app), [])
        self.assertFalse(self.pdfs.exists())

    def test_correction_and_removal_only_prompt_for_published_changes(self):
        early = self.exam_day - timedelta(days=4)
        legacy_day = early.strftime('%Y/%m/%d')
        self.fixture.write('kentei_results.csv', [
            dict(student_id='DEMO001', grade='4', result=result, pass_date=day, memo='同じメモ')
            for result, day in [('不合格', legacy_day), ('pass', legacy_day), ('合格', str(self.exam_day))]
        ])
        app = self.launch()
        pick = app.selectbox(key='pass_edit_pick')
        passed = next(label for label in pick.options if label.startswith(f'{legacy_day}｜4級｜pass'))
        pick.set_value(passed).run()
        self.ok(app)
        before = self.result_path.read_bytes()
        next(button for button in app.button if str(button.key).startswith('pass_save_edit_')).click().run()
        self.ok(app)
        self.assertEqual(self.notices(app), [])
        self.assertEqual(self.result_path.read_bytes(), before)

        next(widget for widget in app.text_input if str(widget.key).startswith('pass_edit_score_')).set_value('90').run()
        self.ok(app)
        next(button for button in app.button if str(button.key).startswith('pass_save_edit_')).click().run()
        self.ok(app)
        self.assertEqual(self.notices(app), [])
        self.assertEqual([row['score'] for row in self.rows()], ['', '90', ''])
        self.assertEqual(self.rows()[1]['result'], 'pass')
        self.assertEqual(self.rows()[1]['pass_date'], legacy_day)

        corrected_day = early + timedelta(days=1)
        next(widget for widget in app.date_input if str(widget.key).startswith('pass_edit_date_')).set_value(corrected_day).run()
        self.ok(app)
        next(button for button in app.button if str(button.key).startswith('pass_save_edit_')).click().run()
        self.ok(app)
        self.assertTrue(self.notices(app)[0].startswith(self.recheck_notice))
        app.run()
        self.ok(app)
        self.assertEqual(self.notices(app), [])

        pick = app.selectbox(key='pass_edit_pick')
        later_pass = next(label for label in pick.options if label.startswith(f'{self.exam_day}｜4級｜合格'))
        pick.set_value(later_pass).run()
        self.ok(app)
        next(widget for widget in app.checkbox if str(widget.key).startswith('pass_del_confirm_')).check().run()
        self.ok(app)
        app.button(key='pass_delete_btn').click().run()
        self.ok(app)
        self.assertEqual(self.notices(app), [])
        self.assertEqual([row['result'] for row in self.rows()], ['不合格', 'pass'])

        pick = app.selectbox(key='pass_edit_pick')
        corrected_pass = next(label for label in pick.options if label.startswith(f'{corrected_day}｜4級｜pass'))
        pick.set_value(corrected_pass).run()
        self.ok(app)
        next(widget for widget in app.checkbox if str(widget.key).startswith('pass_del_confirm_')).check().run()
        self.ok(app)
        app.button(key='pass_delete_btn').click().run()
        self.ok(app)
        self.assertTrue(self.notices(app)[0].startswith(self.recheck_notice))
        self.assertEqual([row['result'] for row in self.rows()], ['不合格'])
        self.assertFalse(self.pdfs.exists())

    def test_failed_write_produces_no_achievement_notice_or_record(self):
        app_file = self.fixture.app
        source = app_file.read_text()
        needle = '    write_csv_atomic(df, KENTEI_RESULTS_CSV)\n\ndef kentei_result_status_for_exam'
        self.assertIn(needle, source)
        app_file.write_text(source.replace(
            needle, '    raise OSError("synthetic write failure")\n\ndef kentei_result_status_for_exam', 1
        ))
        before = self.result_path.read_bytes()
        app = self.launch()
        self.save_result(app, '4', '合格')
        self.assertEqual(self.notices(app), [])
        self.assertTrue(any('検定結果を保存できませんでした' in item.value for item in app.error))
        self.assertEqual(self.result_path.read_bytes(), before)
        self.assertFalse(self.pdfs.exists())
