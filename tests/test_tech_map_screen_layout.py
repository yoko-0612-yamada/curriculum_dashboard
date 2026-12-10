"""Synthetic UI checks: primary actions first, management available, failures visible."""
from unittest import TestCase
from unittest.mock import patch
import tech_map_events as events
import tech_map_settings as settings
from . import test_tech_map as fixture


def walk(node, expanders=()):
    if node.type == 'expander': expanders = (*expanders, node.label)
    yield node, expanders
    for child in getattr(node, 'children', {}).values():
        yield from walk(child, expanders)


class ScreenLayoutTests(TestCase):
    def setUp(self):
        self.fixture=fixture.TechMapUiTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.data=self.fixture.f.data;self.path=self.data/'tech_map_events.csv'

    def add(self, tech='python'):
        row=events.make_event('DEMO001',tech,events.COMPLETION,'2026-01-02')
        events.save(self.path,row,lambda r:None)
        return row

    def visible_errors(self,a):
        self.assertFalse(a.exception,[x.message for x in a.exception])
        errors=[(n,ancestors) for n,ancestors in walk(a.main) if n.type=='error']
        self.assertTrue(errors)
        self.assertTrue(all(not ancestors for _,ancestors in errors))

    def test_primary_actions_before_collapsed_management(self):
        self.add();a=self.fixture.launch();a.button(key='tm_review_confirm').click().run()
        self.assertFalse(a.exception)
        flat=list(walk(a.main))
        def position(key):return next(i for i,(n,_) in enumerate(flat) if getattr(n,'key',None)==key)
        self.assertLess(position('tech_map_student'),position('tm_review_confirm'))
        self.assertLess(position('tm_pdf_generate'),position('tm_config_reload'))
        self.assertLess(position('tm_pdf_generate'),position('tech_map_event_technology'))
        for label in ['TECH MAP表示設定（全生徒共通）','Scratch／Pythonの教育基準・mapping（未承認）',
                      '既存進捗事実（参考情報）','記録の追加・履歴・訂正・無効化','先生向け詳細（根拠・保存日時）']:
            block=next(e for e in a.expander if e.label==label)
            self.assertFalse(block.proto.expanded,label)
        current=[ancestors for n,ancestors in flat if n.type=='markdown' and 'Python ｜ 完了' in n.value]
        self.assertEqual(current,[()])
        self.assertNotIn('DEMO001',a.selectbox(key='tech_map_student').options[0])

    def test_unrecorded_items_are_compact_and_readonly(self):
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.data.rglob('*') if p.is_file()}
        a=self.fixture.launch();a.button(key='tm_review_confirm').click().run()
        empty=next(e for e in a.expander if e.label=='明示記録のない項目')
        self.assertFalse(empty.proto.expanded)
        self.assertTrue(any('記録なしは未経験を意味しません' in n.value for n in a.caption))
        self.assertEqual(before,{p:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.data.rglob('*') if p.is_file()})
        self.assertFalse(self.path.exists())

    def test_failed_config_is_visible_outside_details(self):
        p=self.data/'tech_map_config/display.json';p.parent.mkdir();p.write_text('{broken')
        a=self.fixture.launch();self.visible_errors(a)
        self.assertFalse(any(b.key=='tm_new' for b in a.button))

    def test_failed_events_are_visible_outside_details(self):
        self.path.write_text('broken\n');a=self.fixture.launch();self.visible_errors(a)
        self.assertFalse(any(b.key=='tm_new' for b in a.button))

    def test_failed_setting_save_is_visible_and_preserves_settings(self):
        a=self.fixture.launch()
        with patch.object(settings,'save',side_effect=OSError('架空の保存失敗')):
            next(b for b in a.button if b.label=='全生徒共通の表示設定を保存').click().run()
        self.visible_errors(a)
        self.assertTrue(any('設定を保存できません' in e.value for e in a.error))
        self.assertFalse((self.data/'tech_map_config/display.json').exists())

    def test_legacy_correction_available_and_failed_save_visible(self):
        original=self.add('html');a=self.fixture.launch()
        a.selectbox(key='tech_map_event_technology').set_value('html_css').run()
        a.selectbox(key='tm_legacy_technology_DEMO001').set_value('html').run()
        next(b for b in a.button if str(b.key).startswith('tm_correction_')).click().run()
        block=next(e for e in a.expander if e.label=='記録の追加・履歴・訂正・無効化')
        self.assertTrue(block.proto.expanded)
        next(t for t in a.text_input if str(t.key).startswith('tm_reason_')).set_value('架空訂正').run()
        next(c for c in a.checkbox if str(c.key).startswith('tm_confirm_')).check().run()
        with patch.object(events,'save',side_effect=OSError('架空の保存失敗')):
            next(b for b in a.button if str(b.key).startswith('tm_save_')).click().run()
        self.visible_errors(a)
        self.assertEqual(events.load(self.path).to_dict('records'),[original])

    def test_same_name_students_remain_distinguishable(self):
        self.fixture.f.write('students.csv',[dict(student_id=s,display_name='同名（架空）',is_active='true') for s in ['DEMO001','DEMO002']])
        a=self.fixture.launch();labels=a.selectbox(key='tech_map_student').options
        self.assertEqual(len(set(labels)),2)
        self.assertIn('DEMO001',labels[0]);self.assertIn('DEMO002',labels[1])
