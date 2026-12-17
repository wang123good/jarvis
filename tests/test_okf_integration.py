import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import brain_router
import task_knowledge


class OkfIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.vault = base / 'vault'
        self.project_root = base / 'project'
        self.project_root.mkdir()
        self.source_name = '02 工作记录/任务总结/JARVIS/source.md'
        self.source = self.vault / self.source_name
        self.source.parent.mkdir(parents=True)
        self.source.write_text('---\nstatus: active\n---\nApproved original.', encoding='utf-8')
        self.okf_root = self.source.parent / 'OKF'
        self.export = self.okf_root / 'wiki/concepts/compiler.md'
        self.export.parent.mkdir(parents=True)
        self.environment = {
            'vault_root': str(self.vault),
            'project_knowledge_root': str(self.source.parent),
            'agreement': str(self.vault / '05 规则/JARVIS/agreement.md'),
            'registry': str(self.vault / '05 规则/JARVIS/registry.json'),
            'write_ready': True,
            'resolved_pointer': {
                'project': {'id': 'jarvis', 'name': 'JARVIS',
                            'root': '02 工作记录/任务总结/JARVIS'},
                'layers': {'domain': ['03 wiki/主题'], 'resource': ['03 wiki/参考资料']},
                'research_policy': {'current_statuses': ['active', 'reviewed', 'trusted']},
            },
        }
        self.write_export()

    def write_export(self, linked=True):
        source_hash = hashlib.sha256(self.source.read_bytes()).hexdigest()
        source_id = hashlib.sha256(self.source_name.encode()).hexdigest()
        fields = (f'brain_source_path: "{self.source_name}"\n'
                  f'brain_source_id: "{source_id}"\n'
                  f'brain_source_sha256: "{source_hash}"\n') if linked else ''
        self.export.write_text('---\ntitle: "CompilerMemo"\n' + fields +
                               '---\nCompilerMemo uniquequerytoken.\n', encoding='utf-8')

    def fake_compiler(self, command, **kwargs):
        staged = Path(command[command.index('--vault') + 1]) / 'wiki/concepts/compiler.md'
        self.assertTrue(staged.is_file())
        payload = {'results': [{'rel_path': 'wiki/concepts/compiler.md',
                                'title': 'CompilerMemo', 'excerpt': 'uniquequerytoken'}]}
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), '')

    def test_valid_export_resolves_to_brain_source(self):
        with patch.object(task_knowledge.subprocess, 'run', side_effect=self.fake_compiler):
            result = task_knowledge.search_okf(self.environment, self.project_root,
                                               ['uniquequerytoken'], 5)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['matches'][0]['path'], self.source_name)
        self.assertEqual(result['matches'][0]['sha256'],
                         hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual(result['stale_exports'], [])
        self.assertEqual(result['unlinked_exports'], [])
        self.assertEqual(result['inactive_sources'], [])

    def test_changed_source_is_not_staged(self):
        self.source.write_text('Changed source.', encoding='utf-8')

        def empty_compiler(command, **kwargs):
            staged = Path(command[command.index('--vault') + 1]) / 'wiki/concepts/compiler.md'
            self.assertFalse(staged.exists())
            return subprocess.CompletedProcess(command, 0, '{"results": []}', '')

        with patch.object(task_knowledge.subprocess, 'run', side_effect=empty_compiler):
            result = task_knowledge.search_okf(self.environment, self.project_root,
                                               ['uniquequerytoken'], 5)
        self.assertEqual(result['stale_exports'], [self.export.relative_to(self.vault).as_posix()])
        self.assertEqual(result['matches'], [])

    def test_unlinked_export_and_plain_search_are_excluded(self):
        self.write_export(linked=False)

        def empty_compiler(command, **kwargs):
            staged = Path(command[command.index('--vault') + 1]) / 'wiki/concepts/compiler.md'
            self.assertFalse(staged.exists())
            return subprocess.CompletedProcess(command, 0, '{"results": []}', '')

        with patch.object(task_knowledge.subprocess, 'run', side_effect=empty_compiler):
            result = task_knowledge.search_okf(self.environment, self.project_root,
                                               ['uniquequerytoken'], 5)
        self.assertEqual(result['unlinked_exports'], [self.export.relative_to(self.vault).as_posix()])
        plain = task_knowledge.search_notes(self.environment, 'project', None,
                                            ['uniquequerytoken'], 5)
        self.assertEqual(plain['matches'], [])
        self.assertNotIn(self.export, list(brain_router.iter_markdown(
            self.source.parent, self.vault, excluded=self.okf_root)))

    def test_noncurrent_source_is_not_staged(self):
        self.source.write_text('---\nstatus: review\n---\nUnapproved original.', encoding='utf-8')
        self.write_export()

        def empty_compiler(command, **kwargs):
            staged = Path(command[command.index('--vault') + 1]) / 'wiki/concepts/compiler.md'
            self.assertFalse(staged.exists())
            return subprocess.CompletedProcess(command, 0, '{"results": []}', '')

        with patch.object(task_knowledge.subprocess, 'run', side_effect=empty_compiler):
            result = task_knowledge.search_okf(self.environment, self.project_root,
                                               ['uniquequerytoken'], 5)
        self.assertEqual(result['inactive_sources'], [self.export.relative_to(self.vault).as_posix()])
        self.assertEqual(result['matches'], [])

    def test_installed_compiler_queries_scoped_copy(self):
        python = ROOT / '.local/knowledge-compiler/venv/Scripts/python.exe'
        if not python.is_file():
            self.skipTest('Local Knowledge Compiler runtime is not installed')
        result = task_knowledge.search_okf(self.environment, ROOT, ['uniquequerytoken'], 5)
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual([row['path'] for row in result['matches']], [self.source_name])


if __name__ == '__main__':
    unittest.main()
