import json
from contextlib import redirect_stdout
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import sys
import tempfile
import threading
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import task_metadata


class TaskMetadataTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'tasks'
        self.root.mkdir()

    def metadata(self, task_id='T-2612-001', name='测试任务', category='治理',
                 created_at='2026-12-03T09:00:00+08:00', completed_at=None,
                 status='执行中', task_thread_id='thread-01'):
        sync = {
            'status': 'synced' if task_thread_id else 'not_applicable',
            'expected_title': None,
            'observed_title': None,
            'checked_at': None,
            'error': None,
        }
        value = {
            'schema_version': 1,
            'task_id': task_id,
            'task_name': name,
            'category': category,
            'created_at': created_at,
            'completed_at': completed_at,
            'status': status,
            'conclusion': {'state': 'complete', 'text': '已完成测试结果'},
            'skill_decision': {'state': 'template_or_script', 'note': '使用本地脚本'},
            'jarvis_design_decision': {'state': 'adopted', 'note': '已纳入规则'},
            'evidence': ['contract.md'],
            'thread': {
                'source_thread_id': 'source-01',
                'task_thread_id': task_thread_id,
                'project_id': 'project-01',
                'title_sync': sync,
            },
        }
        if task_thread_id:
            sync['expected_title'] = task_metadata.title_for(value)
            sync['observed_title'] = sync['expected_title']
            sync['checked_at'] = '2026-12-03T09:01:00+08:00'
        return value

    def write_structured(self, metadata, body='## 范围\n\n测试。'):
        directory = self.root / metadata['task_id']
        directory.mkdir(exist_ok=True)
        contract = directory / 'contract.md'
        contract.write_text(
            f"# {metadata['task_id']}：{metadata['task_name']}\n\n"
            + task_metadata.metadata_block(metadata)
            + f"\n\n- 状态：{metadata['status']}\n\n{body}\n",
            encoding='utf-8',
        )
        return directory

    def write_legacy(self, task_id='JV-20261120-LEGACY-001'):
        directory = self.root / task_id
        directory.mkdir()
        (directory / 'contract.md').write_text(
            f'# {task_id}：旧任务\n\n'
            '- contract_revision: 1；plan_revision: 1\n'
            '- 状态：已验收\n'
            '- 任务结论简报：旧卡已有结论\n\n'
            '旧卡保持原样。\n',
            encoding='utf-8',
        )
        return directory

    def test_allocator_uses_numeric_suffix_across_998_999_1000(self):
        (self.root / 'T-2612-998').mkdir()
        (self.root / 'T-2612-999').mkdir()
        allocated = task_metadata.allocate_task_id(self.root, '2612')
        self.assertEqual(allocated['task_id'], 'T-2612-1000')
        self.assertEqual(task_metadata.allocate_task_id(self.root, '2612')['task_id'],
                         'T-2612-1001')

    def test_cross_month_reset_and_legacy_ids_coexist(self):
        self.write_legacy()
        (self.root / 'T-2611-999').mkdir()
        allocated = task_metadata.allocate_task_id(self.root, '2612')
        self.assertEqual(allocated['task_id'], 'T-2612-001')
        self.assertTrue((self.root / 'JV-20261120-LEGACY-001').is_dir())

    def test_concurrent_allocations_are_unique_and_contiguous(self):
        workers = 12
        barrier = threading.Barrier(workers)

        def allocate():
            barrier.wait()
            return task_metadata.allocate_task_id(self.root, '2612')['task_id']

        with ThreadPoolExecutor(max_workers=workers) as executor:
            task_ids = list(executor.map(lambda _: allocate(), range(workers)))
        self.assertEqual(len(set(task_ids)), workers)
        self.assertEqual(sorted(int(item.rsplit('-', 1)[1]) for item in task_ids),
                         list(range(1, workers + 1)))

    def test_status_change_is_pending_before_title_readback(self):
        metadata = self.metadata()
        directory = self.write_structured(metadata)
        result = task_metadata.set_status(
            self.root, metadata['task_id'], '已交付待验收',
            completed_at='2026-12-03T12:00:00+08:00',
        )
        loaded = task_metadata.load_card(directory)
        self.assertEqual(loaded['status'], '已交付待验收')
        self.assertEqual(loaded['completed_at'], '2026-12-03T12:00:00+08:00')
        self.assertEqual(loaded['thread']['title_sync']['status'], 'pending')
        self.assertEqual(result['expected_title'],
                         '【T-2612-001】测试任务【已交付待验收】')
        self.assertIn('- 状态：已交付待验收', (directory / 'contract.md').read_text(encoding='utf-8'))

    def test_title_readback_records_success_and_failure(self):
        metadata = self.metadata()
        directory = self.write_structured(metadata)
        expected = task_metadata.title_for(metadata)
        success = task_metadata.check_title(
            self.root, metadata['task_id'], expected, checked_at='2026-12-03T09:02:00+08:00')
        self.assertTrue(success['ok'])
        self.assertEqual(task_metadata.load_card(directory)['thread']['title_sync']['status'],
                         'synced')
        failure = task_metadata.check_title(
            self.root, metadata['task_id'], '错误标题', checked_at='2026-12-03T09:03:00+08:00')
        self.assertFalse(failure['ok'])
        sync = task_metadata.load_card(directory)['thread']['title_sync']
        self.assertEqual(sync['status'], 'failed')
        self.assertEqual(sync['observed_title'], '错误标题')
        self.assertTrue(sync['error'])

    def test_unavailable_thread_does_not_become_pending_on_status_change(self):
        metadata = self.metadata()
        directory = self.write_structured(metadata)
        task_metadata.mark_thread_unavailable(
            self.root, metadata['task_id'], 'No Codex thread found',
            checked_at='2026-12-03T18:54:00+08:00')
        task_metadata.set_status(self.root, metadata['task_id'], '已验收')
        sync = task_metadata.load_card(directory)['thread']['title_sync']
        self.assertEqual(sync['status'], 'unavailable')
        self.assertEqual(sync['expected_title'], '【T-2612-001】测试任务【已验收】')
        self.assertIsNone(sync['observed_title'])
        self.assertEqual(sync['error'], 'No Codex thread found')

    def test_legacy_cards_are_read_only_and_reported(self):
        legacy = self.write_legacy()
        before = (legacy / 'contract.md').read_bytes()
        with self.assertRaisesRegex(ValueError, 'Legacy task cards are read-only'):
            task_metadata.set_status(self.root, legacy.name, '执行中')
        self.assertEqual((legacy / 'contract.md').read_bytes(), before)
        summary = task_metadata.summarize(self.root)
        self.assertEqual(summary['task_count'], 1)
        self.assertEqual(summary['legacy_count'], 1)
        self.assertEqual(summary['tasks'][0]['missing_fields'],
                         ['category', 'created_at', 'skill_decision',
                          'jarvis_design_decision'])
        self.assertIn(legacy.name, summary['undated_task_ids'])

    def test_summary_filters_and_reports_missing_dates_without_inference(self):
        first = self.metadata(task_id='T-2612-001', name='一号', category='治理',
                              created_at='2026-12-01T09:00:00+08:00',
                              completed_at='2026-12-02T10:00:00+08:00',
                              status='已验收')
        second = self.metadata(task_id='T-2612-002', name='二号', category='开发',
                               created_at='2026-11-30T09:00:00+08:00')
        second['thread']['title_sync'].update(
            status='synced',
            expected_title=task_metadata.title_for(second),
            observed_title=task_metadata.title_for(second),
            checked_at='2026-11-30T09:01:00+08:00',
        )
        self.write_structured(first)
        self.write_structured(second)
        self.write_legacy()

        created = task_metadata.summarize(
            self.root, from_date='2026-12-01', to_date='2026-12-31',
            date_field='created', category='治理', status='已验收')
        self.assertEqual([task['task_id'] for task in created['tasks']], ['T-2612-001'])
        self.assertIn('JV-20261120-LEGACY-001', created['undated_task_ids'])

        applicable = task_metadata.summarize(
            self.root, from_date='2026-12-02', to_date='2026-12-02',
            date_field='applicable')
        self.assertEqual([task['task_id'] for task in applicable['tasks']], ['T-2612-001'])
        self.assertEqual(applicable['tasks'][0]['date_basis'], 'completed_at')

        unfiltered = task_metadata.summarize(self.root)
        self.assertEqual(unfiltered['task_count'], 3)
        self.assertIn('JV-20261120-LEGACY-001', unfiltered['undated_task_ids'])
        self.assertEqual(unfiltered['by_status']['已验收'], 2)
        self.assertEqual(unfiltered['by_status']['执行中'], 1)

    def test_summary_ignores_file_mtime_and_reports_missing_or_invalid_cards_read_only(self):
        metadata = self.metadata(created_at='2026-12-03T09:00:00+08:00')
        directory = self.write_structured(metadata)
        (self.root / 'T-2612-900').mkdir()
        invalid = self.root / 'T-2612-901'
        invalid.mkdir()
        (invalid / 'contract.md').write_text(
            '# T-2612-901：坏卡\n\n```json task-metadata\n{}\n```\n', encoding='utf-8')
        before = {path.relative_to(self.root): path.read_bytes()
                  for path in self.root.rglob('*') if path.is_file()}
        summary = task_metadata.summarize(
            self.root, from_date='2030-01-01', to_date='2030-01-02')
        after = {path.relative_to(self.root): path.read_bytes()
                 for path in self.root.rglob('*') if path.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(summary['task_count'], 0)
        self.assertNotIn('T-2612-001', summary['undated_task_ids'])
        self.assertIn('T-2612-900', summary['missing_contracts'])
        self.assertEqual(summary['invalid_cards'][0]['task_id'], 'T-2612-901')
        self.assertTrue((directory / 'contract.md').is_file())

    def test_summary_missing_root_fails_without_creation(self):
        missing = Path(tempfile.mkdtemp()) / 'missing-tasks'
        self.addCleanup(lambda: missing.parent.rmdir())
        with self.assertRaisesRegex(ValueError, 'Task root does not exist'):
            task_metadata.summarize(missing)
        self.assertFalse(missing.exists())

    def test_invalid_task_id_and_unsafe_evidence_are_rejected(self):
        metadata = self.metadata(task_id='BAD-ID')
        with self.assertRaisesRegex(ValueError, 'Invalid task_id'):
            task_metadata.validate_metadata(metadata)
        metadata = self.metadata()
        metadata['evidence'] = ['../outside.md']
        with self.assertRaisesRegex(ValueError, 'must stay relative'):
            task_metadata.validate_metadata(metadata)

    def test_cli_summary_outputs_json(self):
        self.write_structured(self.metadata())
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = task_metadata.main([
                '--task-root', str(self.root), 'summary', '--from', '2026-12-03',
                '--to', '2026-12-03',
            ])
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(output.getvalue())['task_count'], 1)

    def test_template_rules_and_defaults_expose_the_same_contract(self):
        template = (ROOT / 'templates/task.md').read_text(encoding='utf-8')
        match = task_metadata.METADATA_PATTERN.search(template)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match.group('body'))['schema_version'], 1)
        self.assertIn('`T-YYMM-NNN`', template)
        self.assertIn('【<task_id>】<任务名称>【<当前状态>】', template)
        session = (ROOT / 'docs/rules/session.md').read_text(encoding='utf-8')
        self.assertIn('`T-YYMM-NNN`', session)
        self.assertIn('【<task_id>】<任务名称>【<当前状态>】', session)
        defaults = json.loads((ROOT / 'config/defaults.json').read_text(encoding='utf-8'))
        metadata = defaults['task_lifecycle']['task_metadata']
        self.assertEqual(metadata['task_id_format'], 'T-YYMM-NNN')
        self.assertEqual(metadata['authority'], 'contract.md')
        self.assertFalse(metadata['thread_title_is_state_authority'])


if __name__ == '__main__':
    unittest.main()
