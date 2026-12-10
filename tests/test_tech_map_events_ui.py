from unittest import TestCase
from unittest.mock import patch
from datetime import date
import tech_map_events as ev
from . import test_tech_map as fixture

class EventUiTests(TestCase):
    def setUp(self):
        self.f=fixture.TechMapUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.path=self.f.f.data/'tech_map_events.csv'
    def launch(self):return self.f.launch()
    def start(self,a):
        a.selectbox(key='tech_map_event_technology').set_value('python').run()
        a.selectbox(key='tm_new_milestone_DEMO001_python').set_value('experienced').run()
        a.button(key='tm_new').click().run();self.ok(a)
    def ok(self,a):self.assertFalse(a.exception,[e.message for e in a.exception])
    def widget(self,a,kind,prefix):return next(w for w in getattr(a,kind) if str(w.key).startswith(prefix))
    def save(self,a):
        self.widget(a,'checkbox','tm_confirm_').check().run()
        self.widget(a,'button','tm_save_').click().run();self.ok(a)
    def test_open_only_and_other_screen_no_events_io(self):
        a=self.launch();self.assertFalse(self.path.exists())
        with patch.object(ev,'load',side_effect=AssertionError('not called')):self.f.launch('ℹ️ 運用メモ')
    def test_record_correct_invalidate_and_history(self):
        a=self.launch();self.start(a)
        self.assertTrue(self.widget(a,'button','tm_save_').disabled)
        self.widget(a,'date_input','tm_date_').set_value(date(2026,1,1)).run()
        self.widget(a,'text_area','tm_note_').set_value('架空の経験').run();self.save(a)
        original=ev.load(self.path).iloc[0].to_dict()
        self.assertEqual(original['criteria_version'],'python_criteria_draft_v1');self.assertEqual(original['mapping_version'],'')
        self.assertEqual(original['recorded_by'],'');self.assertEqual(original['milestone'],'experienced')
        a.selectbox(key='tm_new_milestone_DEMO001_python').set_value('experienced').run()
        self.assertTrue(a.button(key='tm_new').disabled)
        self.assertTrue(any('すでに有効' in x.value for x in a.info))
        self.widget(a,'button','tm_correction_').click().run();self.ok(a)
        self.assertEqual(self.widget(a,'text_area','tm_note_').value,'架空の経験')
        self.widget(a,'text_area','tm_note_').set_value('訂正した経験').run()
        self.widget(a,'text_input','tm_reason_').set_value('聞き取り修正').run();self.save(a)
        df=ev.load(self.path);self.assertEqual(len(df),2);self.assertEqual(df.iloc[0].to_dict(),original)
        self.widget(a,'button','tm_invalidation_').click().run()
        self.assertEqual(len(ev.load(self.path)),2)
        self.assertTrue(self.widget(a,'button','tm_save_').disabled)
        self.widget(a,'text_input','tm_reason_').set_value('誤登録').run();self.save(a)
        df=ev.load(self.path);self.assertEqual(len(df),3)
        self.assertEqual(ev.aggregate(df,'DEMO001','python')['active_records'],[])
        self.assertTrue(any('無効化済み' in m.value for m in a.markdown))
        self.assertFalse(any(str(b.key).startswith('tm_correction_') for b in a.button))
    def test_student_change_clears_operation(self):
        self.f.f.write('students.csv',[dict(student_id=s,display_name=s,is_active='true') for s in ['DEMO001','OTHER']])
        a=self.launch();self.start(a)
        a.selectbox(key='tech_map_student').set_value('OTHER').run();self.ok(a)
        self.assertNotIn('tech_map_event_operation',a.session_state)
        self.assertFalse(any(str(b.key).startswith('tm_save_') for b in a.button));self.assertFalse(self.path.exists())
    def test_bad_events_safe_stop_but_facts_visible(self):
        self.path.write_text('broken\n');a=self.launch()
        self.assertTrue(any('TECH MAP記録' in x.value for x in a.error))
        self.assertFalse(any(b.key=='tm_new' for b in a.button))
        self.assertTrue(any('既存学習記録' in x.value for x in a.subheader))
    def test_two_editors_conflict(self):
        a=self.launch();self.start(a);self.save(a)
        self.widget(a,'button','tm_correction_').click().run()
        original=ev.load(self.path).iloc[0].to_dict()
        newer=ev.make_event('DEMO001','python','experienced','2026-01-01',source=original,event_type='correction',reason='他の編集')
        ev.save(self.path,newer,lambda r:None)
        a.run();self.ok(a)
        self.assertTrue(any('更新済み' in x.value for x in a.warning))
        self.assertFalse(any(str(b.key).startswith('tm_save_') for b in a.button))

    def test_completion_confirmation_known_and_unknown_date(self):
        row=ev.make_event('DEMO001','python',ev.COMPLETION,'2026-01-02')
        ev.save(self.path,row,lambda r:None)
        a=self.launch()
        a.selectbox(key='tech_map_event_technology').set_value('python').run()
        self.widget(a,'button','tm_correction_').click().run();self.ok(a)
        self.assertTrue(any('2026-01-02' in x.value and '訂正します' in x.value for x in a.info))
        self.widget(a,'checkbox','tm_unknown_').check().run();self.ok(a)
        self.assertTrue(any('日付不明' in x.value and '訂正します' in x.value for x in a.info))
        self.assertEqual(ev.load(self.path).to_dict('records'),[row])
