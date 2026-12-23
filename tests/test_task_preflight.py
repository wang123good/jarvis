import json,re,shutil,subprocess,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
SCRIPTS=Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0,str(SCRIPTS))
import task_preflight,task_metadata
import test_task_metadata

class TaskPreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        actual=SCRIPTS.parent
        for name in ['scripts/task_metadata.py','scripts/task_preflight.py','scripts/read_rules.py','config/defaults.json','docs/rules/session.md','docs/task-lifecycle.md','templates/task.md']:
            target=self.root/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(actual/name,target)
    def test_current_policy_passes_without_mutation(self):
        before={p.relative_to(self.root):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        result = task_preflight.check_governance(self.root)
        self.assertTrue(result['ok'])
        self.assertEqual(result['orchestration_policy'],
                         {'completion': 'A3', 'plan_approval': 'B2', 'simple_task': 'C2'})
        after={p.relative_to(self.root):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before,after)
    def test_missing_helper_and_stale_policy_fail_before_allocation(self):
        helper=self.root/'scripts/task_metadata.py';helper.unlink()
        with self.assertRaisesRegex(ValueError,'missing scripts/task_metadata'):
            task_preflight.check_governance(self.root)
        shutil.copyfile(SCRIPTS/'task_metadata.py',helper)
        policy=self.root/'docs/rules/session.md';policy.write_text('title without number',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'stale ID/title'):
            task_preflight.check_governance(self.root)
        taskroot=self.root/'tasks'
        with patch.object(task_metadata,'ROOT',self.root):
            self.assertEqual(task_metadata.main(['--task-root',str(taskroot),'allocate','--month','2612']),2)
        self.assertFalse(taskroot.exists())
    def test_rule_route_blocks_missing_preflight(self):
        (self.root/'scripts/task_preflight.py').unlink()
        result=subprocess.run([sys.executable,str(self.root/'scripts/read_rules.py'),'new'],capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('task_preflight',result.stderr)
    def test_new_chat_rejects_legacy_id_and_omitted_title_prefix(self):
        tasks=self.root/'tasks';tasks.mkdir()
        with self.assertRaisesRegex(ValueError,'New tasks require'):
            task_preflight.check_new_task(tasks,'JV-20261208-ADB-001')
        fixture=test_task_metadata.TaskMetadataTests();m=fixture.metadata()
        directory=tasks/m['task_id'];directory.mkdir()
        (directory/'contract.md').write_text('# test\n'+task_metadata.metadata_block(m),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'Proposed chat title'):
            task_preflight.check_new_task(tasks,m['task_id'],'测试任务【执行中】')
        self.assertTrue(task_preflight.check_new_task(tasks,m['task_id'],task_metadata.title_for(m))['ok'])

    def test_new_chat_requires_title_phrase(self):
        tasks=self.root/'tasks';tasks.mkdir()
        fixture=test_task_metadata.TaskMetadataTests();m=fixture.metadata(title_phrase=None)
        directory=tasks/m['task_id'];directory.mkdir()
        (directory/'contract.md').write_text('# test\n'+task_metadata.metadata_block(m),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'require thread.title_phrase'):
            task_preflight.check_new_task(tasks,m['task_id'])
    def test_orchestration_rule_identifiers_are_unique(self):
        identifiers = {}
        for path in (SCRIPTS.parent / 'docs/rules').glob('*.md'):
            for rule in re.findall(r'^- \*\*(E\d+)\*\*', path.read_text(encoding='utf-8'), re.M):
                self.assertNotIn(rule, identifiers, f'{rule} duplicated in {path.name}')
                identifiers[rule] = path.name
        self.assertEqual(identifiers['E09'], 'session.md')
        self.assertEqual(identifiers['E10'], 'session.md')
        self.assertEqual(identifiers['E13'], 'session.md')
        self.assertEqual(identifiers['E14'], 'intent.md')
        self.assertEqual(identifiers['E15'], 'loop.md')

    def test_orchestration_policy_drift_blocks(self):
        config = self.root / 'config/defaults.json'
        defaults = json.loads(config.read_text(encoding='utf-8'))
        lifecycle = defaults['task_lifecycle']
        self.assertEqual(lifecycle['task_metadata']['date_fields'], list(task_metadata.DATE_FIELDS))
        for key in lifecycle['orchestration_policy']:
            with self.subTest(key=key):
                changed = json.loads(json.dumps(defaults))
                changed['task_lifecycle']['orchestration_policy'][key] = 'unknown'
                config.write_text(json.dumps(changed), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'A3 / B2 / C2'):
                    task_preflight.check_governance(self.root)

    def test_defaults_drift_blocks(self):
        config=self.root/'config/defaults.json';d=json.loads(config.read_text(encoding='utf-8'))
        d['task_lifecycle']['session_binding']['title']='任务名称【当前状态】';config.write_text(json.dumps(d),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'defaults disagree'):
            task_preflight.check_governance(self.root)
        d['task_lifecycle']['session_binding']['title']=task_preflight.TITLE_FORMAT
        d['task_lifecycle']['session_binding']['title_phrase']['discussion_chats_exempt']=False
        config.write_text(json.dumps(d),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'defaults disagree'):
            task_preflight.check_governance(self.root)

if __name__=='__main__':unittest.main()
