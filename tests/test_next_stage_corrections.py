import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
import json
import next_stage as ns
from . import test_next_stage as phase1

class CorrectionTests(unittest.TestCase):
    def setUp(self):
        self.f=phase1.NextStageTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.path=self.f.path
        self.original=self.f.row();self.original['answered_date']='2025-01-01';self.f.save(self.original)
    def correction(self,source=None,id='c1'):
        r=dict(source or self.original)
        r.update(response_id=id,supersedes_response_id=r['response_id'],correction_reason='入力ミス',recorded_at='2026-01-01T12:00:00')
        return r
    def test_chain_and_original_preserved(self):
        a=self.correction();self.f.save(a);b=self.correction(a,'c2');self.f.save(b)
        d=ns.load(self.path)
        self.assertEqual(d.iloc[0].to_dict(),self.original)
        self.assertEqual(d.session_id.nunique(),1)
        self.assertEqual(d.response_id.tolist(),['r1','c1','c2'])
        self.assertEqual(d.supersedes_response_id.tolist(),['','r1','c1'])
        self.assertEqual(ns.history(d,'A').response_id.tolist(),['c2'])
        self.assertEqual(len(ns.correction_history(d,'r1')),3)
    def test_old_correction_does_not_reorder_conversations(self):
        newer=self.f.row('r2');newer['answered_date']='2025-02-01';self.f.save(newer)
        self.f.save(self.correction())
        self.assertEqual(ns.history(ns.load(self.path),'A').response_id.tolist(),['r2','c1'])
    def test_answered_date_correction_changes_order(self):
        newer=self.f.row('r2');newer['answered_date']='2025-02-01';self.f.save(newer)
        c=self.correction();c['answered_date']='2025-03-01';self.f.save(c)
        self.assertEqual(ns.history(ns.load(self.path),'A').iloc[0].response_id,'c1')
    def test_all_answers_levels_and_memos(self):
        c=self.correction()
        for q,aid,level in [('q1','python',0),('q2','game',3),('q3','self_research',None)]:
            c[q+'_status']='answered';c[q+'_answers']=json.dumps([dict(answer_id=aid,interest_level=level)])
        c.update(q4_status='answered',q4_memo='作品\n「ゲーム」',q5_status='answered',q5_memo='挑戦',teacher_memo='補足')
        self.f.save(c);self.assertEqual(ns.load(self.path).iloc[-1].to_dict(),c)
    def test_reason_required(self):
        c=self.correction();c['correction_reason']='  '
        with self.assertRaises(ValueError):self.f.save(c)
    def test_mixed_undecided_rejected(self):
        c=self.correction();c.update(q1_status='answered',q1_answers='[{"answer_id":"python","interest_level":0},{"answer_id":"undecided","interest_level":null}]')
        with self.assertRaises(ValueError):self.f.save(c)
    def test_explicit_status_preserved(self):
        c=self.correction();c.update(q1_status='unanswered',q4_status='not_asked');self.f.save(c)
        self.assertEqual(ns.load(self.path).iloc[-1].q1_status,'unanswered')
        c=self.correction(c,'c2');c['q4_status']='answered'
        with self.assertRaises(ValueError):self.f.save(c)
    def test_stale_target_conflict(self):
        self.f.save(self.correction());before=self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'再読込'):self.f.save(self.correction(id='other'))
        self.assertEqual(before,self.path.read_bytes())
    def test_idempotent_correction_retry(self):
        c=self.correction();self.f.save(c);before=self.path.read_bytes()
        self.assertFalse(self.f.save(c));self.assertEqual(before,self.path.read_bytes())
    def test_cross_student_session_and_missing_target_rejected(self):
        for key,value in [('student_id','B'),('session_id','other'),('supersedes_response_id','missing')]:
            c=self.correction();c[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.f.save(c)
    def test_retired_student_correction(self):
        ns.save(self.path,self.correction(),lambda:set(),self.f.writer)
        self.assertEqual(len(ns.load(self.path)),2)
    def test_corrupt_read_stops_correction(self):
        self.path.write_text('broken');before=self.path.read_bytes()
        with self.assertRaises(ValueError):self.f.save(self.correction())
        self.assertEqual(before,self.path.read_bytes())
    def test_backup_failure_stops_correction(self):
        before=self.path.read_bytes();original=Path.open
        def fail(p,*a,**kw):
            if '.bak_' in p.name:raise OSError('backup')
            return original(p,*a,**kw)
        with patch.object(Path,'open',fail),self.assertRaises(OSError):self.f.save(self.correction())
        self.assertEqual(before,self.path.read_bytes())
    def test_invalid_chains_fail_closed(self):
        for change in ['branch','cycle','duplicate','orphan']:
            a=self.correction();b=self.correction(a,'c2')
            if change=='branch':b['supersedes_response_id']='r1'
            if change=='cycle':a['supersedes_response_id']='c2'
            if change=='duplicate':b['response_id']='c1'
            if change=='orphan':b['supersedes_response_id']='missing'
            pd.DataFrame([self.original,a,b],columns=ns.COLS).to_csv(self.path,index=False)
            with self.subTest(change=change),self.assertRaises(ValueError):ns.load(self.path)

class CorrectionUiTests(unittest.TestCase):
    def setUp(self):
        self.f=phase1.NextStageUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.path=self.f.f.data/'next_stage_responses.csv'
        r=phase1.NextStageTests().row(sid='DEMO001');r.update(q1_status='answered',q1_answers='[{"answer_id":"python","interest_level":0}]',q4_status='answered',q4_memo='元メモ')
        self.original=r
        pd.DataFrame([r],columns=ns.COLS).to_csv(self.path,index=False)
    def open(self):
        self.at=self.f.launch();self.at.button(key='ns_correct_r1').click().run()
        self.assertFalse(self.at.exception)
        return 'ns_DEMO001_'+self.at.session_state['next_stage_edit_token_r1']+'_'
    def test_prefill_save_history_and_second_correction(self):
        pre=self.open();a=self.at
        self.assertEqual(a.multiselect(key=pre+'q1answers').value,['python'])
        self.assertEqual(a.selectbox(key=pre+'q1python').value,0)
        self.assertEqual(a.text_area(key=pre+'q4memo').value,'元メモ')
        a.text_input(key=pre+'reason').set_value('メモ修正')
        a.text_area(key=pre+'q4memo').set_value('訂正メモ')
        a.checkbox(key=pre+'confirm').check().run()
        a.button(key=pre+'save').click().run();self.assertFalse(a.exception)
        d=ns.load(self.path);self.assertEqual(len(d),2);self.assertEqual(d.iloc[0].to_dict(),self.original)
        self.assertTrue(any(x.label=='訂正履歴を見る' for x in a.expander))
        a.button(key='ns_correct_'+d.iloc[-1].response_id).click().run()
        self.assertFalse(a.exception)
        self.assertTrue(any(x.value=='訂正メモ' for x in a.text_area))
    def test_retired_can_correct(self):
        self.f.f.write('students.csv',[dict(student_id='DEMO001',display_name='架空',is_active='false',join_date='2020-01-01',leave_date='2020-12-31')])
        pre=self.open();a=self.at
        a.text_input(key=pre+'reason').set_value('確認');a.checkbox(key=pre+'confirm').check().run()
        a.button(key=pre+'save').click().run();self.assertFalse(a.exception);self.assertEqual(len(ns.load(self.path)),2)
    def test_ui_conflict_preserves_draft_and_file(self):
        pre=self.open();a=self.at
        newer=dict(self.original,response_id='other',supersedes_response_id='r1',correction_reason='別の訂正')
        pd.DataFrame([self.original,newer],columns=ns.COLS).to_csv(self.path,index=False)
        before=self.path.read_bytes()
        a.text_input(key=pre+'reason').set_value('競合');a.checkbox(key=pre+'confirm').check().run()
        a.button(key=pre+'save').click().run()
        self.assertTrue(any('再読込' in x.value for x in a.error));self.assertEqual(before,self.path.read_bytes())
