"""Phase D synthetic review -> PDF tests; no production records or output files."""
from copy import deepcopy
from datetime import date
from io import BytesIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import pandas as pd
from pypdf import PdfReader
import tech_map_events as events
import tech_map_settings as settings
import tech_map_review as review
import tech_map_pdf as pdf
from . import test_tech_map as fixture


class PdfTests(TestCase):
    def setUp(self):
        self.config = settings.default_config()
        self.student = dict(name='ひかり（架空）', state='在籍', warning='', master_known=True)
        self.rows = [events.make_event('A', 'python', 'experienced', '2026-11-01')]

    def result(self):
        return review.build_review('A', self.student, self.config, pd.DataFrame(self.rows, columns=events.COLS))

    def document(self, result=None):
        r = result or self.result()
        return pdf.prepare_pdf(r, r, acknowledged=True, created_on=date(2026, 12, 8))

    def test_ready(self):
        for item in self.config['technologies']: item['include'] = item['technology_id'] == 'python'
        self.rows[0].update(criteria_version='python_criteria_draft_v1', mapping_version='approved_v1')
        criteria = deepcopy(review.CRITERIA); criteria['python']['approval_status'] = 'approved'
        with patch.object(review, 'CRITERIA', criteria): r = self.result()
        self.assertEqual(r['readiness'], 'READY')
        self.assertEqual(len(pdf.prepare_pdf(r, r)['items']), 1)

    def test_review_acknowledged(self):
        self.assertEqual(self.result()['readiness'], 'REVIEW')
        self.assertEqual(len(self.document()['items']), 1)

    def test_review_unacknowledged(self):
        r = self.result()
        with self.assertRaisesRegex(pdf.PdfError, 'チェック'): pdf.prepare_pdf(r, r)

    def test_blocked_cannot_override(self):
        self.student = None
        r = self.result()
        with self.assertRaises(pdf.PdfError): pdf.prepare_pdf(r, r, acknowledged=True)

    def test_blank_student_name_blocks(self):
        self.student['name'] = ''
        r = self.result()
        self.assertEqual(r['readiness'], 'BLOCKED')
        self.assertIn('student_name_unknown', r['blocking_errors'])
        with self.assertRaises(pdf.PdfError): self.document(r)

    def test_zero_records(self):
        self.rows = []
        with self.assertRaisesRegex(pdf.PdfError, '明示記録がありません'): self.document()

    def test_experienced_label(self): self.assertEqual(self.document()['items'][0]['display_status'], '学んだ')

    def test_intro_only(self):
        self.rows[0]['milestone'] = 'intro_completed'
        self.assertEqual(self.document()['items'][0]['display_status'], '入門クリア')
        self.assertEqual(len(self.rows), 1)

    def test_both_priority(self):
        self.rows.append(events.make_event('A', 'python', 'intro_completed', '2026-12-01'))
        self.assertEqual([x['display_status'] for x in self.document()['items']], ['入門クリア'])

    def test_invalidation_fallback(self):
        r = events.make_event('A', 'python', 'intro_completed', '2026-12-01'); self.rows.append(r)
        self.rows.append(events.make_event('A', 'python', 'intro_completed', r['event_date'], source=r, event_type='invalidation', reason='誤記録'))
        self.assertEqual(self.document()['items'][0]['display_status'], '学んだ')

    def test_no_record_omitted(self):
        self.assertEqual([x['technology_id'] for x in self.document()['items']], ['python'])

    def test_hidden_retains_history(self):
        before = deepcopy(self.rows)
        self.config['technologies'][1]['include'] = False
        with self.assertRaises(pdf.PdfError): self.document()
        self.assertEqual(self.rows, before)

    def test_signature_event_update(self):
        old = self.result()
        self.rows.append(events.make_event('A', 'python', 'experienced', '2026-11-02', source=self.rows[0], event_type='correction', reason='日付訂正'))
        with self.assertRaisesRegex(pdf.PdfError, '再確認'): pdf.prepare_pdf(old, self.result(), acknowledged=True)

    def test_signature_invalidation(self):
        old = self.result()
        self.rows.append(events.make_event('A', 'python', 'experienced', '2026-11-01', source=self.rows[0], event_type='invalidation', reason='誤登録'))
        with self.assertRaisesRegex(pdf.PdfError, '再確認'): pdf.prepare_pdf(old, self.result(), acknowledged=True)

    def test_signature_config(self):
        old = self.result(); self.config['technologies'][0]['include'] = False
        with self.assertRaises(pdf.PdfError): pdf.prepare_pdf(old, self.result(), acknowledged=True)

    def test_signature_display_name(self):
        old = self.result(); self.config['technologies'][1]['display_name'] = 'パイソン'
        with self.assertRaises(pdf.PdfError): pdf.prepare_pdf(old, self.result(), acknowledged=True)

    def test_signature_student_name(self):
        old = self.result(); self.student['name'] = '別の表示名'
        with self.assertRaises(pdf.PdfError): pdf.prepare_pdf(old, self.result(), acknowledged=True)

    def test_signature_student_change(self):
        old = self.result(); new = deepcopy(old); new['student_id'] = 'B'
        with self.assertRaises(pdf.PdfError): pdf.prepare_pdf(old, new, acknowledged=True)

    def test_signature_unrelated_student(self):
        old = self.result(); self.rows.append(events.make_event('B', 'python', 'experienced', '2026-11-01'))
        self.assertEqual(pdf.prepare_pdf(old, self.result(), acknowledged=True)['items'][0]['technology_id'], 'python')

    def test_retired_and_draft_allowed(self):
        self.student['state'] = '退会'; self.rows[0]['criteria_version'] = 'python_criteria_draft_v1'
        r = self.result()
        self.assertTrue({'retired_student', 'criteria_unapproved', 'mapping_unset'}.issubset(r['warning_codes']))
        self.assertEqual(len(self.document(r)['items']), 1)

    def test_pdf_bytes_text_and_page(self):
        self.rows.append(events.make_event('A', 'scratch', 'intro_completed', '2026-10-01'))
        data = pdf.generate_pdf(self.document())
        self.assertTrue(data.startswith(b'%PDF-'))
        reader = PdfReader(BytesIO(data)); self.assertEqual(len(reader.pages), 1)
        self.assertAlmostEqual(float(reader.pages[0].mediabox.width), 595.276, places=2)
        self.assertAlmostEqual(float(reader.pages[0].mediabox.height), 841.89, places=2)
        text = reader.pages[0].extract_text()
        for word in ['ひかり（架空）', 'Python', 'Scratch', '学んだ', '入門クリア', '経験日']:
            self.assertIn(word, text)
        for word in ['experienced', 'intro_completed', 'READY', 'REVIEW', 'BLOCKED', 'criteria',
                     '未承認', 'mapping', '明示記録なし', 'これから', 'Unity']:
            self.assertNotIn(word, text)
        fonts = reader.pages[0]['/Resources']['/Font'].get_object()
        self.assertTrue(any('/FontFile2' in f.get_object().get('/FontDescriptor', {}) for f in fonts.values()))

    def test_eight_cards_one_page(self):
        self.rows = [events.make_event('A', t, 'experienced', '2026-11-01') for t in settings.TECHNOLOGY_NAMES if t not in ('html','css')]
        reader = PdfReader(BytesIO(pdf.generate_pdf(self.document())))
        self.assertEqual(len(reader.pages), 1)
        for item in self.document()['items']: self.assertIn(item['technology_display_name'], reader.pages[0].extract_text())

    def test_practical_prototype_text_and_independent_stamps(self):
        self.rows.append(events.make_event('A', 'python', events.COMPLETION, '2026-12-01'))
        text = PdfReader(BytesIO(pdf.generate_pdf(self.document()))).pages[0].extract_text()
        self.assertEqual(text.splitlines()[0], 'LEARNING JOURNEY')
        self.assertNotIn('LUMAI', text)
        for value in [pdf.SUBTITLE, pdf.STAMP_NOTICE, 'MAP更新日：', 'つくって動かす',
                      '文字でプログラムを作る', '学んだ', '完了', *pdf.NOTICES]:
            self.assertIn(value, text)
        for value in ['PROTOTYPE', '正式基準', '架空データ・デザイン試作', '挑戦中', 'これから']:
            self.assertNotIn(value, text)

    def test_sparse_cards_keep_same_positions_as_eight(self):
        def positions(ids):
            self.rows = [events.make_event('A', t, events.COMPLETION, '2026-12-01') for t in ids]
            page = PdfReader(BytesIO(pdf.generate_pdf(self.document()))).pages[0]
            found = {}
            def visit(text, cm, tm, font, size):
                if text.strip() in ('Scratch', 'Python'): found[text.strip()] = (tm[4], tm[5], size)
            page.extract_text(visitor_text=visit)
            return found
        sparse = positions(['scratch', 'python'])
        self.assertEqual(len(sparse), 2)
        self.assertEqual(sparse, positions(list(settings.TECHNOLOGY_NAMES)))

    def test_eight_cards_with_both_labels_and_custom_order(self):
        self.rows = [events.make_event('A', t, events.COMPLETION, '2026-12-01') for t in settings.TECHNOLOGY_NAMES if t not in ('html','css')]
        self.rows += [events.make_event('A', t, 'intro_completed', '2026-11-01') for t in settings.TECHNOLOGY_NAMES if t not in ('html','css')]
        for i, item in enumerate(self.config['technologies']): item['display_order'] = len(self.config['technologies'])-i
        reader = PdfReader(BytesIO(pdf.generate_pdf(self.document())))
        self.assertEqual(len(reader.pages), 1)
        text = reader.pages[0].extract_text()
        self.assertEqual(text.count('入門クリア'), 8)
        self.assertEqual(text.splitlines().count('完了'), 8)
        self.assertLess(text.index('生成AI'), text.index('Scratch'))

    def test_label_definition_change(self):
        with patch.dict(events.MILESTONE_LABELS, experienced='学習した'):
            text = PdfReader(BytesIO(pdf.generate_pdf(self.document()))).pages[0].extract_text()
        self.assertIn('学習した', text); self.assertNotIn('学んだ', text)

    def test_same_input_same_bytes(self):
        d = self.document(); self.assertEqual(pdf.generate_pdf(d), pdf.generate_pdf(d))

    def test_projection_excludes_private_details(self):
        self.rows[0]['note'] = '先生だけの補足'
        d = self.document()
        self.assertNotIn('先生だけ', str(d)); self.assertNotIn('active_records', str(d))
        self.assertEqual(d['config_version'], 1)

    def test_filename_safe(self):
        name = pdf.safe_filename('../ひかり\\:/?*<>|"\nさん', '2026-12-08')
        self.assertEqual(Path(name).name, name)
        self.assertFalse(any(c in name for c in '/\\:*?"<>|\n'))
        self.assertTrue(name.endswith('_20261208.pdf'))

    def test_filename_empty_and_long(self):
        self.assertEqual(pdf.safe_filename('\n /', '2026-12-08'), 'TECH_MAP_student_20261208.pdf')
        self.assertLess(len(pdf.safe_filename('架空' * 200, '2026-12-08')), 80)

    def test_missing_font_stops(self):
        with self.assertRaisesRegex(pdf.PdfError, 'フォント'): pdf.generate_pdf(self.document(), font_path='/nonexistent/font.ttf')

    def test_unsupported_glyph_stops(self):
        d = self.document(); d['student_display_name'] = '架空\U0001f984'
        with self.assertRaisesRegex(pdf.PdfError, '文字'): pdf.generate_pdf(d)

    def test_long_title_stops_without_truncating(self):
        d = self.document(); d['items'][0]['technology_display_name'] = 'とても長い名前' * 40
        with self.assertRaisesRegex(pdf.PdfError, '長すぎ'): pdf.generate_pdf(d)


class PdfUiTests(TestCase):
    def setUp(self):
        self.f = fixture.TechMapUiTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        events.save(self.f.f.data / 'tech_map_events.csv', events.make_event('DEMO001', 'python', 'experienced', '2026-11-01'), lambda r: None)

    def confirm(self):
        a = self.f.launch(); a.button(key='tm_review_confirm').click().run()
        self.assertFalse(a.exception)
        return a

    def ack(self, a):
        key = 'tm_pdf_ack_' + a.session_state['tech_map_confirmed_review']['signature']
        a.checkbox(key=key).check().run()

    def test_review_generate_download(self):
        a = self.confirm(); self.assertTrue(a.button(key='tm_pdf_generate').disabled)
        self.ack(a); a.button(key='tm_pdf_generate').click().run()
        self.assertFalse(a.exception)
        self.assertTrue(a.session_state['tech_map_generated_pdf']['data'].startswith(b'%PDF-'))
        from .test_map_word import inspect_docx
        self.assertEqual([button.proto.label for button in a.get('download_button')],
                         ['TECH MAP PDFをダウンロード', 'Wordをダウンロード'])
        text, cards = inspect_docx(a.session_state['tech_map_generated_pdf']['word'])
        self.assertIn('テスト生徒01', text)
        self.assertEqual(len(cards), 1)
        self.assertIn('学んだ', cards[0])
        self.assertIn('2026-11-01', cards[0])

    def test_word_failure_does_not_hide_current_pdf(self):
        a = self.confirm(); self.ack(a)
        with patch('map_word_ui.generate_word', side_effect=ValueError('synthetic Word failure')):
            a.button(key='tm_pdf_generate').click().run()
        self.assertFalse(a.exception)
        self.assertEqual([button.proto.label for button in a.get('download_button')], ['TECH MAP PDFをダウンロード'])
        self.assertTrue(any('Wordを作成できません' in msg.value for msg in a.warning))

    def test_generation_failure_no_download(self):
        a = self.confirm(); self.ack(a)
        with patch('tech_map_pdf_ui.generate_pdf', side_effect=pdf.PdfError('フォントを確認してください')):
            a.button(key='tm_pdf_generate').click().run()
        self.assertFalse(a.exception); self.assertFalse(a.get('download_button'))
        self.assertNotIn('tech_map_generated_pdf', a.session_state)

    def test_change_after_generate_invalidates_download(self):
        a = self.confirm(); self.ack(a); a.button(key='tm_pdf_generate').click().run()
        c = settings.default_config(); c['technologies'][1]['display_name'] = 'パイソン'
        settings.save(self.f.f.data/'tech_map_config/display.json', c, None)
        a.run()
        self.assertNotIn('tech_map_generated_pdf', a.session_state)
        self.assertFalse(a.get('download_button'))

    def test_race_between_review_and_generation(self):
        a = self.confirm(); self.ack(a)
        before = a.session_state['tech_map_confirmed_review']; changed = deepcopy(before); changed['signature'] = 'changed'
        with patch('tech_map_review.load_review', side_effect=[before, changed]):
            a.button(key='tm_pdf_generate').click().run()
        self.assertFalse(a.exception); self.assertFalse(a.get('download_button'))
        self.assertNotIn('tech_map_confirmed_review', a.session_state)
        self.assertTrue(any('再確認' in e.value for e in a.error))

    def test_master_blank_name_not_replaced_by_id_in_pdf(self):
        self.f.f.write('students.csv', [dict(student_id='DEMO001', display_name='', is_active='true')])
        a = self.confirm()
        self.assertEqual(a.session_state['tech_map_confirmed_review']['readiness'], 'BLOCKED')
        self.assertFalse(any(b.label == 'PDF作成' for b in a.button))
        self.assertTrue(any('生徒表示名' in e.value for e in a.error))

    def test_zero_records_ui(self):
        (self.f.f.data/'tech_map_events.csv').unlink()
        a = self.confirm()
        self.assertFalse(any(b.label == 'PDF作成' for b in a.button))
        self.assertTrue(any('掲載できる明示記録がありません' in i.value for i in a.info))
        self.assertFalse((self.f.f.data/'tech_map_events.csv').exists())
