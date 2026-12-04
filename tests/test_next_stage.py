import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from datetime import date,datetime
import json
import pandas as pd
import next_stage as ns
from .support import RegressionCase

class NextStageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'next_stage_responses.csv'
        harness=RegressionCase();harness.setUp();self.addCleanup(harness.doCleanups)
        harness.ns['clear_csv_cache']=lambda:None
        self.writer=harness.ns['write_csv_atomic']
    def row(self,id='r1',sid='A'):
        r=dict.fromkeys(ns.COLS,'')
        r.update(response_id=id,session_id=id,student_id=sid,answered_date=date.today().isoformat(),recorded_at=datetime.now().isoformat(),questionnaire_version=ns.VERSION,schema_version='1')
        for q in ns.QUESTIONS:r[q+'_status']='not_asked';r[q+'_answers']='[]'
        for q in ns.FREE:r[q+'_status']='unanswered'
        return r
    def save(self,r):return ns.save(self.path,r,lambda:{'A','B'},self.writer)
    def test_new_and_empty_file(self):
        self.assertFalse(self.path.exists());self.assertTrue(ns.load(self.path).empty)
        pd.DataFrame(columns=ns.COLS).to_csv(self.path,index=False)
        self.save(self.row());self.assertEqual(len(ns.load(self.path)),1)
    def test_json_multiple_zero_null(self):
        r=self.row();r['q1_status']='answered';r['q1_answers']=json.dumps([dict(answer_id='python',interest_level=0),dict(answer_id='unity',interest_level=None)])
        self.save(r);self.assertEqual(json.loads(ns.load(self.path).iloc[0].q1_answers),json.loads(r['q1_answers']))
    def test_undecided(self):
        r=self.row();r['q2_status']='answered';r['q2_answers']='[{"answer_id":"undecided","interest_level":null}]';self.save(r)
    def test_mixed_undecided_rejected(self):
        r=self.row();r['q1_status']='answered';r['q1_answers']='[{"answer_id":"python","interest_level":3},{"answer_id":"undecided","interest_level":null}]'
        with self.assertRaises(ValueError):self.save(r)
        self.assertFalse(self.path.exists())
    def test_states_distinct(self):
        r=self.row();self.save(r);saved=ns.load(self.path).iloc[0]
        self.assertEqual(saved.q1_status,'not_asked');self.assertEqual(saved.q4_status,'unanswered')
    def test_same_day_history_latest_and_backup(self):
        a=self.row();self.save(a);original=self.path.read_bytes()
        b=self.row('r2');self.save(b)
        self.assertEqual(ns.history(ns.load(self.path),'A').iloc[0].response_id,'r2')
        self.assertEqual(len(ns.load(self.path)),2)
        self.assertEqual(next(self.path.parent.glob('*.bak_*')).read_bytes(),original)
    def test_memos_roundtrip(self):
        r=self.row();r.update(q4_status='answered',q4_memo='日本語\n"ゲーム,作りたい"',teacher_memo='先生の補足')
        self.save(r);self.assertEqual(ns.load(self.path).iloc[0].to_dict(),r)
    def test_invalid_ids_levels_and_status(self):
        for field,value in [('student_id',''),('q1_status',''),('schema_version','2'),('q1_answers','not-json')]:
            r=self.row();r[field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):self.save(r)
        for aid,level in [('bad',1),('python',4),('python',True)]:
            r=self.row();r['q1_status']='answered';r['q1_answers']=json.dumps([dict(answer_id=aid,interest_level=level)])
            with self.assertRaises(ValueError):self.save(r)
    def test_unknown_student(self):
        with self.assertRaises(ValueError):self.save(self.row(sid='UNKNOWN'))
        self.assertFalse(self.path.exists())
    def test_corrupt_file_unchanged(self):
        for raw in [b'',b'wrong\n',b'"unterminated']:
            self.path.write_bytes(raw);before=(self.path.read_bytes(),self.path.stat().st_mtime_ns)
            with self.assertRaises(ValueError):self.save(self.row())
            self.assertEqual(before,(self.path.read_bytes(),self.path.stat().st_mtime_ns))
    def test_duplicate_is_idempotent(self):
        r=self.row();self.save(r);before=self.path.read_bytes()
        self.assertFalse(self.save(r));self.assertEqual(before,self.path.read_bytes())
        r['teacher_memo']='different'
        with self.assertRaises(ValueError):self.save(r)
    def test_retired_history(self):
        r=self.row();self.save(r)
        self.assertEqual(len(ns.history(ns.load(self.path),'A')),1)
        with self.assertRaises(ValueError):ns.save(self.path,self.row('r2'),lambda:set(),self.writer)
    def test_writer_failure_preserves_original(self):
        self.save(self.row());before=self.path.read_bytes()
        with self.assertRaises(OSError):ns.save(self.path,self.row('r2'),lambda:{'A'},lambda *a: (_ for _ in ()).throw(OSError('fail')))
        self.assertEqual(before,self.path.read_bytes());self.assertFalse(self.path.with_suffix('.csv.lock').exists())
    def test_lock_blocks_save(self):
        self.path.with_suffix('.csv.lock').touch()
        with self.assertRaises(ValueError):self.save(self.row())
        self.assertFalse(self.path.exists())
    def test_backup_failure_aborts(self):
        self.save(self.row());before=self.path.read_bytes()
        original=Path.open
        def guarded(p,*a,**kw):
            if '.bak_' in p.name:raise OSError('backup failed')
            return original(p,*a,**kw)
        with patch.object(Path,'open',guarded),self.assertRaises(OSError):self.save(self.row('r2'))
        self.assertEqual(before,self.path.read_bytes())
    def test_recheck_after_write(self):
        def badwriter(df,path):pd.DataFrame(columns=ns.COLS).to_csv(path,index=False)
        with self.assertRaises(ValueError):ns.save(self.path,self.row(),lambda:{'A'},badwriter)

class NextStageUiTests(unittest.TestCase):
    def setUp(self):
        from .test_progress_ui import ProgressUiTests
        import shutil
        self.f=ProgressUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        shutil.copyfile(Path(ns.__file__),self.f.app.parent/'next_stage.py')
    def launch(self,section='💬 NEXT STAGE'):
        from streamlit.testing.v1 import AppTest
        at=AppTest.from_file(str(self.f.app),default_timeout=40)
        at.session_state['auth_ok']=True;at.session_state['page_state']='管理（入力）';at.session_state['admin_section_selector']=section
        at.run();self.assertFalse(at.exception,[e.message for e in at.exception]);return at
    def test_ui_save_reload_and_mixed_disabled(self):
        at=self.launch()
        for q in ['q1','q2','q3','q4','q5']:
            next(w for w in at.selectbox if str(w.key).endswith(q+'status')).set_value('not_asked')
        at.run()
        next(w for w in at.selectbox if str(w.key).endswith('q1status')).set_value('answered').run()
        next(w for w in at.multiselect if str(w.key).endswith('q1answers')).set_value(['python','undecided']).run()
        next(w for w in at.checkbox if str(w.key).endswith('confirm')).check().run()
        self.assertTrue(next(b for b in at.button if b.label=='会話を保存').disabled)
        next(w for w in at.multiselect if str(w.key).endswith('q1answers')).set_value(['python']).run()
        next(b for b in at.button if b.label=='会話を保存').click().run()
        self.assertFalse(at.exception,[e.message for e in at.exception])
        self.assertEqual(len(ns.load(self.f.data/'next_stage_responses.csv')),1)
        self.assertTrue(any('再読込' in x.value for x in at.success))
    def test_other_screen_does_not_load_responses(self):
        (self.f.data/'next_stage_responses.csv').write_text('broken')
        with patch.object(ns,'load',side_effect=AssertionError('must not load')):
            self.launch('ℹ️ 運用メモ')
    def test_failed_load_blocks_ui(self):
        (self.f.data/'next_stage_responses.csv').write_text('broken')
        at=self.launch();self.assertTrue(at.error)
        self.assertFalse(any(b.label=='会話を保存' for b in at.button))
    def test_retired_and_unknown_history_remain_readable(self):
        rows=[]
        for sid in ['OLD','MISSING']:
            r=NextStageTests().row(id=sid,sid=sid);rows.append(r)
        pd.DataFrame(rows,columns=ns.COLS).to_csv(self.f.data/'next_stage_responses.csv',index=False)
        self.f.write('students.csv',[dict(student_id='OLD',display_name='退会した架空生徒',is_active='false',join_date='2020-01-01',leave_date='2020-12-31')])
        at=self.launch()
        for sid in ['OLD','MISSING']:
            at.selectbox(key='next_stage_student').set_value(sid).run()
            self.assertFalse(at.exception)
            self.assertTrue(any('新規登録できません' in i.value for i in at.info))
            self.assertFalse(any(b.label=='会話を保存' for b in at.button))
    def test_invalid_enrollment_blocks_new_input(self):
        self.f.write('students.csv',[dict(student_id='BAD',display_name='架空',join_date='bad-date',is_active='true')])
        at=self.launch();self.assertTrue(at.error)
        self.assertFalse(any(b.label=='会話を保存' for b in at.button))
