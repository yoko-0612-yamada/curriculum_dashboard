"""All records, output folders and fault injection are synthetic and isolated."""
from pathlib import Path
from datetime import date
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from io import BytesIO
import hashlib
import json
import pandas as pd
from pypdf import PdfReader
import certification_map as cm
import certification_results as cr
import certification_map_output as out
import certification_map_pdf as pdf
from tech_map_update import save_output
from tech_map_pdf import PdfError


def status(frame,day):
    return pd.DataFrame({'状態':['在籍']*len(frame),'状態確認':['']*len(frame)},index=frame.index)


class CertificationTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.data=self.root/'data';self.data.mkdir()
        self.dest=self.root/'pdfs';save_output(self.data,str(self.dest))
        (self.data/'students.csv').write_text('student_id,display_name\nA,架空 花子\nB,架空 花子\n')
        self.scratch([])
    def scratch(self,rows):
        pd.DataFrame(rows,columns=['student_id','grade','result','pass_date']).to_csv(self.data/'kentei_results.csv',index=False)
    def review(self,sid='A'):return cm.review(self.data,sid,status)
    def item(self,key):return next(r for r in self.review()['items'] if r['certification_id']==key)
    def add(self,day='2026-01-02',sid='A'):
        row=cr.make_record(sid,'python_3',day);cr.save(self.data,row);return row
    def publish(self,sid='A'):return out.publish(self.data,sid,status,self.review(sid)['signature'])
    def text(self,data):return '\n'.join(p.extract_text() for p in PdfReader(BytesIO(data)).pages)
    def stamp_count(self,data):
        drawn=[]
        for page in PdfReader(BytesIO(data)).pages:
            page.extract_text(visitor_text=lambda text,*args:drawn.append(text.strip()))
        return drawn.count('合格')

    def test_scratch_pass_only_and_no_lower_inference(self):
        self.scratch([['A','1','合格','2026-01-02'],['A','3','不合格','2026-01-03']])
        self.assertTrue(self.item('scratch_gold')['passed']);self.assertFalse(self.item('scratch_bronze')['passed']);self.assertFalse(self.item('scratch_entry')['passed'])
    def test_practice_never_read(self):
        for name in ('kentei_tasks.csv','kentei_progress.csv','kentei_training_status.csv'):(self.data/name).write_text('malformed but irrelevant')
        self.assertFalse(any(i['passed'] for i in self.review()['items']))
    def test_earliest_known_pass_not_failure(self):
        self.scratch([['A','3','不合格','2020-01-01'],['A','3','合格',''],['A','3','合格','2026/01/03'],['A','3','pass','2026-01-02']])
        self.assertEqual(self.item('scratch_bronze')['exam_date'],'2026-01-02')
    def test_legacy_blank_and_missing_columns(self):
        self.scratch([['A','4','','']]);self.assertTrue(self.item('scratch_entry')['passed']);self.assertEqual(self.item('scratch_entry')['exam_date'],'')
        (self.data/'kentei_results.csv').write_text('student_id,grade\nA,3\n')
        self.assertTrue(self.item('scratch_bronze')['passed'])
    def test_ambiguous_result_blocks(self):
        self.scratch([['A','3','unknown','2026-01-01']]);self.assertTrue(self.review()['errors'])
        with self.assertRaises(ValueError):self.publish()
    def test_invalid_date_not_completed_today(self):
        self.scratch([['A','3','合格','not-date']]);self.assertEqual(self.item('scratch_bronze')['exam_date'],'');self.assertTrue(self.review()['warnings'])
    def test_malformed_and_missing_source_block_without_creation(self):
        path=self.data/'kentei_results.csv'
        for content in ['student_id,grade,result,pass_date\nA,3\n','bad\n']:
            path.write_text(content);self.assertTrue(self.review()['errors'])
        path.unlink();self.assertTrue(self.review()['errors']);self.assertFalse(path.exists())
    def test_unknown_grade_warns_not_added(self):
        self.scratch([['A','9','合格','2026-01-01']]);self.assertTrue(self.review()['warnings']);self.assertFalse(any(i['passed'] for i in self.review()['items']))
    def test_python_and_scratch_separate(self):
        self.add();self.assertTrue(self.item('python_3')['passed']);self.assertFalse(self.item('scratch_bronze')['passed'])
    def test_scratch_cannot_be_manually_duplicated(self):
        with self.assertRaises(ValueError):cr.make_record('A','scratch_bronze','2026-01-02')
    def test_correction_and_cancellation_preserve_history(self):
        first=self.add();corrected=cr.make_record('A','python_3',None,source=first,action='correction');cr.save(self.data,corrected)
        self.assertEqual(self.item('python_3')['exam_date'],'')
        cancelled=cr.make_record('A','python_3',None,source=corrected,action='cancellation');cr.save(self.data,cancelled)
        self.assertFalse(self.item('python_3')['passed'])
        self.assertEqual(cr.load(self.data/'additional_certification_results.csv').to_dict('records'),[first,corrected,cancelled])
    def test_duplicate_and_same_request(self):
        row=self.add();self.assertFalse(cr.save(self.data,row))
        with self.assertRaises(ValueError):self.add()
    def test_competing_correction(self):
        row=self.add();cr.save(self.data,cr.make_record('A','python_3','2026-01-03',source=row,action='correction'))
        with self.assertRaises(ValueError):cr.save(self.data,cr.make_record('A','python_3','2026-01-04',source=row,action='correction'))
    def test_broken_chain_unknown_id_and_future(self):
        row=self.add()
        for change in [dict(event_id=row['event_id'],record_id='OTHER'),dict(certification_id='other'),dict(student_id=''),dict(exam_date='2099-01-01'),dict(action='bad')]:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):cr.save(self.data,dict(row,**change))
        bad=cr.make_record('A','python_3',None,source=row,action='correction');bad['target_event_id']='missing'
        with self.assertRaises(ValueError):cr.save(self.data,bad)
    def test_other_student_and_unknown_student(self):
        self.add(sid='B');self.assertFalse(self.item('python_3')['passed'])
        self.assertTrue(self.review('UNKNOWN')['errors'])
        with self.assertRaises(ValueError):self.add(sid='UNKNOWN')
    def test_atomic_failure_keeps_records(self):
        row=self.add();p=self.data/'additional_certification_results.csv';before=p.read_bytes()
        with patch.object(cr,'atomic_write',side_effect=OSError('failure')):
            with self.assertRaises(OSError):cr.save(self.data,cr.make_record('A','python_3',None,source=row,action='correction'))
        self.assertEqual(p.read_bytes(),before)
    def test_locked_save(self):
        (self.data/'additional_certification_results.csv.lock').touch()
        with self.assertRaises(ValueError):self.add()
    def test_read_only_no_event_creation(self):
        self.review();self.assertFalse((self.data/'additional_certification_results.csv').exists())
    def test_pdf_only_passed_cards_stamps_and_exam_date(self):
        self.scratch([['A','3','合格','2026-01-02']]);self.add(None)
        data=pdf.generate_pdf(self.review());reader=PdfReader(BytesIO(data));text=self.text(data)
        self.assertEqual(len(reader.pages),1);self.assertIn('CERTIFICATION MAP',text);self.assertIn('Bronze',text);self.assertIn('受験日：2026-01-02',text)
        self.assertNotIn('不合格',text);self.assertNotIn('未達成',text);self.assertNotIn('合格日',text);self.assertNotIn('python_3',text)
        self.assertEqual(text.count('受験日：'),1)
        self.assertIn('Pythonプログラミング能力認定試験',text)
        self.assertEqual(self.stamp_count(data),2)
        for name in ('Entry','Silver','Gold','空欄の項目'):self.assertNotIn(name,text)
    def test_empty_passes_render_no_false_stamp(self):
        data=pdf.generate_pdf(self.review(),created_on=date(2026,1,4));text=self.text(data)
        self.assertEqual(len(PdfReader(BytesIO(data)).pages),1)
        self.assertIn(pdf.EMPTY_MESSAGE,text);self.assertIn('架空 花子',text);self.assertIn('MAP更新日：2026-01-04',text)
        for name in ('受験日：','Entry','Bronze','Silver','Gold','Python','ジュニア','空欄の項目'):self.assertNotIn(name,text)
        self.assertEqual(self.stamp_count(data),0)
    def test_unknown_pdf_id_rejected(self):
        r=self.review();r['items'][0]['certification_id']='unknown'
        with self.assertRaises(PdfError):pdf.generate_pdf(r)
    def test_additional_catalog_paginates(self):
        template=next(r for r in cm.CATALOG if r['certification_id']=='python_3')
        extra=[dict(template,certification_id='fake_'+str(i),name='架空'+str(i),order=max(r['order'] for r in cm.CATALOG)+1+i) for i in range(12)]
        with patch.object(cm,'CATALOG',(*cm.CATALOG,*extra)):
            self.assertEqual(len(PdfReader(BytesIO(pdf.generate_pdf(self.review()))).pages),1)
            for definition in extra:
                cr.save(self.data,cr.make_record('A',definition['certification_id'],'2026-01-02'))
            data=pdf.generate_pdf(self.review());reader=PdfReader(BytesIO(data));self.assertGreater(len(reader.pages),1)
            for p in reader.pages:self.assertIn('架空 花子',p.extract_text());self.assertIn(' / ',p.extract_text())
            text=self.text(data)
            self.assertEqual(self.stamp_count(data),12)
            for definition in extra:self.assertIn(definition['name'],text)
            for name in ('Entry','Bronze','Silver','Gold'):self.assertNotIn(name,text)
    def test_publish_name_collision_rename_and_tech_map_untouched(self):
        self.dest.mkdir();tech=self.dest/'TECH_MAP_架空_花子.pdf';tech.write_bytes(b'old TECH MAP');before=(tech.read_bytes(),tech.stat().st_mtime_ns)
        a=self.publish();b=self.publish('B');self.assertNotEqual(a['path'],b['path']);self.assertEqual(a['path'].name,'CERTIFICATION_MAP_架空_花子.pdf')
        b_before=(b['path'].read_bytes(),b['path'].stat().st_mtime_ns)
        self.add();self.publish();self.assertEqual(b_before,(b['path'].read_bytes(),b['path'].stat().st_mtime_ns));self.assertEqual(before,(tech.read_bytes(),tech.stat().st_mtime_ns))
        (self.data/'students.csv').write_text('student_id,display_name\nA,新名\nB,架空 花子\n');renamed=self.publish();self.assertIn('新名',renamed['path'].name);self.assertTrue(a['path'].exists())
    def test_unmanaged_and_windows_filename_collision(self):
        root=out.output_root(self.data);root.mkdir(parents=True);foreign=root/'CERTIFICATION_MAP_架空_花子.pdf';foreign.write_bytes(b'foreign')
        saved=self.publish();self.assertNotEqual(saved['path'],foreign);self.assertEqual(foreign.read_bytes(),b'foreign')
        path=out.pdf_path(root,'A','A/B:*?<>|');self.assertFalse(any(c in path.name for c in '/:*?<>|'))
    def test_failed_pdf_keeps_old_and_retry_no_records(self):
        self.add();old=self.publish();p=old['path'];before=(p.read_bytes(),p.stat().st_mtime_ns);events=(self.data/'additional_certification_results.csv').read_bytes()
        with patch.object(out,'atomic_bytes',side_effect=PermissionError('open PDF')):
            with self.assertRaisesRegex(ValueError,'PDFを閉じ'):self.publish()
        self.assertEqual(before,(p.read_bytes(),p.stat().st_mtime_ns));self.publish();self.assertEqual(events,(self.data/'additional_certification_results.csv').read_bytes())
    def test_source_change_invalidates_pdf(self):
        self.publish();self.scratch([['A','3','合格','2026-01-03']]);self.assertIsNone(out.current_pdf(self.data,self.review()));self.publish();self.assertIn('2026-01-03',self.text(out.current_pdf(self.data,self.review())['data']))
    def test_cancellation_invalidates_pdf(self):
        row=self.add();self.publish();cr.save(self.data,cr.make_record('A','python_3',None,source=row,action='cancellation'));self.assertIsNone(out.current_pdf(self.data,self.review()))
    def test_generation_race_keeps_old_pdf(self):
        saved=self.publish();p=saved['path'];before=p.read_bytes();generate=out.generate_pdf
        def racing(r):
            data=generate(r);self.scratch([['A','3','合格','2026-01-02']]);return data
        with patch.object(out,'generate_pdf',side_effect=racing):
            with self.assertRaises(ValueError):self.publish()
        self.assertEqual(p.read_bytes(),before)
    def test_signature_other_student_independent(self):
        old=self.review()['signature'];self.add(sid='B');self.assertEqual(old,self.review()['signature'])
    def test_correction_cannot_switch_student_or_exam(self):
        row=self.add()
        for sid,cert in [('B','python_3'),('A','scratch_bronze')]:
            with self.assertRaises(ValueError):cr.make_record(sid,cert,None,source=row,action='correction')
        self.assertEqual(cr.load(self.data/'additional_certification_results.csv').to_dict('records'),[row])

    def test_single_scratch_pass_has_no_python_or_other_grades(self):
        self.scratch([['A','4','合格','2026-01-02']])
        text=self.text(pdf.generate_pdf(self.review()))
        self.assertIn('Entry',text)
        for name in ('Bronze','Silver','Gold','Python'):self.assertNotIn(name,text)
        self.assertEqual(self.stamp_count(pdf.generate_pdf(self.review())),1)

    def test_scratch_pass_order_is_compact_and_not_input_order(self):
        self.scratch([['A','2','合格','2026-01-03'],['A','4','合格','2026-01-02']])
        text=self.text(pdf.generate_pdf(self.review()))
        self.assertLess(text.index('Entry'),text.index('Silver'))
        self.assertNotIn('Bronze',text);self.assertNotIn('Gold',text);self.assertNotIn('Python',text)

    def test_gold_only_pdf_does_not_invent_lower_passes(self):
        self.scratch([['A','1','合格','2026-01-02']])
        text=self.text(pdf.generate_pdf(self.review()))
        self.assertIn('Gold',text)
        for name in ('Entry','Bronze','Silver'):self.assertNotIn(name,text)

    def test_failed_higher_grade_is_not_a_pdf_card(self):
        self.scratch([['A','4','合格','2026-01-01'],['A','3','不合格','2026-01-02'],['A','2','後で登録','2026-01-03']])
        text=self.text(pdf.generate_pdf(self.review()))
        self.assertIn('Entry',text)
        for name in ('Bronze','Silver','Gold','Python'):self.assertNotIn(name,text)

    def test_python_only_pdf_excludes_scratch_category(self):
        self.add(None);text=self.text(pdf.generate_pdf(self.review()))
        self.assertIn('Pythonプログラミング能力認定試験',text)
        self.assertNotIn('ジュニア',text);self.assertNotIn('受験日：',text)
        self.assertEqual(self.stamp_count(pdf.generate_pdf(self.review())),1)

    def test_cancel_last_pass_updates_to_empty_pdf_without_history_loss(self):
        first=self.add();old=self.publish();before=old['path'].read_bytes()
        cancelled=cr.make_record('A','python_3',None,source=first,action='cancellation');cr.save(self.data,cancelled)
        self.assertIsNone(out.current_pdf(self.data,self.review()))
        saved=self.publish();self.assertEqual(saved['path'],old['path'])
        self.assertNotEqual(saved['data'],before);self.assertIn(pdf.EMPTY_MESSAGE,self.text(saved['data']))
        self.assertNotIn('Python',self.text(saved['data']))
        self.assertEqual(cr.load(self.data/'additional_certification_results.csv').to_dict('records'),[first,cancelled])

    def test_legacy_pass_pdf_unknown_date_is_not_filled(self):
        for content,expected in [('student_id,grade,result,pass_date\nA,4,,\n','Entry'),('student_id,grade\nA,3\n','Bronze')]:
            with self.subTest(content=content):
                (self.data/'kentei_results.csv').write_text(content)
                text=self.text(pdf.generate_pdf(self.review()))
                self.assertIn(expected,text);self.assertNotIn('受験日：',text)

    def test_unpassed_items_still_require_complete_valid_catalog(self):
        from copy import deepcopy
        base=self.review()
        for mode in ('missing','duplicate','unknown','invalid_boolean'):
            r=deepcopy(base)
            if mode=='missing':r['items'].pop()
            elif mode=='duplicate':r['items'][-1]=dict(r['items'][0])
            elif mode=='unknown':r['items'][0]['certification_id']='unknown'
            else:r['items'][0]['passed']='false'
            with self.subTest(mode=mode):
                with self.assertRaises(PdfError):pdf.generate_pdf(r)

    def test_tech_map_empty_output_still_stops(self):
        import tech_map_pdf as tp
        document=dict(student_display_name='架空 花子',created_on='2026-01-04',items=[],notices=[])
        with self.assertRaises(PdfError):tp.generate_pdf(document)
        with self.assertRaises(PdfError):tp.render_cards(document)

    def test_old_output_version_requires_update_and_retains_ownership(self):
        from tech_map_pdf import render_cards
        self.scratch([['A','4','合格','2026-01-02']]);r=self.review()
        # Construct the old five-card layout without touching any existing PDF.
        items=[dict(technology_id=i['certification_id'],technology_display_name=i['name'],
                    display_order=i['order'],icon_key=i['icon'],category=i['category'],
                    description=i['description'],display_status='合格' if i['passed'] else '',
                    milestone_event_date=i['exam_date']) for i in r['items'] if i['certification_id'] in
               ('scratch_entry','scratch_bronze','scratch_silver','scratch_gold','python_3')]
        old_bytes=render_cards(dict(student_display_name=r['student_display_name'],created_on='2026-01-04',
                                   items=items,notices=[]),title='CERTIFICATION MAP')
        meta=dict(kind='certification',student_key=out.student_key('A'),signature=r['signature'],digest=hashlib.sha256(old_bytes).hexdigest())
        root=out.output_root(self.data);root.mkdir(parents=True)
        path=out.pdf_path(root,'A',r['student_display_name'])
        for version in (None,'another_output_version'):
            old_meta=dict(meta)
            if version is not None:old_meta['output_version']=version
            path.write_bytes(old_bytes+out.MARKER+json.dumps(old_meta).encode()+b'\n')
            before=(path.read_bytes(),path.stat().st_mtime_ns)
            self.assertIsNone(out.current_pdf(self.data,r));self.assertEqual(before,(path.read_bytes(),path.stat().st_mtime_ns))
            self.assertEqual(out.pdf_path(root,'A',r['student_display_name']),path)
            with patch.object(out,'generate_pdf',side_effect=PdfError('synthetic failure')):
                with self.assertRaises(PdfError):self.publish()
            self.assertEqual(before,(path.read_bytes(),path.stat().st_mtime_ns))
        updated=self.publish();self.assertEqual(updated['path'],path)
        self.assertEqual(out.metadata(path)['output_version'],pdf.OUTPUT_VERSION)
        self.assertIsNotNone(out.current_pdf(self.data,r))
        self.assertNotIn('Python',self.text(updated['data']));self.assertNotIn('Bronze',self.text(updated['data']))

    def test_generation_failure_keeps_pdf_and_all_records(self):
        self.add();saved=self.publish();p=saved['path'];before=(p.read_bytes(),p.stat().st_mtime_ns)
        records={q.name:(q.read_bytes(),q.stat().st_mtime_ns) for q in self.data.glob('*.csv')}
        with patch.object(out,'generate_pdf',side_effect=PdfError('synthetic failure')):
            with self.assertRaises(PdfError):self.publish()
        self.assertEqual(before,(p.read_bytes(),p.stat().st_mtime_ns))
        self.assertEqual(records,{q.name:(q.read_bytes(),q.stat().st_mtime_ns) for q in self.data.glob('*.csv')})
        self.publish();self.assertEqual(records,{q.name:(q.read_bytes(),q.stat().st_mtime_ns) for q in self.data.glob('*.csv')})

    def test_pken_catalog_ids_and_additional_source(self):
        definitions=cm.catalog();ids=[r['certification_id'] for r in definitions]
        self.assertEqual(ids,['scratch_entry','scratch_bronze','scratch_silver','scratch_gold','python_3','pken_3','pken_2'])
        for key,grade in [('pken_3','3'),('pken_2','2')]:
            row=next(r for r in definitions if r['certification_id']==key)
            self.assertEqual((row['source'],row['category'],row['grade'],row['name']),('additional','P検',grade,grade+'級'))

    def test_pken_two_only_never_infers_three(self):
        cr.save(self.data,cr.make_record('A','pken_2',None))
        self.assertFalse(self.item('pken_3')['passed']);self.assertFalse(self.item('python_3')['passed'])
        data=self.publish()['data'];text=self.text(data)
        self.assertIn('P検',text);self.assertIn('2級',text)
        for excluded in ('3級','Python','Scratch','受験日：','pken_2'):self.assertNotIn(excluded,text)
        self.assertEqual(self.stamp_count(data),1)

    def test_pken_each_grade_correction_cancellation_and_pdf(self):
        scratch=self.data/'kentei_results.csv';before=(scratch.read_bytes(),scratch.stat().st_mtime_ns)
        for key in ('pken_3','pken_2'):
            with self.subTest(certification=key):
                first=cr.make_record('A',key,'2026-01-02');cr.save(self.data,first)
                self.assertIn('受験日：2026-01-02',self.text(self.publish()['data']))
                corrected=cr.make_record('A',key,'2026-01-03',source=first,action='correction');cr.save(self.data,corrected)
                self.assertIsNone(out.current_pdf(self.data,self.review()))
                text=self.text(self.publish()['data']);self.assertIn('受験日：2026-01-03',text);self.assertNotIn('受験日：2026-01-02',text)
                cancelled=cr.make_record('A',key,None,source=corrected,action='cancellation');cr.save(self.data,cancelled)
                self.assertFalse(self.item(key)['passed'])
                text=self.text(self.publish()['data']);self.assertIn(pdf.EMPTY_MESSAGE,text);self.assertNotIn('P検',text)
                history=[r for r in cr.load(self.data/'additional_certification_results.csv').to_dict('records') if r['record_id']==first['record_id']]
                self.assertEqual(history,[first,corrected,cancelled])
        self.assertEqual(before,(scratch.read_bytes(),scratch.stat().st_mtime_ns))

    def test_pken_duplicate_guard_and_other_results_independent(self):
        self.scratch([['A','3','合格','2026-01-02']]);python=self.add()
        b=cr.make_record('B','pken_2','2026-01-02');cr.save(self.data,b);saved_b=self.publish('B')
        before=(saved_b['path'].read_bytes(),saved_b['path'].stat().st_mtime_ns)
        first=cr.make_record('A','pken_3','2026-01-02');cr.save(self.data,first)
        self.assertFalse(cr.save(self.data,first))
        with self.assertRaises(ValueError):cr.save(self.data,cr.make_record('A','pken_3','2026-01-03'))
        cr.save(self.data,cr.make_record('A','pken_2','2026-01-03'))
        data=self.publish()['data'];self.assertEqual(self.stamp_count(data),4)
        for key in ('scratch_bronze','python_3','pken_3','pken_2'):self.assertTrue(self.item(key)['passed'])
        self.assertEqual(self.item('python_3')['records'],[python])
        self.assertEqual(before,(saved_b['path'].read_bytes(),saved_b['path'].stat().st_mtime_ns))

    def test_catalog_extension_marks_old_pdf_stale_without_changing_records(self):
        self.add();path=self.data/'additional_certification_results.csv';before=(path.read_bytes(),path.stat().st_mtime_ns)
        previous=tuple(r for r in cm.CATALOG if not r['certification_id'].startswith('pken_'))
        with patch.object(cm,'CATALOG',previous):old=self.publish()
        old_file=(old['path'].read_bytes(),old['path'].stat().st_mtime_ns)
        self.assertIsNone(out.current_pdf(self.data,self.review()))
        self.assertEqual(old_file,(old['path'].read_bytes(),old['path'].stat().st_mtime_ns))
        updated=self.publish();self.assertEqual(updated['path'],old['path']);self.assertNotIn('P検',self.text(updated['data']))
        self.assertEqual(before,(path.read_bytes(),path.stat().st_mtime_ns))
