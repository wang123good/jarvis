import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import default_skills as skills


class DefaultSkillsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.root = self.base / 'project'
        (self.root / 'config').mkdir(parents=True)
        shutil.copyfile(ROOT / 'config/default-skills.json', self.root / 'config/default-skills.json')
        self.user = self.base / 'user-skills'
        self.addCleanup(patch.stopall)
        patch.object(skills, 'roots', return_value=[self.user]).start()
        patch.object(skills, 'helper', return_value=self.base / 'fixture-installer.py').start()

    def entry(self, base, name):
        path = base / name / 'SKILL.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'---\nname: {name}\ndescription: fixture\n---\nfixture', encoding='utf-8')
        return path

    def install(self, command, **kwargs):
        destination = Path(command[command.index('--dest') + 1])
        name = command[command.index('--path') + 1].split('/')[-1]
        self.entry(destination, name)
        return subprocess.CompletedProcess(command, 0, 'installed', '')

    def test_readonly_plan_excludes_bundled_and_existing(self):
        self.entry(self.root / 'skills', 'diagram-design')
        self.entry(self.root / 'skills', 'codex-memory-sync')
        self.entry(self.root / '.agents/skills', 'task-knowledge-use')
        self.entry(self.user, 'obsidian-markdown')
        result = skills.plan(self.root)
        self.assertEqual([r['status'] for r in result['skills']],
                         ['bundled', 'installed', 'missing', 'missing'])
        self.assertIn('codex-memory-sync', result['bundled_excluded'])
        self.assertIn('task-knowledge-use', result['bundled_excluded'])
        self.assertFalse((self.root / '.local').exists())

    def test_provision_installs_only_missing_and_is_idempotent(self):
        existing = self.entry(self.user, 'diagram-design')
        before = existing.read_bytes()
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            return self.install(command, **kwargs)
        result = skills.provision(self.root, skills.plan(self.root)['approval_code'], run=run)
        self.assertEqual(len(calls), 3)
        self.assertEqual(existing.read_bytes(), before)
        self.assertTrue(all(row['status'] == 'installed' for row in result['skills']))
        skills.provision(self.root, skills.plan(self.root)['approval_code'], run=run)
        self.assertEqual(len(calls), 3)

    def test_bad_approval_and_changed_baseline_do_not_install(self):
        calls = []
        approved = skills.plan(self.root)['approval_code']
        self.entry(self.user, 'diagram-design')
        with self.assertRaisesRegex(ValueError, 'plan changed'):
            skills.provision(self.root, approved, run=lambda *a, **k: calls.append(a))
        self.assertEqual(calls, [])
        self.assertFalse((self.root / '.local').exists())

    def test_failed_partial_download_is_not_promoted_and_retry_works(self):
        def fail(command, **kwargs):
            self.install(command, **kwargs)
            return subprocess.CompletedProcess(command, 1, '', 'fixture offline')
        with self.assertRaisesRegex(ValueError, 'fixture offline'):
            skills.provision(self.root, skills.plan(self.root)['approval_code'], run=fail)
        self.assertFalse((self.user / 'diagram-design').exists())
        self.assertEqual(list(self.user.iterdir()), [])
        receipt = json.loads((self.root / '.local/default-skills.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['status'], 'failed')
        skills.provision(self.root, skills.plan(self.root)['approval_code'], run=self.install)
        skills.verify(self.root)

    def test_occupied_directory_is_preserved(self):
        target = self.user / 'diagram-design'
        target.mkdir(parents=True)
        keep = target / 'keep.txt'
        keep.write_text('personal work')
        with self.assertRaisesRegex(ValueError, 'Occupied'):
            skills.plan(self.root)
        self.assertEqual(keep.read_text(), 'personal work')

    def test_invalid_name_and_source_are_rejected(self):
        self.entry(self.user, 'diagram-design').write_text('---\nname: wrong\n---\n')
        with self.assertRaisesRegex(ValueError, 'name mismatch'):
            skills.plan(self.root)
        manifest = skills.load_manifest(self.root)
        manifest['skills'][0]['path'] = '../diagram-design'
        (self.root / 'config/default-skills.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'repository path'):
            skills.plan(self.root)

    def test_missing_skill_blocks_verify(self):
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            skills.verify(self.root)


if __name__ == '__main__':
    unittest.main()
