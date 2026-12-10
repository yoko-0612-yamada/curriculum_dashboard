import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from copy import deepcopy
import tech_map_settings as cfg
from tech_map_criteria import CRITERIA, MAPPING_DRAFTS, candidate_courses
from . import test_tech_map as facts_tests
import pandas as pd


class SettingTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.path=Path(t.name)/'tech_map_config'/'display.json'
    def test_missing_defaults_no_write(self):
        c,s=cfg.load(self.path);self.assertIsNone(s);self.assertEqual(len(cfg.effective_technologies(c)),8);self.assertTrue(all(x['include'] for x in c['technologies']));self.assertFalse(self.path.parent.exists())
    def test_save_load_revision_backup(self):
        c,s=cfg.load(self.path);cfg.save(self.path,c,s);before=self.path.read_bytes();c,s=cfg.load(self.path);c['technologies'][0]['display_name']='スクラッチ';c['technologies'][0]['include']=False
        result=cfg.save(self.path,c,s);self.assertEqual(result['config_version'],2);self.assertEqual(cfg.load(self.path)[0],result);self.assertEqual(next(self.path.parent.glob('*.bak_*')).read_bytes(),before);self.assertEqual(result['technologies'][0]['technology_id'],'scratch')
    def test_invalid_json_no_fallback_or_overwrite(self):
        self.path.parent.mkdir();self.path.write_text('{broken');before=self.path.read_bytes()
        with self.assertRaises(ValueError):cfg.load(self.path)
        with self.assertRaises(ValueError):cfg.save(self.path,cfg.default_config(),None)
        self.assertEqual(self.path.read_bytes(),before)
    def test_duplicate_json_fields(self):
        self.path.parent.mkdir();self.path.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaises(ValueError):cfg.load(self.path)
    def test_ids_fixed_and_unique(self):
        for replacement in ['python','typing','unknown']:
            c=cfg.default_config();c['technologies'][0]['technology_id']=replacement
            with self.assertRaises(ValueError):cfg.validate(c)
        c=cfg.default_config();c['technologies'].pop(0)
        with self.assertRaises(ValueError):cfg.validate(c)
    def test_invalid_order(self):
        for value in [-1,0,True,1.5,'1',2]:
            c=cfg.default_config();c['technologies'][0]['display_order']=value
            with self.assertRaises(ValueError):cfg.validate(c)
    def test_invalid_include(self):
        for value in ['false',0,1,None]:
            c=cfg.default_config();c['technologies'][0]['include']=value
            with self.assertRaises(ValueError):cfg.validate(c)
    def test_required_fields(self):
        for key in cfg.default_config()['technologies'][0]:
            c=cfg.default_config();del c['technologies'][0][key]
            with self.assertRaises(ValueError):cfg.validate(c)
    def test_names_icons_category_versions(self):
        for key,value in [('display_name',' '),('icon_key','https://example.invalid/icon'),('category','a'*41)]:
            c=cfg.default_config();c['technologies'][0][key]=value
            with self.assertRaises(ValueError):cfg.validate(c)
        for key,value in [('schema_version',2),('schema_version',True),('config_version',0)]:
            c=cfg.default_config();c[key]=value
            with self.assertRaises(ValueError):cfg.validate(c)
    def test_conflict_does_not_overwrite(self):
        c,s=cfg.load(self.path);cfg.save(self.path,c,s);before=self.path.read_bytes()
        with self.assertRaises(ValueError):cfg.save(self.path,c,s)
        self.assertEqual(self.path.read_bytes(),before)
    def test_backup_failure_aborts(self):
        cfg.save(self.path,cfg.default_config(),None);c,s=cfg.load(self.path);before=self.path.read_bytes();original=Path.open
        def fail(p,*a,**kw):
            if '.bak_' in p.name:raise OSError('backup unavailable')
            return original(p,*a,**kw)
        with patch.object(Path,'open',fail),self.assertRaises(OSError):cfg.save(self.path,c,s)
        self.assertEqual(self.path.read_bytes(),before)
    def test_atomic_failure_preserves_file(self):
        cfg.save(self.path,cfg.default_config(),None);c,s=cfg.load(self.path);before=self.path.read_bytes()
        with patch.object(Path,'replace',side_effect=OSError('replace failed')),self.assertRaises(OSError):cfg.save(self.path,c,s)
        self.assertEqual(self.path.read_bytes(),before);self.assertFalse(list(self.path.parent.glob('*.tmp')));self.assertFalse(list(self.path.parent.glob('*.lock')))
    def test_lock_blocks_save(self):
        self.path.parent.mkdir();self.path.with_suffix('.json.lock').touch()
        with self.assertRaises(ValueError):cfg.save(self.path,cfg.default_config(),None)
        self.assertFalse(self.path.exists())
    def test_all_hidden_valid_without_data_deletion(self):
        sentinel=self.path.parent.parent/'progress.csv';sentinel.write_text('original');before=sentinel.stat().st_mtime_ns;c=cfg.default_config()
        for t in c['technologies']:t['include']=False
        cfg.save(self.path,c,None);self.assertEqual(sentinel.read_text(),'original');self.assertEqual(sentinel.stat().st_mtime_ns,before)
    def test_criteria_mapping_distinct_unapproved(self):
        self.assertEqual(set(CRITERIA),{'scratch','python'});self.assertEqual(set(MAPPING_DRAFTS),{'scratch','python'})
        for key,rule in CRITERIA.items():
            self.assertEqual(rule['approval_status'],'draft');self.assertTrue(rule['criteria_version']);self.assertEqual(set(rule)-{'approval_status','criteria_version'},{'experienced','intro_completed'})
            self.assertFalse(MAPPING_DRAFTS[key]['course_ids']);self.assertFalse(MAPPING_DRAFTS[key]['task_ids']);self.assertEqual(MAPPING_DRAFTS[key]['approval_status'],'unapproved')
    def test_name_candidates_never_approved(self):
        before=deepcopy(MAPPING_DRAFTS);r=candidate_courses(pd.DataFrame([{'course_id':'S','course_name':'Scratch体験'},{'course_id':'P','course_name':'Python入門'},{'course_id':'U','course_name':'Unity教材'}]))
        self.assertEqual(len(r),2);self.assertTrue(all(x['状態']=='名称からの候補／未承認' for x in r));self.assertEqual(MAPPING_DRAFTS,before)


class SettingsUiTests(unittest.TestCase):
    def setUp(self):
        self.f=facts_tests.TechMapUiTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.path=self.f.f.data/'tech_map_config'/'display.json'
    def test_save_display_only_preserves_facts(self):
        before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.f.f.data.iterdir()}
        a=self.f.launch();self.assertFalse(self.path.exists())
        next(w for w in a.checkbox if str(w.key).endswith('scratch_include')).uncheck()
        next(w for w in a.text_input if str(w.key).endswith('python_name')).set_value('パイソン')
        next(b for b in a.button if b.label=='全生徒共通の表示設定を保存').click().run()
        self.assertFalse(a.exception);c,_=cfg.load(self.path);self.assertFalse(c['technologies'][0]['include']);self.assertEqual(c['technologies'][1]['display_name'],'パイソン')
        self.assertFalse(any(x.label.startswith('Scratch ／') for x in a.expander));self.assertTrue(any(x.label.startswith('パイソン ／') for x in a.expander));self.assertTrue(any('未設定教材' in x.label for x in a.expander))
        for name,state in before.items():p=self.f.f.data/name;self.assertEqual((p.read_bytes(),p.stat().st_mtime_ns),state)
    def test_invalid_config_blocks_setting_not_facts(self):
        self.path.parent.mkdir();self.path.write_text('{bad');a=self.f.launch();self.assertFalse(a.exception);self.assertTrue(any('読み込めません' in x.value for x in a.error));self.assertTrue(any('未設定教材' in x.label for x in a.expander));self.assertFalse(any(x.label.startswith('Scratch ／') for x in a.expander));self.assertFalse(any(b.label=='全生徒共通の表示設定を保存' for b in a.button))
    def test_invalid_order_ui_not_saved(self):
        a=self.f.launch();next(w for w in a.number_input if str(w.key).endswith('scratch_order')).set_value(2)
        next(b for b in a.button if b.label=='全生徒共通の表示設定を保存').click().run()
        self.assertFalse(self.path.exists());self.assertTrue(any('表示順が重複' in x.value for x in a.error))
