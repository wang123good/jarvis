import hashlib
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
                 status='执行中', task_thread_id='thread-01', title_phrase='测试短语'):
        sync = {
            'status': 'synced' if task_thread_id else 'not_applicable',
            'expected_title': None,
            'observed_title': None,
            'checked_at': None,
            'error': None,
        }
        thread = {
            'source_thread_id': 'source-01',
            'task_thread_id': task_thread_id,
            'project_id': 'project-01',
            'title_sync': sync,
        }
        if title_phrase is not None:
            thread['title_phrase'] = title_phrase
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
            'thread': thread,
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
        )
        loaded = task_metadata.load_card(directory)
        self.assertEqual(loaded['status'], '已交付待验收')
        self.assertIsNone(loaded['completed_at'])
        self.assertTrue(loaded['delivered_at'])
        self.assertEqual(loaded['thread']['title_sync']['status'], 'pending')
        self.assertEqual(result['expected_title'],
                         '【T-2612-001】测试短语【已交付待验收】')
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
        task_metadata.set_status(self.root, metadata['task_id'], '已暂停')
        sync = task_metadata.load_card(directory)['thread']['title_sync']
        self.assertEqual(sync['status'], 'unavailable')
        self.assertEqual(sync['expected_title'], '【T-2612-001】测试短语【已暂停】')
        self.assertIsNone(sync['observed_title'])
        self.assertEqual(sync['error'], 'No Codex thread found')

    def test_title_phrase_validation_and_legacy_fallback(self):
        legacy_shape = self.metadata(title_phrase=None)
        task_metadata.validate_metadata(legacy_shape)
        self.assertEqual(task_metadata.title_for(legacy_shape),
                         '【T-2612-001】测试任务【执行中】')
        for invalid in ('', ' ', '前后有空格 ', '一二三四五六七八九十一', '第一行\n第二行', '【括号】'):
            with self.subTest(invalid=invalid):
                metadata = self.metadata(title_phrase=invalid)
                with self.assertRaises(ValueError):
                    task_metadata.validate_metadata(metadata)

    def test_set_title_phrase_updates_card_and_resets_title_sync(self):
        metadata = self.metadata()
        directory = self.write_structured(metadata)
        result = task_metadata.set_title_phrase(
            self.root, metadata['task_id'], '知识库应用')
        loaded = task_metadata.load_card(directory)
        self.assertEqual(loaded['thread']['title_phrase'], '知识库应用')
        self.assertEqual(loaded['thread']['title_sync']['status'], 'pending')
        self.assertEqual(result['expected_title'],
                         '【T-2612-001】知识库应用【执行中】')
        self.assertEqual(task_metadata.title_for(loaded),
                         '【T-2612-001】知识库应用【执行中】')
        unbound = self.metadata(task_id='T-2612-002', task_thread_id=None)
        unbound_dir = self.write_structured(unbound)
        unbound_result = task_metadata.set_title_phrase(
            self.root, unbound['task_id'], '未绑定短语')
        self.assertEqual(unbound_result['expected_title'],
                         '【T-2612-002】未绑定短语【执行中】')
        self.assertEqual(
            task_metadata.load_card(unbound_dir)['thread']['title_sync']['status'],
            'not_applicable')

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

    def test_review_gate_timestamps_and_reopen(self):
        card = self.metadata(task_thread_id=None)
        directory = self.write_structured(card)
        task_id = card['task_id']
        def change(status, **kwargs):
            return task_metadata.set_status(self.root, task_id, status, **kwargs)
        with self.assertRaisesRegex(ValueError, 'delivery'):
            change('已验收')
        with self.assertRaisesRegex(ValueError, 'Completion'):
            change('执行中', completed_at='2025-12-01T00:00:00Z')
        change('已交付待验收')
        with self.assertRaisesRegex(ValueError, 'manifest'):
            change('已验收')
        folder = directory / 'closure'
        folder.mkdir()
        def decision(name, status):
            path = folder / name
            path.write_text(status, encoding='utf-8')
            return dict(status=status, basis='fixture', decision=dict(file='closure/' + name,
                        sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        manifest = dict(schema_version=1, task_id=task_id, contract=task_metadata.baseline_pin(directory / 'contract.md'),
                        business=decision('business.md', 'accepted'), notes=decision('notes.md', 'skipped'))
        (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'order'):
            change('已验收', completed_at='2025-12-01T00:00:00Z')
        with self.assertRaisesRegex(ValueError, 'decisions'):
            change('已交付无需验收')
        change('已验收')
        closed = task_metadata.load_card(directory)
        self.assertEqual(closed['completed_at'], closed['closed_at'])
        self.assertTrue(closed['accepted_at'])
        with self.assertRaisesRegex(ValueError, 'Reopen'):
            change('执行中')
        change('待复核', reopen_ref='new user request')
        change('执行中')
        change('已交付待验收')
        with self.assertRaisesRegex(ValueError, 'Evidence changed'):
            change('已验收')

    def test_summary_distinguishes_delivery_acceptance_closure_and_completion(self):
        delivery = '2026-12-04T09:00:00+08:00'
        acceptance = '2026-12-05T09:00:00+08:00'
        closure = '2026-12-05T17:30:00Z'
        pending = self.metadata(status='已交付待验收', completed_at=delivery)
        pending['delivered_at'] = delivery
        original = self.write_structured(pending) / 'contract.md'
        before = original.read_bytes()
        cancelled = self.metadata('T-2612-002', status='已取消', completed_at=closure)
        cancelled['closed_at'] = closure
        self.write_structured(cancelled)
        waiting = self.metadata('T-2612-003', status='已交付待笔记复核')
        waiting.update(delivered_at=delivery, accepted_at=acceptance)
        self.write_structured(waiting)
        for task_id, status in [('T-2612-004', '已验收'), ('T-2612-005', '已交付无需验收')]:
            finished = self.metadata(task_id, status=status, completed_at=closure)
            finished.update(delivered_at=delivery, accepted_at=acceptance, closed_at=closure)
            self.write_structured(finished)
        for field, count in [('delivered', 4), ('accepted', 3), ('closed', 3), ('completed', 2)]:
            report = task_metadata.summarize(self.root, date_field=field)
            self.assertEqual(report['task_count'], count, field)
        report = task_metadata.summarize(self.root, '2026-12-06', '2026-12-06', date_field='completed')
        self.assertEqual([item['task_id'] for item in report['tasks']], ['T-2612-004', 'T-2612-005'])
        self.assertIn(pending['task_id'], report['undated_task_ids'])
        self.assertEqual(task_metadata.summarize(self.root, date_field='applicable')['tasks'][0]['date_basis'],
                         'created_at')
        self.assertEqual(original.read_bytes(), before)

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

    def test_cli_set_title_phrase_outputs_json(self):
        self.write_structured(self.metadata())
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = task_metadata.main([
                '--task-root', str(self.root), 'set-title-phrase',
                'T-2612-001', '--phrase', '知识库应用',
            ])
        self.assertEqual(exit_code, 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result['title_phrase'], '知识库应用')
        self.assertEqual(result['expected_title'],
                         '【T-2612-001】知识库应用【执行中】')

    def test_template_rules_and_defaults_expose_the_same_contract(self):
        template = (ROOT / 'templates/task.md').read_text(encoding='utf-8')
        match = task_metadata.METADATA_PATTERN.search(template)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match.group('body'))['schema_version'], 1)
        self.assertIn('`T-YYMM-NNN`', template)
        self.assertIn('"title_phrase": "标题短语"', template)
        self.assertIn('【<task_id>】<标题短语>【<当前状态>】', template)
        session = (ROOT / 'docs/rules/session.md').read_text(encoding='utf-8')
        self.assertIn('`T-YYMM-NNN`', session)
        self.assertIn('【<task_id>】<标题短语>【<当前状态>】', session)
        self.assertIn('thread.title_phrase', session)
        defaults = json.loads((ROOT / 'config/defaults.json').read_text(encoding='utf-8'))
        metadata = defaults['task_lifecycle']['task_metadata']
        binding = defaults['task_lifecycle']['session_binding']
        self.assertEqual(metadata['task_id_format'], 'T-YYMM-NNN')
        self.assertEqual(metadata['authority'], 'contract.md')
        self.assertFalse(metadata['thread_title_is_state_authority'])
        self.assertEqual(binding['title'], '【<task_id>】<标题短语>【<当前状态>】')
        self.assertEqual(binding['title_phrase']['field'], 'thread.title_phrase')
        self.assertEqual(binding['title_phrase']['max_chars'], 10)
        self.assertTrue(binding['title_phrase']['discussion_chats_exempt'])


if __name__ == '__main__':
    unittest.main()
