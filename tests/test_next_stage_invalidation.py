"""Session-wide invalidation, using only temporary synthetic records."""
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
import next_stage as ns
from . import test_next_stage as phase1
from . import test_next_stage_corrections as phase2

class InvalidationTests(unittest.TestCase):
    def setUp(self):
        self.f=phase2.CorrectionTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.path=self.f.path;self.original=self.f.original
    def save(self,row):return self.f.f.save(row)
    def event(self,source=None,id='event1'):
        return ns.make_invalidation(source or self.original,'別生徒へ誤登録',id)
    def test_invalidate_preserves_original_metadata(self):
        e=self.event();self.save(e);d=ns.load(self.path)
        self.assertEqual(len(d),2);self.assertEqual(d.iloc[0].to_dict(),self.original)
        self.assertTrue(ns.history(d,'A').empty)
        self.assertEqual(d.iloc[-1].to_dict(),e)
        self.assertEqual(e['correction_reason'],'別生徒へ誤登録');self.assertTrue(e['recorded_at'])
        self.assertEqual(e['session_id'],self.original['session_id'])
    def test_entire_correction_chain_excluded(self):
        a=self.f.correction();self.save(a);b=self.f.correction(a,'c2');self.save(b)
        before=ns.load(self.path).to_dict('records');self.save(self.event(b));d=ns.load(self.path)
        self.assertEqual(d.iloc[:-1].to_dict('records'),before)
        self.assertTrue(ns.history(d,'A').empty)
        self.assertEqual(ns.correction_history(d,'r1').response_id.tolist(),['r1','c1','c2'])
    def test_latest_falls_back(self):
        newer=self.f.f.row('r2');self.save(newer);self.save(self.event(newer))
        self.assertEqual(ns.history(ns.load(self.path),'A').iloc[0].response_id,'r1')
    def test_old_invalidation_does_not_change_latest(self):
        newer=self.f.f.row('r2');self.save(newer);self.save(self.event())
        self.assertEqual(ns.history(ns.load(self.path),'A').iloc[0].response_id,'r2')
    def test_duplicate_request_idempotent(self):
        e=self.event();self.save(e);before=self.path.read_bytes()
        self.assertFalse(self.save(e));self.assertEqual(before,self.path.read_bytes())
    def test_second_event_rejected(self):
        self.save(self.event());before=self.path.read_bytes()
        with self.assertRaises(ValueError):self.save(self.event(id='other'))
        self.assertEqual(before,self.path.read_bytes())
    def test_correction_after_invalidation_rejected(self):
        self.save(self.event());before=self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'無効化'):self.save(self.f.correction())
        self.assertEqual(before,self.path.read_bytes())
    def test_other_student_untouched(self):
        other=self.f.f.row('b1','B');self.save(other);self.save(self.event())
        self.assertEqual(ns.history(ns.load(self.path),'B').iloc[0].to_dict(),other)
    def test_retired_student_allowed(self):
        ns.save(self.path,self.event(),lambda:set(),self.f.f.writer)
        self.assertTrue(ns.history(ns.load(self.path),'A').empty)
    def test_unknown_student_session_target_rejected(self):
        for key,value in [('student_id','UNKNOWN'),('session_id','UNKNOWN'),('supersedes_response_id','UNKNOWN')]:
            e=self.event();e[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.save(e)
    def test_reason_required(self):
        e=self.event();e['correction_reason']=' '
        with self.assertRaises(ValueError):self.save(e)
    def test_corrupt_csv_not_absent(self):
        self.path.write_text('broken');before=(self.path.read_bytes(),self.path.stat().st_mtime_ns)
        with self.assertRaises(ValueError):self.save(self.event())
        self.assertEqual(before,(self.path.read_bytes(),self.path.stat().st_mtime_ns))
    def test_backup_failure_stops(self):
        before=self.path.read_bytes();op=Path.open
        def fail(p,*a,**kw):
            if '.bak_' in p.name:raise OSError('backup')
            return op(p,*a,**kw)
        with patch.object(Path,'open',fail),self.assertRaises(OSError):self.save(self.event())
        self.assertEqual(before,self.path.read_bytes())
    def test_correction_since_confirmation_conflicts(self):
        stale=self.event();self.save(self.f.correction());before=self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'再読込'):self.save(stale)
        self.assertEqual(before,self.path.read_bytes())
    def test_invalid_event_payload_stops(self):
        for key,value in [('q1_answers','[]'),('answered_date','2024-01-01'),('schema_version','unknown')]:
            e=self.event();e[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.save(e)
    def test_lock_and_writer_failure(self):
        lock=self.path.with_suffix('.csv.lock');lock.touch()
        with self.assertRaises(ValueError):self.save(self.event())
        lock.unlink();before=self.path.read_bytes()
        with self.assertRaises(OSError):
            ns.save(self.path,self.event(),lambda:set(),lambda *a: (_ for _ in ()).throw(OSError('write')))
        self.assertEqual(before,self.path.read_bytes());self.assertFalse(lock.exists())
    def test_corrupt_post_event_chain_stops_load(self):
        self.save(self.event());d=ns.load(self.path)
        d=pd.concat([d,pd.DataFrame([self.f.correction()])],ignore_index=True)
        d.to_csv(self.path,index=False)
        with self.assertRaises(ValueError):ns.load(self.path)

class InvalidationUiTests(unittest.TestCase):
    def setUp(self):
        self.f=phase2.CorrectionUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.path=self.f.path
    def open(self):
        a=self.f.f.launch();a.button(key='ns_invalidate_r1').click().run()
        req=a.session_state['next_stage_invalidate_DEMO001']
        return a,'ns_invalidate_confirm_'+req['event_id']
    def test_confirm_reason_and_archive(self):
        a,pre=self.open();self.assertEqual(len(ns.load(self.path)),1)
        self.assertTrue(a.button(key=pre+'_save').disabled)
        a.text_input(key=pre+'_reason').set_value('誤操作');a.checkbox(key=pre+'_confirm').check().run()
        a.button(key=pre+'_save').click().run();self.assertFalse(a.exception)
        self.assertEqual(len(ns.load(self.path)),2)
        self.assertFalse(any(str(b.key).startswith(('ns_correct_','ns_invalidate_r')) for b in a.button))
        self.assertTrue(any(e.label=='無効化された記録を見る' for e in a.expander))
        self.assertTrue(any('誤操作' in x.value for x in a.text))
    def test_corrected_chain_archive(self):
        original=self.f.original;c=dict(original,response_id='c1',supersedes_response_id='r1',correction_reason='修正',q4_memo='訂正内容')
        pd.DataFrame([original,c],columns=ns.COLS).to_csv(self.path,index=False)
        a=self.f.f.launch();a.button(key='ns_invalidate_c1').click().run()
        pre='ns_invalidate_confirm_'+a.session_state['next_stage_invalidate_DEMO001']['event_id']
        a.text_input(key=pre+'_reason').set_value('二重登録');a.checkbox(key=pre+'_confirm').check().run()
        a.button(key=pre+'_save').click().run();self.assertFalse(a.exception)
        self.assertTrue(any(e.label=='訂正履歴を見る' for e in a.expander))
        self.assertTrue(any(t.value=='訂正内容' for t in a.text))
        self.assertTrue(any(t.value=='元メモ' for t in a.text))
    def test_stale_confirmation_and_hidden_stale_editor(self):
        a,pre=self.open()
        e=ns.make_invalidation(self.f.original,'他の操作','event_other')
        pd.DataFrame([self.f.original,e],columns=ns.COLS).to_csv(self.path,index=False)
        a.session_state['next_stage_edit_DEMO001']=self.f.original
        a.text_input(key=pre+'_reason').set_value('競合');a.checkbox(key=pre+'_confirm').check().run()
        before=self.path.read_bytes();a.button(key=pre+'_save').click().run()
        self.assertTrue(any('再読込' in x.value for x in a.error))
        self.assertEqual(before,self.path.read_bytes())
        self.assertFalse(any(b.label=='訂正を保存' for b in a.button))
