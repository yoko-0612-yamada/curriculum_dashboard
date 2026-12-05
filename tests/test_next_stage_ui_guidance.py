import unittest
from datetime import date
import next_stage as ns
from . import test_next_stage as phase1
from . import test_next_stage_corrections as phase2


class GuidanceTests(unittest.TestCase):
    def test_internal_errors_are_not_shown(self):
        row=phase1.NextStageTests().row()
        row['q1_status']='answered';row['q1_answers']='[{"answer_id":"bad","interest_level":null}]'
        with self.assertRaises(ValueError) as caught: ns.validate(row)
        message=ns.validation_message(row,caught.exception)
        self.assertNotIn('answer_id',message)
        self.assertIn('入力内容を確認',message)

    def test_new_target_reasons_and_success(self):
        f=phase1.NextStageUiTests();f.setUp();self.addCleanup(f.doCleanups)
        a=f.launch()
        name=next(w for w in a.selectbox if w.key=='next_stage_student').format_func('DEMO001').split('（')[0]
        self.assertTrue(any('NEXT STAGEを記録' in x.value and name in x.value and date.today().strftime('%Y/%m/%d') in x.value for x in a.text))
        self.assertTrue(any('NEXT STAGEを保存します' in x.value and name in x.value for x in a.text))
        self.assertTrue(any('Q1の回答状態を選択' in x.value for x in a.info))
        self.assertTrue(any('保存前の確認にチェック' in x.value for x in a.info))
        for q in ['q1','q2','q3','q4','q5']:
            next(w for w in a.selectbox if str(w.key).endswith(q+'status')).set_value('not_asked')
        a.run()
        next(w for w in a.selectbox if str(w.key).endswith('q2status')).set_value('answered').run()
        next(w for w in a.multiselect if str(w.key).endswith('q2answers')).set_value(['game','undecided']).run()
        self.assertTrue(any('Q2で「まだ分からない」' in x.value for x in a.info))
        next(w for w in a.multiselect if str(w.key).endswith('q2answers')).set_value(['game']).run()
        next(w for w in a.selectbox if str(w.key).endswith('q4status')).set_value('answered').run()
        self.assertTrue(any('Q4は「回答あり」ですが、回答が未入力' in x.value for x in a.info))
        next(w for w in a.text_area if str(w.key).endswith('q4memo')).set_value('架空の回答')
        next(w for w in a.date_input if str(w.key).endswith('date')).set_value(date(2025,1,2))
        next(w for w in a.checkbox if str(w.key).endswith('confirm')).check().run()
        self.assertFalse(any('保存する前に確認' in x.value for x in a.info))
        self.assertTrue(any('NEXT STAGEを記録' in x.value and '2025/01/02' in x.value for x in a.text))
        self.assertTrue(any('2025/01/02 のNEXT STAGEを保存します' in x.value for x in a.text))
        next(b for b in a.button if b.label=='会話を保存').click().run()
        self.assertFalse(a.exception)
        self.assertEqual(len(ns.load(f.f.data/'next_stage_responses.csv')),1)

    def test_correction_target_date_reason(self):
        f=phase2.CorrectionUiTests();f.setUp();self.addCleanup(f.doCleanups)
        prefix=f.open();a=f.at
        texts=[x.value for x in a.text]
        name=a.selectbox(key='next_stage_student').format_func('DEMO001').split('（')[0]
        self.assertTrue(any('NEXT STAGEを訂正' in t and name in t and '元の回答を訂正しています' in t for t in texts))
        self.assertTrue(any('回答を訂正します' in t for t in texts))
        self.assertTrue(any('訂正理由を入力してください' in x.value for x in a.info))
        a.text_input(key=prefix+'reason').set_value('会話日修正')
        a.date_input(key=prefix+'date').set_value(date(2025,2,3))
        a.checkbox(key=prefix+'confirm').check().run()
        self.assertTrue(any('NEXT STAGEを訂正' in x.value and '2025/02/03' in x.value for x in a.text))
        self.assertTrue(any('2025/02/03 の回答を訂正します' in x.value for x in a.text))
        self.assertFalse(a.button(key=prefix+'save').disabled)
        a.button(key=prefix+'save').click().run()
        self.assertFalse(a.exception)
        records=ns.load(f.path)
        self.assertEqual(len(records),2)
        self.assertEqual(records.iloc[0].to_dict(),f.original)
