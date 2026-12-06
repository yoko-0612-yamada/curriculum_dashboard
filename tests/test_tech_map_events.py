"""Explicit event storage/chain safety, using only temporary synthetic data."""
import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import pandas as pd
import tech_map_events as ev
import tech_map_settings as settings
from tech_map_events_ui import validate_context

class EventTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.path=self.root/'tech_map_events.csv'
        pd.DataFrame([{'student_id':'A'},{'student_id':'B'}]).to_csv(self.root/'students.csv',index=False)
    def row(self,**kw):
        args=dict(student_id='A',technology_id='python',milestone='experienced',event_date='2026-01-01',criteria_version='python_criteria_draft_v1')
        args.update(kw);return ev.make_event(**args)
    def save(self,row):return ev.save(self.path,row,lambda r:validate_context(self.root,r))
    def change(self,row,**kw):return self.row(source=row,event_type='correction',reason='入力ミス',**kw)
    def invalidate(self,row):return self.row(source=row,event_type='invalidation',reason='誤登録')
    def test_missing_file_not_created(self):
        self.assertTrue(ev.load(self.path).empty);self.assertFalse(self.path.exists())
    def test_experienced_round_trip(self):
        r=self.row();self.assertTrue(self.save(r));self.assertEqual(ev.load(self.path).iloc[0].to_dict(),r)
    def test_intro_no_automatic_experienced(self):
        self.save(self.row(milestone='intro_completed'));df=ev.load(self.path)
        self.assertEqual(len(df),1);self.assertEqual(ev.aggregate(df,'A','python')['display_status'],'入門クリア')
    def test_aggregate_precedence_and_no_record(self):
        a=self.row();self.save(a);b=self.row(milestone='intro_completed');self.save(b)
        self.assertEqual(ev.aggregate(ev.load(self.path),'A','python')['milestone'],'intro_completed')
        self.save(self.invalidate(b));self.assertEqual(ev.aggregate(ev.load(self.path),'A','python')['milestone'],'experienced')
        self.save(self.invalidate(a));self.assertIsNone(ev.aggregate(ev.load(self.path),'A','python')['milestone'])
    def test_labels_not_persisted_and_can_change(self):
        self.save(self.row());raw=self.path.read_bytes()
        self.assertNotIn('学んだ',raw.decode())
        with patch.dict(ev.MILESTONE_LABELS,experienced='体験した'):
            self.assertEqual(ev.aggregate(ev.load(self.path),'A','python')['display_status'],'体験した')
        self.assertEqual(raw,self.path.read_bytes())
    def test_duplicate_milestone(self):
        self.save(self.row())
        with self.assertRaisesRegex(ValueError,'すでに有効'):self.save(self.row(event_date='2026-02-01'))
    def test_other_student_and_technology_independent(self):
        for kwargs in [{},{'student_id':'B'},{'technology_id':'scratch'}]:self.save(self.row(**kwargs))
        self.assertEqual(len(ev.load(self.path)),3)
    def test_corrections_keep_original_chain_and_versions(self):
        a=self.row(note='最初');self.save(a);b=self.change(a,note='訂正',event_date='2026-02-01');self.save(b)
        c=self.change(b,note='再訂正');self.save(c);df=ev.load(self.path)
        self.assertEqual(df.iloc[0].to_dict(),a);self.assertEqual(c['record_id'],a['record_id'])
        self.assertEqual(c['target_event_id'],b['event_id']);self.assertEqual(c['criteria_version'],a['criteria_version'])
        self.assertEqual(ev.aggregate(df,'A','python')['active_records'][0]['note'],'再訂正')
    def test_correction_reason_required(self):
        a=self.row()
        with self.assertRaises(ValueError):self.row(source=a,event_type='correction')
    def test_identity_milestone_and_version_changes_rejected(self):
        a=self.row();self.save(a)
        for key,value in [('student_id','B'),('technology_id','scratch'),('milestone','intro_completed'),('criteria_version','other'),('mapping_version','fake')]:
            b=self.change(a);b[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.save(b)
    def test_invalidation_preserves_all_and_never_revives(self):
        a=self.row();self.save(a);b=self.change(a);self.save(b);c=self.invalidate(b);self.save(c)
        df=ev.load(self.path);self.assertEqual(len(df),3);self.assertEqual(df.iloc[0].to_dict(),a)
        self.assertEqual(ev.aggregate(df,'A','python')['active_records'],[])
        with self.assertRaises(ValueError):self.save(self.change(b))
        with self.assertRaises(ValueError):self.save(self.invalidate(c))
    def test_invalidation_reason_required(self):
        with self.assertRaises(ValueError):self.row(source=self.row(),event_type='invalidation')
    def test_can_record_again_after_invalidation(self):
        a=self.row();self.save(a);self.save(self.invalidate(a));self.save(self.row())
        self.assertEqual(len(ev.aggregate(ev.load(self.path),'A','python')['active_records']),1)
    def test_invalid_types_milestone_technology_student(self):
        for key,value in [('event_type','delete'),('milestone','learning'),('technology_id','unknown'),('student_id','')]:
            row=self.row();row[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.save(row)
    def test_unknown_student(self):
        with self.assertRaisesRegex(ValueError,'生徒ID'):self.save(self.row(student_id='UNKNOWN'))
    def test_duplicate_event_id_different_payload(self):
        a=self.row();self.save(a);a['note']='changed'
        with self.assertRaises(ValueError):self.save(a)
    def test_identical_request_idempotent(self):
        a=self.row();self.save(a);before=(self.path.read_bytes(),self.path.stat().st_mtime_ns)
        self.assertFalse(self.save(a));self.assertEqual(before,(self.path.read_bytes(),self.path.stat().st_mtime_ns))
    def test_invalid_target(self):
        a=self.row();self.save(a);b=self.change(a);b['target_event_id']='missing'
        with self.assertRaises(ValueError):self.save(b)
    def test_branch_conflict(self):
        a=self.row();self.save(a);self.save(self.change(a))
        with self.assertRaisesRegex(ValueError,'競合'):self.save(self.change(a))
    def test_cycle_and_branch_on_load(self):
        a=self.row();b=self.change(a);c=self.change(a)
        for rows in [[b,a],[a,b,c],[a,a]]:
            pd.DataFrame(rows,columns=ev.COLS).to_csv(self.path,index=False)
            with self.assertRaises(ValueError):ev.load(self.path)
        b['target_event_id']=b['event_id']
        pd.DataFrame([a,b],columns=ev.COLS).to_csv(self.path,index=False)
        with self.assertRaises(ValueError):ev.load(self.path)
    def test_invalid_task_json(self):
        for raw in ['broken','{}','[1]','[null]','["T","T"]']:
            a=self.row();a['source_task_ids']=raw
            with self.subTest(raw=raw),self.assertRaises(ValueError):self.save(a)
    def test_source_context_and_personal_tasks(self):
        pd.DataFrame([{'course_id':'C'}]).to_csv(self.root/'curriculum_courses.csv',index=False)
        pd.DataFrame([dict(course_id='C',task_id=t,student_id=s) for t,s in [('T',''),('A1','A'),('B1','B')]]).to_csv(self.root/'curriculum_tasks.csv',index=False)
        self.save(self.row(source_course_id='C',source_task_ids=['T','A1']))
        for task in ['B1','missing']:
            with self.assertRaises(ValueError):self.save(self.row(milestone='intro_completed',source_course_id='C',source_task_ids=[task]))
    def test_japanese_newlines_quotes(self):
        note='「こんにちは」\n"作品",できた';self.save(self.row(note=note));self.assertEqual(ev.load(self.path).iloc[0].note,note)
    def test_malformed_csv_stops_save(self):
        for raw in ['', 'wrong\n', '"broken']:
            self.path.write_text(raw);before=self.path.read_bytes()
            with self.assertRaises(ValueError):self.save(self.row())
            self.assertEqual(self.path.read_bytes(),before)
    def test_backup_failure_preserves_file(self):
        a=self.row();self.save(a);before=self.path.read_bytes()
        with patch.object(ev,'backup',side_effect=OSError('backup failure')),self.assertRaises(OSError):self.save(self.change(a))
        self.assertEqual(before,self.path.read_bytes());self.assertFalse(self.path.with_suffix('.csv.lock').exists())
    def test_replace_failure_preserves_file(self):
        a=self.row();self.save(a);before=self.path.read_bytes()
        with patch.object(ev.os,'replace',side_effect=OSError('replace failure')),self.assertRaises(OSError):self.save(self.change(a))
        self.assertEqual(before,self.path.read_bytes());self.assertFalse(list(self.root.glob('.tech_map_events*')))
    def test_backup_contains_original(self):
        a=self.row();self.save(a);before=self.path.read_bytes();self.save(self.change(a))
        self.assertEqual(next(self.root.glob('*.bak_*')).read_bytes(),before)
    def test_lock_excludes_other_writer(self):
        lock=self.path.with_suffix('.csv.lock');lock.touch()
        with self.assertRaises(ValueError):self.save(self.row())
        self.assertTrue(lock.exists());self.assertFalse(self.path.exists())
    def test_readback_failure_retry_same_id(self):
        a=self.row();real=ev.load;calls=[]
        def load(path):
            calls.append(1)
            if len(calls)==2:raise ValueError('verification failed')
            return real(path)
        with patch.object(ev,'load',side_effect=load),self.assertRaises(ValueError):self.save(a)
        self.assertFalse(self.save(a));self.assertEqual(len(ev.load(self.path)),1)
    def test_configuration_rename_hide_does_not_touch_events(self):
        self.save(self.row());before=(self.path.read_bytes(),self.path.stat().st_mtime_ns)
        c=settings.default_config();p=self.root/'tech_map_config'/'display.json'
        for t in c['technologies']:t['include']=False;t['display_name']='変更名'
        settings.save(p,c,None)
        self.assertEqual(before,(self.path.read_bytes(),self.path.stat().st_mtime_ns));self.assertEqual(ev.aggregate(ev.load(self.path),'A','python')['milestone'],'experienced')
    def test_retired_student_keeps_history_and_can_correct(self):
        pd.DataFrame([dict(student_id='A',is_active='false',leave_date='2020-01-01')]).to_csv(self.root/'students.csv',index=False)
        a=self.row();self.save(a);self.save(self.change(a));self.save(self.invalidate(ev.load(self.path).iloc[-1].to_dict()))
        self.assertEqual(len(ev.load(self.path)),3)
    def test_missing_master_stops_new_save(self):
        (self.root/'students.csv').unlink()
        with self.assertRaises(ValueError):self.save(self.row())
    def test_future_date_and_invalid_dates(self):
        with self.assertRaises(ValueError):self.save(self.row(event_date='2999-01-01'))
        with self.assertRaises(ValueError):self.row(event_date='not-date')
