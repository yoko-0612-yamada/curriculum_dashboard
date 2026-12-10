"""Grouped publication, legacy identity, and extensible layout on synthetic evidence only."""
from copy import deepcopy
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import pandas as pd
from pypdf import PdfReader
import tech_map_catalog as catalog
import tech_map_settings as settings
import tech_map_review as review
import tech_map_events as events
import tech_map_pdf as pdf
import tech_map_update as update
from . import test_tech_map_update as updates
from . import test_tech_map as facts


def old_config():
    c=settings.default_config()
    c['technologies']=[r for r in c['technologies'] if r['technology_id']!='html_css']
    for i,r in enumerate(c['technologies'],1):
        r['display_order']=i
        r['display_name']=catalog.PDF_HEADINGS.get(r['technology_id'],r['display_name'])
    return c


def extended_registry():
    return {f'demo_{i}':'架空項目'+str(i) for i in range(1,5)}


class CatalogTests(TestCase):
    def setUp(self):
        self.config=settings.default_config();self.rows=[]
        self.student=dict(name='架空 花子',state='在籍',warning='',master_known=True)
    def add(self,tech,day='2026-01-02',milestone=events.COMPLETION):
        r=events.make_event('A',tech,milestone,day);self.rows.append(r);return r
    def result(self):
        return review.build_review('A',self.student,self.config,pd.DataFrame(self.rows,columns=events.COLS))
    def document(self):
        r=self.result();return pdf.prepare_pdf(r,r,acknowledged=True,created_on=date(2026,12,6))
    def text(self):return '\n'.join(p.extract_text() for p in PdfReader(BytesIO(pdf.generate_pdf(self.document()))).pages)
    def set_include(self,key,value):next(r for r in self.config['technologies'] if r['technology_id']==key)['include']=value
    def test_normal_eight_and_names(self):
        rows=catalog.effective_technologies(self.config)
        self.assertEqual([r['display_name'] for r in rows],['Scratch','Python','Unity','HTML / CSS','JavaScript','機械学習（Python）','ディープラーニング（Python）','生成AI'])
        self.assertEqual([r['category'] for r in rows],['つくって動かす']*3+['Webをつくる']*2+['AIを学ぶ・使う']*3)
    def test_old_config_readonly_preserves_flags_and_customization(self):
        self.config=old_config();self.set_include('html',False)
        self.config['technologies'][0]['display_name']='独自名'
        before=deepcopy(self.config)
        with TemporaryDirectory() as d:
            path=Path(d)/'display.json';path.write_text(json.dumps(self.config));original=(path.read_bytes(),path.stat().st_mtime_ns)
            loaded,_=settings.load(path);effective=catalog.effective_technologies(loaded)
            self.assertEqual((path.read_bytes(),path.stat().st_mtime_ns),original)
            self.assertEqual(effective[0]['display_name'],'独自名')
            self.assertTrue(next(r for r in effective if r['technology_id']=='html_css')['include'])
        self.assertEqual(before,self.config)
    def test_old_both_hidden_does_not_enable_combined(self):
        self.config=old_config();self.set_include('html',False);self.set_include('css',False)
        self.add('html');self.add('css')
        self.assertFalse(any(r['technology_id']=='html_css' for r in self.result()['items']))
        with self.assertRaises(pdf.PdfError):self.document()
    def test_old_html_only_is_not_combined_completion(self):
        self.add('html');r=next(r for r in self.result()['items'] if r['technology_id']=='html_css')
        self.assertIsNone(r['completion_stamp']);self.assertIsNone(r['current_milestone'])
        text=self.text();self.assertIn('HTML：完了',text);self.assertNotIn('CSS：完了',text)
        self.assertEqual(len(self.rows),1)
    def test_old_css_only(self):
        self.add('css');text=self.text();self.assertIn('CSS：完了',text);self.assertNotIn('HTML：完了',text)
    def test_old_distinct_dates_and_combined_coexist(self):
        for tech,day in [('html','2026-01-02'),('css','2026-02-03'),('html_css','2026-03-04')]:self.add(tech,day)
        before=deepcopy(self.rows);doc=self.document()
        self.assertEqual(len(doc['items']),1)
        text=self.text()
        for key in ['HTML：完了','CSS：完了','HTML / CSS：完了','2026-01-02','2026-02-03','2026-03-04']:self.assertIn(key,text)
        self.assertEqual(before,self.rows)
    def test_hidden_old_component_never_leaks_into_pdf(self):
        for key in ['html','css','html_css']:self.add(key)
        self.set_include('html',False)
        self.assertNotIn('HTML：完了',self.text());self.assertIn('CSS：完了',self.text())
        self.assertEqual(len(self.rows),3)
    def test_old_partial_visibility_is_respected_and_not_reported_as_hidden(self):
        self.config=old_config();self.set_include('html',False)
        self.add('html');self.add('css')
        text=self.text();self.assertNotIn('HTML：完了',text);self.assertIn('CSS：完了',text)
        self.assertEqual([r['technology_id'] for r in self.result()['hidden_items']],['html'])
    def test_old_mapping_does_not_imply_combined_mapping(self):
        from tech_map_progress import candidates
        mappings={'html':dict(approval_status='approved',course_ids=['C'],task_ids=[],mapping_version='old')}
        self.assertEqual(candidates(self.config,mappings,'C',[]),[])
    def test_combined_off_hides_whole_card(self):
        self.add('html');self.add('html_css');self.set_include('html_css',False)
        with self.assertRaises(pdf.PdfError):self.document()
        self.assertEqual(len(self.rows),2)
    def test_only_legacy_flags_on_but_combined_off_is_not_ready(self):
        for row in self.config['technologies']: row['include']=row['technology_id'] in ('html','css')
        self.add('html');result=self.result()
        self.assertEqual(result['items'],[]);self.assertIn('no_included_technology',result['warning_codes'])
    def test_legacy_correction_and_invalidation(self):
        original=self.add('html');self.add('css','2026-02-03')
        corrected=events.make_event('A','html',events.COMPLETION,'2026-01-05',source=original,event_type='correction',reason='日付訂正')
        self.rows.append(corrected);self.assertIn('2026-01-05',self.text());self.assertNotIn('2026-01-02',self.text())
        self.rows.append(events.make_event('A','html',events.COMPLETION,'2026-01-05',source=corrected,event_type='invalidation',reason='誤記録'))
        self.assertNotIn('HTML：完了',self.text());self.assertIn('CSS：完了',self.text());self.assertEqual(self.rows[0],original)
    def test_unknown_date_stays_unknown(self):
        self.add('html',None);self.assertNotIn('完了日：',self.text())
    def test_python_learning_labels_keep_identity(self):
        for key in ['machine_learning','deep_learning']:self.add(key)
        text=self.text()
        for key in ['machine_learning','deep_learning']:
            self.assertIn(catalog.PDF_HEADINGS[key],text)
            self.assertIn(catalog.DETAILS[key][1],text.replace('\n',''))
        self.assertEqual({r['technology_id'] for r in self.rows},{'machine_learning','deep_learning'})
    def test_custom_display_name_category_and_order(self):
        row=next(r for r in self.config['technologies'] if r['technology_id']=='machine_learning')
        row.update(display_name='独自の学び',category='特別な学び')
        self.add('machine_learning');text=self.text()
        self.assertIn('独自の学び',text);self.assertIn('特別な学び',text)
    def test_registered_ids_only(self):
        self.add('html')['technology_id']='unregistered';self.assertEqual(self.result()['readiness'],'BLOCKED')
        with self.assertRaises(pdf.PdfError):self.document()
    def test_presentation_revision_invalidates_signature(self):
        self.add('html');old=self.result()
        with patch.object(review,'PRESENTATION_VERSION','next'):
            new=self.result()
        self.assertNotEqual(old['signature'],new['signature'])
        with self.assertRaises(pdf.PdfError):pdf.prepare_pdf(old,new,acknowledged=True)
    def test_all_labels_coexist_without_conversion(self):
        for tech in ['html','css','html_css']:
            self.add(tech,milestone='intro_completed');self.add(tech)
        text=self.text()
        for tech in ['HTML','CSS','HTML / CSS']:
            self.assertIn(tech+'：入門クリア',text);self.assertIn(tech+'：完了',text)
        self.assertEqual(len(self.rows),6)
    def test_future_registry_does_not_break_or_enable_existing_settings(self):
        before=deepcopy(self.config)
        with patch.dict(catalog.TECHNOLOGY_NAMES, extended_registry()):
            settings.validate(self.config)
            self.assertEqual(len(catalog.effective_technologies(self.config)),8)
        self.assertEqual(self.config,before)
    def test_pdf_rejects_unknown_registered_destination(self):
        self.add('python');doc=self.document();doc['items'][0]['technology_id']='unknown'
        with self.assertRaisesRegex(pdf.PdfError,'未登録'):pdf.generate_pdf(doc)
    def test_twelve_registered_items_paginate_and_repeat_identity(self):
        extra=extended_registry()
        with patch.dict(catalog.TECHNOLOGY_NAMES,extra),patch.dict(catalog.DETAILS,{k:('つくって動かす','架空の追加項目') for k in extra}):
            self.config=settings.default_config()
            # Newly registered items can use an existing icon until artwork is supplied.
            for r in self.config['technologies']:
                if r['technology_id'] in extra:r['icon_key']='default'
            for r in catalog.effective_technologies(self.config):self.add(r['technology_id'])
            self.assertEqual(self.result()['readiness'],'READY')
            reader=PdfReader(BytesIO(pdf.generate_pdf(self.document())))
            self.assertEqual(len(self.document()['items']),12);self.assertGreater(len(reader.pages),1)
            for i,page in enumerate(reader.pages,1):
                text=page.extract_text();self.assertIn('架空 花子',text);self.assertIn(f'{i} / {len(reader.pages)}',text)
            text=''.join(p.extract_text() for p in reader.pages)
            for name in extra.values():self.assertEqual(text.count(name),1)
    def test_category_rows_do_not_mix_with_next_category(self):
        for key in ['html_css','javascript','machine_learning']:self.add(key)
        page=PdfReader(BytesIO(pdf.generate_pdf(self.document()))).pages[0];positions={}
        def visitor(text,cm,tm,font,size):
            if text.strip() in ['HTML / CSS','JavaScript','機械学習']:positions[text.strip()]=tm[5]
        page.extract_text(visitor_text=visitor)
        self.assertEqual(positions['HTML / CSS'],positions['JavaScript'])
        self.assertGreater(positions['HTML / CSS'],positions['機械学習'])


class CatalogUpdateTests(TestCase):
    def setUp(self):
        self.f=updates.UpdateTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
    def test_combined_save_correct_retry_and_other_student_unchanged(self):
        f=self.f;f.run_update('B');bp=update.pdf_path(f.out,'B');before=(bp.read_bytes(),bp.stat().st_mtime_ns)
        self.assertTrue(f.run_update(tech='html_css')['pdf_updated'])
        result=update.correct_date_and_update(f.data,'A','html_css',date(2026,1,2),'日付訂正',f.current()['signature'],updates.status)
        self.assertTrue(result['pdf_updated']);self.assertEqual(f.rows().iloc[-1].technology_id,'html_css')
        rows=f.rows().copy();f.run_update(tech='html_css',retry=True);pd.testing.assert_frame_equal(rows,f.rows())
        self.assertEqual((bp.read_bytes(),bp.stat().st_mtime_ns),before)
    def test_legacy_pdf_without_reregistration_and_stale_on_edit(self):
        f=self.f;path=f.data/'tech_map_events.csv';r=events.make_event('A','html',events.COMPLETION,'2026-01-02')
        events.save(path,r,lambda r:None);before=(path.read_bytes(),path.stat().st_mtime_ns)
        update.publish(f.data,'A',updates.status)
        self.assertEqual((path.read_bytes(),path.stat().st_mtime_ns),before)
        self.assertIsNotNone(update.current_pdf(f.out,f.current()))
        events.save(path,events.make_event('A','html',events.COMPLETION,None,source=r,event_type='correction',reason='不明'),lambda r:None)
        self.assertIsNone(update.current_pdf(f.out,f.current()))
    def test_new_combined_record_does_not_reuse_old_stamp(self):
        f=self.f;path=f.data/'tech_map_events.csv';r=events.make_event('A','html',events.COMPLETION,'2026-01-02')
        events.save(path,r,lambda r:None)
        self.assertTrue(f.run_update(tech='html_css')['pdf_updated'])
        self.assertEqual(list(f.rows().technology_id),['html','html_css']);self.assertEqual(f.rows().iloc[0].to_dict(),r)


class CatalogUiTests(TestCase):
    def setUp(self):
        self.f=facts.TechMapUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
    def test_explicit_settings_save_keeps_legacy_visibility(self):
        c=old_config();next(r for r in c['technologies'] if r['technology_id']=='html')['include']=False
        path=self.f.f.data/'tech_map_config/display.json';settings.save(path,c,None)
        app=self.f.launch()
        next(b for b in app.button if b.label=='全生徒共通の表示設定を保存').click().run()
        self.assertFalse(app.exception);saved,_=settings.load(path)
        included={r['technology_id']:r['include'] for r in saved['technologies']}
        self.assertFalse(included['html']);self.assertTrue(included['css']);self.assertTrue(included['html_css'])
        self.assertEqual(saved['config_version'],2)
    def test_normal_selection_eight_legacy_correction_and_invalidation(self):
        path=self.f.f.data/'tech_map_events.csv'
        row=events.make_event('DEMO001','html',events.COMPLETION,'2026-01-02');events.save(path,row,lambda r:None)
        app=self.f.launch();field=app.selectbox(key='tech_map_event_technology')
        self.assertEqual(len(field.options),8);self.assertIn('HTML / CSS',field.options)
        field.set_value('html_css').run()
        app.selectbox(key='tm_legacy_technology_DEMO001').set_value('html').run()
        self.assertFalse(any(b.key=='tm_new' for b in app.button))
        app.button(key='tm_correction_'+row['event_id']).click().run()
        next(x for x in app.date_input if x.key.startswith('tm_date_')).set_value(date(2026,2,3)).run()
        next(x for x in app.text_input if x.key.startswith('tm_reason_')).set_value('誤記訂正').run()
        next(x for x in app.checkbox if x.key.startswith('tm_confirm_')).check().run()
        next(x for x in app.button if x.key.startswith('tm_save_')).click().run()
        self.assertFalse(app.exception);head=list(events.resolve(events.load(path)).values())[0]
        self.assertEqual(head['technology_id'],'html');self.assertEqual(head['event_date'],'2026-02-03')
        app.button(key='tm_invalidation_'+head['event_id']).click().run()
        next(x for x in app.text_input if x.key.startswith('tm_reason_')).set_value('誤登録').run()
        next(x for x in app.checkbox if x.key.startswith('tm_confirm_')).check().run()
        next(x for x in app.button if x.key.startswith('tm_save_')).click().run()
        self.assertFalse(app.exception);self.assertEqual(list(events.resolve(events.load(path)).values())[0]['event_type'],'invalidation')
        self.assertEqual(len(events.load(path)),3)

    def test_progress_combined_registration_and_date_edit_keep_normal_actions(self):
        f=updates.UpdateUiTests();f.setUp();self.addCleanup(f.doCleanups)
        app=f.launch();app.button(key='tech_map_update_open').click().run()
        selector=app.selectbox(key='tm_update_technology_DEMO001_DEMO_C01')
        self.assertEqual(len(selector.options),9)  # placeholder + eight destinations
        selector.set_value('html_css').run()
        self.assertEqual(app.button(key='tm_update_execute').label,'完了を記録してPDFを出力')
        app.button(key='tm_update_execute').click().run();self.assertFalse(app.exception)
        self.assertEqual(app.button(key='tm_update_execute').label,'PDFを更新（上書き）')
        app.button(key='tm_update_edit_date').click().run()
        next(x for x in app.date_input if x.key.startswith('tm_update_day_')).set_value(date(2026,1,2)).run()
        next(x for x in app.text_input if x.key.startswith('tm_update_reason_')).set_value('日付訂正').run()
        app.button(key='tm_update_execute').click().run();self.assertFalse(app.exception)
        frame=events.load(f.f.data/'tech_map_events.csv')
        self.assertEqual(list(frame.technology_id),['html_css','html_css'])
        self.assertEqual(frame.iloc[-1].event_date,'2026-01-02')
