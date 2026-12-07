import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import task_closeout
import task_metadata


class TaskCloseoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name) / 'project'
        self.project.mkdir()
        self.vault = Path(temporary.name) / 'vault'
        self.vault.mkdir()
        for name in ('config/defaults.json', '.codex/obsidian-kb.json'):
            target = self.project / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        from setup_environment import configure
        from resolve_environment import resolve_environment
        configure(self.project, str(self.vault))
        self.environment = resolve_environment(self.project)
        (self.vault / '02 工作记录/任务总结/JARVIS').mkdir(parents=True)
        self.task = self.project / '.local/tasks/T-2612-002'
        self.task.mkdir(parents=True)
        self.metadata = {
            'schema_version': 1,
            'task_id': self.task.name,
            'task_name': '长时任务闭环测试',
            'category': '治理',
            'created_at': '2026-12-03T10:00:00+08:00',
            'completed_at': None,
            'status': '执行中',
            'conclusion': {'state': 'pending', 'text': None},
            'skill_decision': {'state': 'skill_candidate', 'note': '测试'},
            'jarvis_design_decision': {'state': 'adopted', 'note': '测试'},
            'evidence': ['contract.md'],
            'thread': {
                'source_thread_id': 'source-thread-01',
                'task_thread_id': 'task-thread-01',
                'project_id': 'project-01',
                'title_sync': {
                    'status': 'synced',
                    'expected_title': None,
                    'observed_title': None,
                    'checked_at': None,
                    'error': None,
                },
            },
        }
        expected = task_metadata.title_for(self.metadata)
        self.metadata['thread']['title_sync'].update(
            expected_title=expected,
            observed_title=expected,
            checked_at='2026-12-03T10:01:00+08:00',
        )
        self.write_contract(1)
        self.context = patch.object(task_closeout, 'ROOT', self.project)
        self.context.start()
        self.addCleanup(self.context.stop)

    def write_contract(self, revision=1):
        text = (
            f'# {self.task.name}：长时任务闭环测试\n\n'
            + task_metadata.metadata_block(self.metadata)
            + f'\n\n- 状态：{self.metadata["status"]}\n'
            + f'- contract_revision：{revision}；plan_revision：1\n'
        )
        (self.task / 'contract.md').write_text(text, encoding='utf-8')

    def write_json(self, name, value):
        path = self.task / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        return path

    def file_ref(self, name, content):
        path = self.task / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return {'file': name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}

    def init_review(self):
        definition = self.write_json('review-definition.json', {
            'items': [
                {'id': 'A1', 'name': '复核回告'},
                {'id': 'A2', 'name': '资料登记', 'depends_on': ['A1']},
                {'id': 'A3', 'name': '独立审计'},
            ],
        })
        return task_closeout.review_init(self.task, definition)

    def review_event(self, event_id, outcome, decisions, requirements=None, revision=1,
                     delivery='delivery-01'):
        return self.write_json(f'{event_id}.json', {
            'id': event_id,
            'decided_at': '2026-12-03T11:00:00+08:00',
            'contract_revision': revision,
            'delivery_version': delivery,
            'source': {
                'kind': 'user_message',
                'thread_id': 'source-thread-01',
                'locator': 'message-01',
                'quote': '按当前范围复核。',
            },
            'outcome': outcome,
            'decisions': decisions,
            'requirements': requirements or [],
            'states': {
                'business': {'status': 'accepted', 'detail': '业务通过'},
                'knowledge': {'status': 'pending', 'detail': '笔记待复核'},
                'archive': {'status': 'verified'},
                'receipt': {'status': 'pending'},
                'cleanup': {'status': 'blocked'},
                'thread': {'status': 'completed'},
            },
        })

    def test_review_partial_return_and_revision_do_not_erase_independent_results(self):
        self.init_review()
        partial = self.review_event('REV-PARTIAL', 'partial', [
            {'item_id': 'A1', 'status': 'accepted'},
            {'item_id': 'A2', 'status': 'pending'},
        ])
        result = task_closeout.review_record(self.task, partial)
        self.assertEqual(result['overall'], '部分通过')
        self.assertEqual(result['item_states']['A1'], 'accepted')
        self.assertEqual(result['item_states']['A3'], 'pending')

        accepted = self.review_event('REV-EXCEPTION', 'accepted', [
            {'item_id': 'A2', 'status': 'accepted'},
            {'item_id': 'A3', 'status': 'not_required'},
        ])
        result = task_closeout.review_record(self.task, accepted)
        self.assertEqual(result['overall'], '通过')

        returned = self.review_event('REV-RETURN', 'returned', [
            {'item_id': 'A1', 'status': 'returned', 'note': '退回 A1'},
        ])
        result = task_closeout.review_record(self.task, returned)
        self.assertEqual(result['overall'], '退回')
        self.assertEqual(result['item_states']['A1'], 'returned')
        self.assertEqual(result['item_states']['A2'], 'pending')
        self.assertEqual(result['item_states']['A3'], 'not_required')

        self.write_contract(2)
        stale = task_closeout.review_status(self.task)
        self.assertFalse(stale['coverage']['current'])
        self.assertEqual(stale['overall'], '待复核')
        incomplete = self.review_event(
            'REV-R2-INCOMPLETE', 'accepted',
            [{'item_id': 'A1', 'status': 'accepted'}],
            revision=2,
        )
        with self.assertRaisesRegex(ValueError, 'revalidate every required item|items unresolved'):
            task_closeout.review_record(self.task, incomplete)
        complete = self.review_event(
            'REV-R2-COMPLETE', 'accepted',
            [
                {'item_id': 'A1', 'status': 'accepted'},
                {'item_id': 'A2', 'status': 'accepted'},
                {'item_id': 'A3', 'status': 'not_required'},
            ],
            revision=2,
        )
        result = task_closeout.review_record(self.task, complete)
        self.assertEqual(result['overall'], '通过')

    def test_open_requirement_blocks_acceptance_and_duplicate_event_is_idempotent(self):
        self.init_review()
        event = self.review_event(
            'REV-OPEN', 'partial',
            [
                {'item_id': 'A1', 'status': 'accepted'},
                {'item_id': 'A2', 'status': 'accepted'},
                {'item_id': 'A3', 'status': 'accepted'},
            ],
            requirements=[{
                'id': 'R1', 'name': '新增要求', 'status': 'open',
                'next': '补充验证',
            }],
        )
        result = task_closeout.review_record(self.task, event)
        self.assertEqual(result['overall'], '部分通过')
        self.assertTrue(result['remaining_items'] == [])
        self.assertEqual(result['requirements'][0]['id'], 'R1')
        again = task_closeout.review_record(self.task, event)
        self.assertEqual(again['status'], 'already_recorded')

        accepted = self.review_event('REV-INVALID', 'accepted', [
            {'item_id': 'A1', 'status': 'accepted'},
        ])
        with self.assertRaisesRegex(ValueError, 'requirements unresolved'):
            task_closeout.review_record(self.task, accepted)

    def add_material(self, entry):
        path = self.write_json(f'{entry["id"]}.entry.json', entry)
        return task_closeout.materials_add(self.task, path, self.environment)

    def test_material_registration_archive_idempotency_and_negative_cases(self):
        source = self.project / 'build/output.txt'
        source.parent.mkdir()
        source.write_text('final bytes', encoding='utf-8')
        task_closeout.materials_init(self.task, self.environment)
        entry = {
            'id': 'MAT-OUTPUT',
            'role': 'final_output',
            'retention': 'required',
            'source': str(source),
            'target': f'99 附件/任务归档/{self.task.name}/output.txt',
            'referenced_by_task_ids': [],
        }
        self.add_material(entry)
        preview = task_closeout.archive_apply(self.task, self.environment, write=False)
        self.assertEqual(preview['actions'][0]['action'], 'would_copy')
        applied = task_closeout.archive_apply(self.task, self.environment, write=True)
        self.assertEqual(applied['actions'][0]['action'], 'copied')
        self.assertEqual(source.read_text(encoding='utf-8'), 'final bytes')
        target = self.vault / entry['target']
        self.assertEqual(target.read_text(encoding='utf-8'), 'final bytes')
        self.assertTrue(task_closeout.verify_materials(
            self.task, self.environment, strict_archive=True)['ok'])
        repeat = task_closeout.archive_apply(self.task, self.environment, write=True)
        self.assertEqual(repeat['actions'][0]['action'], 'unchanged')

        source.write_text('approved revision', encoding='utf-8')
        target.write_text('approved revision', encoding='utf-8')
        refreshed = task_closeout.refresh_material_snapshot(
            self.task, 'MAT-OUTPUT', self.environment, confirm=True)
        self.assertEqual(refreshed['status'], 'refreshed')
        self.assertTrue(task_closeout.verify_materials(
            self.task, self.environment, strict_archive=True)['ok'])

        target.write_text('manual edit', encoding='utf-8')
        changed = task_closeout.verify_materials(
            self.task, self.environment, strict_archive=True)
        self.assertFalse(changed['ok'])
        self.assertIn('target_changed', {issue['code'] for issue in changed['issues']})

        duplicate = self.write_json('duplicate.json', {
            **entry, 'id': 'MAT-DUP',
        })
        with self.assertRaisesRegex(ValueError, 'Duplicate material target'):
            task_closeout.materials_add(self.task, duplicate, self.environment)

        unsafe = self.write_json('unsafe.json', {
            **entry, 'id': 'MAT-UNSAFE', 'target': '../escape.txt',
        })
        with self.assertRaisesRegex(ValueError, 'relative'):
            task_closeout.materials_add(self.task, unsafe, self.environment)

    def test_material_batch_is_atomic_when_one_entry_is_invalid(self):
        first = self.project / 'build/one.txt'
        second = self.project / 'build/two.txt'
        first.parent.mkdir()
        first.write_text('one', encoding='utf-8')
        second.write_text('two', encoding='utf-8')
        task_closeout.materials_init(self.task, self.environment)
        batch = self.write_json('batch.json', {'entries': [
            {
                'id': 'MAT-ONE', 'role': 'evidence', 'retention': 'required',
                'source': str(first),
                'target': f'99 附件/任务归档/{self.task.name}/one.txt',
            },
            {
                'id': 'MAT-TWO', 'role': 'evidence', 'retention': 'required',
                'source': str(second), 'target': '../escape.txt',
            },
        ]})
        before = (self.task / 'materials.json').read_bytes()
        with self.assertRaisesRegex(ValueError, 'relative'):
            task_closeout.materials_add_batch(self.task, batch, self.environment)
        self.assertEqual((self.task / 'materials.json').read_bytes(), before)

    def test_directory_inventory_and_cross_task_temporary_are_blocked(self):
        source = self.project / 'build/tree'
        source.mkdir(parents=True)
        (source / 'a.txt').write_text('a', encoding='utf-8')
        task_closeout.materials_init(self.task, self.environment)
        self.add_material({
            'id': 'MAT-TREE',
            'role': 'evidence',
            'retention': 'required',
            'source': str(source),
            'target': f'99 附件/任务归档/{self.task.name}/tree',
        })
        (source / 'unknown.txt').write_text('unknown', encoding='utf-8')
        result = task_closeout.verify_materials(self.task, self.environment)
        self.assertIn('source_changed', {issue['code'] for issue in result['issues']})
        bad = self.write_json('bad-temp.json', {
            'id': 'MAT-TEMP',
            'role': 'temporary',
            'retention': 'temporary',
            'source': str(self.project / '.local/tasks/T-2612-002/tmp.txt'),
            'target': None,
            'referenced_by_task_ids': ['T-OTHER'],
        })
        with self.assertRaisesRegex(ValueError, 'Cross-task'):
            task_closeout.materials_add(self.task, bad, self.environment)

    def test_missing_source_and_unregistered_archive_content_are_blocking(self):
        source = self.project / 'build/missing.txt'
        source.parent.mkdir()
        source.write_text('source', encoding='utf-8')
        task_closeout.materials_init(self.task, self.environment)
        self.add_material({
            'id': 'MAT-MISSING',
            'role': 'final_output',
            'retention': 'required',
            'source': str(source),
            'target': f'99 附件/任务归档/{self.task.name}/missing.txt',
        })
        source.unlink()
        missing = task_closeout.verify_materials(
            self.task, self.environment, strict_archive=True)
        self.assertFalse(missing['ok'])
        self.assertIn('source_missing', {issue['code'] for issue in missing['issues']})

        source.write_text('source', encoding='utf-8')
        manifest = task_closeout.load_materials(self.task)
        manifest['entries'][0]['source_snapshot'] = task_closeout.snapshot(source)
        (self.task / 'materials.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        task_closeout.archive_apply(self.task, self.environment, write=True)
        extra = self.vault / f'99 附件/任务归档/{self.task.name}/unknown.txt'
        extra.write_text('unregistered', encoding='utf-8')
        control = self.vault / f'99 附件/任务归档/{self.task.name}/materials.json'
        control.write_text('{}', encoding='utf-8')
        manifest = self.vault / f'99 附件/任务归档/{self.task.name}/closure/manifest.json'
        manifest.parent.mkdir()
        manifest.write_text('{}', encoding='utf-8')
        result = task_closeout.verify_materials(
            self.task, self.environment, strict_archive=True)
        self.assertFalse(result['ok'])
        self.assertIn(
            'unregistered_archive_file',
            {issue['code'] for issue in result['issues']},
        )
        self.assertEqual(
            [issue['detail'] for issue in result['issues']
             if issue['code'] == 'unregistered_archive_file'],
            [f'99 附件/任务归档/{self.task.name}/unknown.txt'],
        )

    def test_summary_receipt_link_find_and_work_report_compatibility(self):
        self.init_review()
        source = self.project / 'build/final.md'
        source.parent.mkdir()
        source.write_text('final output', encoding='utf-8')
        task_closeout.materials_init(self.task, self.environment)
        self.add_material({
            'id': 'MAT-FINAL',
            'role': 'final_output',
            'retention': 'required',
            'source': str(source),
            'target': f'99 附件/任务归档/{self.task.name}/final.md',
        })
        bundle = self.project / 'build/final-directory'
        bundle.mkdir()
        (bundle / 'FILES.sha256').write_text('inventory', encoding='utf-8')
        self.add_material({
            'id': 'MAT-FINAL-DIR',
            'role': 'final_output',
            'retention': 'required',
            'source': str(bundle),
            'target': f'99 附件/任务归档/{self.task.name}/final-directory',
        })
        task_closeout.archive_apply(self.task, self.environment, write=True)
        body = self.task / 'summary-body.md'
        body.write_text('## 目标与范围\n\n有界试点。\n\n## 结果与验证\n\n- 验证通过。', encoding='utf-8')
        receipt_target = f'99 附件/任务归档/{self.task.name}/receipt.md'
        summary = task_closeout.summary_write(
            self.task, body, self.environment, receipt_target=receipt_target)
        self.assertEqual(summary['status'], 'created')
        found = task_closeout.find_summary(self.task, self.environment)
        self.assertEqual(found['status'], 'review')
        receipt = task_closeout.receipt_build(
            self.task, self.environment, summary_target=summary['target'])
        self.assertTrue(receipt['version'])
        receipt_file = self.task / 'receipt.md'
        self.assertIn(
            f'{self.task.name}/final-directory/FILES.sha256',
            receipt_file.read_text(encoding='utf-8'),
        )
        receipt_json = json.loads((self.task / 'receipt.json').read_text(encoding='utf-8'))
        self.assertEqual(
            receipt_json['closure_manifest']['path'],
            f'99 附件/任务归档/{self.task.name}/closure/manifest.json',
        )
        delivery_evidence = self.file_ref('checks/delivery.md', 'delivered')
        task_closeout.receipt_record(
            self.task, status='delivered', method='test',
            target_thread_id='source-thread-01',
            evidence=str(self.task / delivery_evidence['file']),
            observed_at='2026-12-03T12:00:00+08:00',
            message_id='message-01',
        )
        old_receipt_hash = task_closeout.sha256_file(self.task / 'receipt.json')
        revised_output = self.project / 'build/revised.txt'
        revised_output.write_text('revised output', encoding='utf-8')
        self.add_material({
            'id': 'MAT-REVISED',
            'role': 'final_output',
            'retention': 'required',
            'source': str(revised_output),
            'target': f'99 附件/任务归档/{self.task.name}/revised.txt',
        })
        summary_hash = task_closeout.sha256_file(self.vault / summary['target'])
        summary = task_closeout.summary_write(
            self.task, body, self.environment, receipt_target=receipt_target,
            replace_sha=summary_hash,
        )
        revised = task_closeout.receipt_build(
            self.task, self.environment, summary_target=summary['target'],
            replace_sha=old_receipt_hash,
        )
        revised_value = json.loads((self.task / 'receipt.json').read_text(encoding='utf-8'))
        self.assertNotEqual(revised['version'], receipt['version'])
        self.assertEqual(len(revised_value['deliveries']), 1)
        self.add_material({
            'id': 'MAT-RECEIPT',
            'role': 'evidence',
            'retention': 'required',
            'source': str(receipt_file),
            'target': receipt_target,
        })
        task_closeout.archive_apply(self.task, self.environment, write=True)
        links = task_closeout.link_check(self.task, self.environment)
        self.assertTrue(links['ok'], links)

        import work_report
        summaries, undated, skipped = work_report.load_summaries(
            self.environment, self.vault,
            task_closeout.parse_datetime('2026-12-03T00:00:00+08:00', 'date').date(),
            task_closeout.parse_datetime('2026-12-03T00:00:00+08:00', 'date').date(),
        )
        self.assertEqual([item.path.as_posix() for item in summaries],
                         [summary['target']])
        self.assertEqual(undated, [])
        self.assertEqual(skipped, [])

    def create_closure(self, business='accepted', notes='approved'):
        decision_business = self.file_ref('business-decision.md', business)
        decision_notes = self.file_ref('notes-decision.md', notes)
        manifest = {
            'schema_version': 1,
            'template_only': False,
            'task_id': self.task.name,
            'contract': self.file_ref('contract.md', (self.task / 'contract.md').read_text(encoding='utf-8')),
            'business': {
                'status': business,
                'basis': 'Explicit test decision',
                'decision': decision_business,
            },
            'notes': {
                'status': notes,
                'basis': 'Explicit test decision',
                'decision': decision_notes,
            },
            'sources': [self.file_ref('checks/result.md', 'verified')],
            'coverage': 'Fixture only',
            'layers': {
                layer: {
                    'disposition': 'candidate',
                    **self.file_ref(f'closure/{layer}.md', layer),
                }
                for layer in task_closeout.task_closure.LAYERS
            },
            'risk_review': self.file_ref('closure/review.md', 'risk'),
        }
        return self.write_json('closure/manifest.json', manifest)

    def make_review_accepted(self, delivery):
        self.init_review()
        event = self.review_event(
            'REV-PASS', 'accepted',
            [
                {'item_id': 'A1', 'status': 'accepted'},
                {'item_id': 'A2', 'status': 'accepted'},
                {'item_id': 'A3', 'status': 'accepted'},
            ],
            delivery=delivery,
        )
        event_value = json.loads(event.read_text(encoding='utf-8'))
        event_value['states'] = {
            'business': {'status': 'accepted'},
            'knowledge': {'status': 'approved'},
            'archive': {'status': 'verified'},
            'receipt': {'status': 'delivered'},
            'cleanup': {'status': 'eligible'},
            'thread': {'status': 'completed'},
        }
        event.write_text(json.dumps(event_value, ensure_ascii=False, indent=2), encoding='utf-8')
        return task_closeout.review_record(self.task, event)

    def setup_cleanup_ready(self):
        temp_root = self.project / '.local/verification-runs/T-2612-002'
        temp_root.mkdir(parents=True)
        temp_file = temp_root / 'temporary.txt'
        temp_file.write_text('temporary', encoding='utf-8')
        task_closeout.materials_init(self.task, self.environment)
        self.add_material({
            'id': 'MAT-TEMP',
            'role': 'temporary',
            'retention': 'temporary',
            'source': str(temp_file),
            'target': None,
        })
        manifest = self.create_closure()
        delivery = hashlib.sha256(manifest.read_bytes()).hexdigest()
        self.make_review_accepted(delivery)
        checked_at = task_closeout.now_text()
        evidence = {}
        for thread_id in ('task-thread-01', 'source-thread-01'):
            path = f'checks/{thread_id}-state.json'
            self.write_json(path, {
                'thread_id': thread_id, 'status': 'completed',
                'checked_at': checked_at, 'method': 'wait_threads',
                'host_status': 'notLoaded', 'latest_turn_status': 'completed',
            })
            evidence[thread_id] = path
        self.write_json('receipt.json', {
            'schema_version': 1,
            'task_id': self.task.name,
            'receipt_id': 'RCT-TEST',
            'version': 'version-01',
            'deliveries': [{
                'id': 'DEL-01',
                'version': 'version-01',
                'status': 'delivered',
                'method': 'test',
                'target_thread_id': 'source-thread-01',
                'observed_at': '2026-12-03T12:00:00+08:00',
                'evidence': self.file_ref('checks/receipt-readback.md', 'delivered'),
            }],
        })
        request = self.write_json('cleanup-request.json', {
            'schema_version': 1,
            'task_id': self.task.name,
            'authorized_at': '2026-12-03T12:01:00+08:00',
            'authorization': {
                'kind': 'user_message',
                'locator': 'message-cleanup',
                'quote': '清理已登记的临时文件。',
            },
            'allowed_roots': ['.local/verification-runs/T-2612-002'],
            'entry_ids': ['MAT-TEMP'],
            'thread_states': [{
                'thread_id': 'task-thread-01',
                'status': 'completed',
                'evidence': evidence['task-thread-01'],
            }, {
                'thread_id': 'source-thread-01',
                'status': 'completed',
                'evidence': evidence['source-thread-01'],
            }],
        })
        return temp_file, request

    def test_cleanup_gate_deletes_only_verified_temporary_material(self):
        temp_file, request = self.setup_cleanup_ready()
        check = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertTrue(check['ok'], check)
        result = task_closeout.cleanup_apply(
            self.task, request, self.environment, confirm=True)
        self.assertTrue(result['applied'])
        self.assertEqual(result['deleted'][0]['entry_id'], 'MAT-TEMP')
        self.assertFalse(temp_file.exists())
        self.assertFalse(result['physical_reclaim_verified'])
        second = task_closeout.cleanup_apply(
            self.task, request, self.environment, confirm=True)
        self.assertFalse(second['ok'])

    def test_cleanup_gate_blocks_active_thread_and_unknown_files(self):
        temp_file, request = self.setup_cleanup_ready()
        value = json.loads(request.read_text(encoding='utf-8'))
        value['thread_states'][0]['status'] = 'active'
        state = self.task / value['thread_states'][0]['evidence']
        state_value = json.loads(state.read_text(encoding='utf-8'))
        state_value.update(status='active', host_status='active')
        state.write_text(json.dumps(state_value), encoding='utf-8')
        request.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        result = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertFalse(result['ok'])
        self.assertTrue(any('active' in item for item in result['blocking']))
        self.assertTrue(temp_file.exists())

        value['thread_states'][0]['status'] = 'completed'
        state_value.update(status='completed', host_status='notLoaded')
        state.write_text(json.dumps(state_value), encoding='utf-8')
        request.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        temp_file.write_text('changed after registration', encoding='utf-8')
        result = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertFalse(result['ok'])
        self.assertTrue(any('changed after registration' in item for item in result['blocking']))

        temp_file.write_text('temporary', encoding='utf-8')
        entry = task_closeout.load_materials(self.task)
        for item in entry['entries']:
            if item['id'] == 'MAT-TEMP':
                item['source_snapshot'] = task_closeout.snapshot(temp_file)
        (self.task / 'materials.json').write_text(
            json.dumps(entry, ensure_ascii=False, indent=2), encoding='utf-8')
        value['thread_states'][0]['status'] = 'unknown'
        state_value.update(status='unknown', host_status='unknown')
        state.write_text(json.dumps(state_value), encoding='utf-8')
        request.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        result = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertFalse(result['ok'])
        self.assertTrue(any('unknown' in item for item in result['blocking']))

        value['thread_states'] = [value['thread_states'][0]]
        request.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        result = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertFalse(result['ok'])
        self.assertTrue(any('missing thread state' in item for item in result['blocking']))

    def test_cleanup_rejects_link_or_junction_and_outside_allowed_root(self):
        temp_file, request = self.setup_cleanup_ready()
        value = json.loads(request.read_text(encoding='utf-8'))
        value['allowed_roots'] = ['.local/tasks/T-2612-002/tmp']
        request.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        result = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertFalse(result['ok'])
        self.assertTrue(any('outside' in item for item in result['blocking']))

        value['allowed_roots'] = ['.local/verification-runs/T-2612-002']
        request.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        with patch.object(task_closeout, 'is_reparse_point', return_value=True):
            result = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertFalse(result['ok'])
        self.assertTrue(any('link or junction' in item for item in result['blocking']))

    def test_cleanup_rejects_unregistered_empty_subdirectory(self):
        temp_file, request = self.setup_cleanup_ready()
        root = temp_file.parent
        task_closeout.materials_register(self.task, {
            'id': 'MAT-TEMP-DIR', 'role': 'temporary', 'retention': 'temporary',
            'source': str(root), 'target': None,
        }, self.environment)
        value = json.loads(request.read_text(encoding='utf-8'))
        value['entry_ids'] = ['MAT-TEMP-DIR']
        request.write_text(json.dumps(value), encoding='utf-8')
        (root / 'unregistered-empty').mkdir()
        result = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertFalse(result['ok'])
        self.assertTrue(any('unregistered directories' in item
                            for item in result['blocking']))
        self.assertTrue(temp_file.exists())

    def test_post_review_snapshots_keep_delivery_evidence_without_freezing_state(self):
        _, request = self.setup_cleanup_ready()
        prefix = f'99 附件/任务归档/{self.task.name}/task'
        for entry_id, name in [('MAT-TASK-CARD', 'contract.md'),
                               ('MAT-REVIEW', 'review.json')]:
            task_closeout.materials_register(self.task, {
                'id': entry_id, 'role': 'evidence', 'retention': 'required',
                'source': str(self.task / name), 'target': f'{prefix}/{name}',
            }, self.environment)
        self.assertTrue(task_closeout.archive_apply(
            self.task, self.environment, write=True)['ok'])
        manifest = self.task / 'closure/manifest.json'
        value = json.loads(manifest.read_text(encoding='utf-8'))
        value['closeout'] = {
            name: {'file': f'{name}.json', 'sha256': hashlib.sha256(
                (self.task / f'{name}.json').read_bytes()).hexdigest()}
            for name in ('review', 'materials', 'receipt')
        }
        manifest.write_text(json.dumps(value), encoding='utf-8')
        self.metadata['status'] = '已验收'
        title = task_metadata.title_for(self.metadata)
        self.metadata['thread']['title_sync'].update(
            expected_title=title, observed_title=title)
        self.write_contract()
        delivery = hashlib.sha256(manifest.read_bytes()).hexdigest()
        event = self.review_event('REV-POST', 'accepted', [
            {'item_id': item, 'status': 'accepted'} for item in ('A1', 'A2', 'A3')
        ], delivery=delivery)
        event_value = json.loads(event.read_text(encoding='utf-8'))
        event_value['states']['knowledge'] = {'status': 'approved'}
        event.write_text(json.dumps(event_value), encoding='utf-8')
        task_closeout.review_record(self.task, event)
        self.assertTrue(task_closeout.verify_materials(
            self.task, self.environment, strict_archive=True)['ok'])
        self.assertTrue(task_closeout.cleanup_check(
            self.task, request, self.environment)['ok'])

        contract = self.task / 'contract.md'
        original = contract.read_bytes()
        contract.write_bytes(original + b'\nChanged scope\n')
        with self.assertRaisesRegex(ValueError, 'scope|body'):
            task_closeout.verify_materials(
                self.task, self.environment, strict_archive=True)
        contract.write_bytes(original)

        review = self.task / 'review.json'
        original = review.read_bytes()
        changed = json.loads(original)
        changed['items'][0]['name'] = 'Changed acceptance definition'
        review.write_text(json.dumps(changed), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'definition'):
            task_closeout.verify_materials(
                self.task, self.environment, strict_archive=True)
        review.write_bytes(original)

        changed = json.loads(original)
        changed['events'][0]['id'] = 'REV-TAMPERED'
        review.write_text(json.dumps(changed), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'previous events'):
            task_closeout.verify_materials(
                self.task, self.environment, strict_archive=True)
        review.write_bytes(original)

        archived_contract = self.vault / prefix / 'contract.md'
        archived_contract_original = archived_contract.read_bytes()
        archived_contract.write_bytes(archived_contract_original + b'\nTampered\n')
        with self.assertRaisesRegex(ValueError, 'Archived delivery evidence changed'):
            task_closeout.verify_materials(
                self.task, self.environment, strict_archive=True)
        archived_contract.write_bytes(archived_contract_original)

        archived = self.vault / prefix / 'review.json'
        archived.write_text('tampered', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Archived delivery evidence changed'):
            task_closeout.verify_materials(
                self.task, self.environment, strict_archive=True)

    def test_live_thread_evidence_and_unregistered_file_gate(self):
        temp_file, request = self.setup_cleanup_ready()
        value = json.loads(request.read_text(encoding='utf-8'))
        source = value['thread_states'][1]
        source['status'] = 'active'
        source_path = self.task / source['evidence']
        state = json.loads(source_path.read_text(encoding='utf-8'))
        state.update(status='active', host_status='active',
                     latest_turn_status='inProgress')
        source_path.write_text(json.dumps(state), encoding='utf-8')
        task = value['thread_states'][0]
        task['status'] = 'deleted_verified'
        task_path = self.task / task['evidence']
        state = json.loads(task_path.read_text(encoding='utf-8'))
        state.update(status='deleted_verified', host_status='absent')
        task_path.write_text(json.dumps(state), encoding='utf-8')
        request.write_text(json.dumps(value), encoding='utf-8')
        self.assertTrue(task_closeout.cleanup_check(
            self.task, request, self.environment)['ok'])

        unknown = temp_file.parent / 'not-registered.tmp'
        unknown.write_text('unknown', encoding='utf-8')
        blocked = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertTrue(any('Unregistered file' in item for item in blocked['blocking']))
        unknown.unlink()
        state['checked_at'] = '2020-01-01T00:00:00+08:00'
        task_path.write_text(json.dumps(state), encoding='utf-8')
        blocked = task_closeout.cleanup_check(self.task, request, self.environment)
        self.assertFalse(blocked['ok'])
        self.assertTrue(any('stale' in item for item in blocked['blocking']))

    def test_workspace_init_and_intake_record_origin_without_moving_source(self):
        result = task_closeout.workspace_init(self.task, self.environment)
        self.assertTrue(result['ok'], result)
        workspace = self.project / '.local/task-workspaces' / self.task.name
        for name in ('inputs', 'deliverables', 'scratch'):
            self.assertTrue((workspace / name).is_dir())
        entries = task_closeout.load_materials(self.task)['entries']
        self.assertEqual(
            {entry['id'] for entry in entries},
            {
                'MAT-WORKSPACE-INPUTS',
                'MAT-WORKSPACE-DELIVERABLES',
                'MAT-WORKSPACE-SCRATCH',
            },
        )

        original = self.project / 'external/input.txt'
        original.parent.mkdir()
        original.write_text('user input', encoding='utf-8')
        intake = task_closeout.workspace_intake(
            self.task, str(original), environment=self.environment
        )
        self.assertTrue(intake['ok'], intake)
        copied = workspace / 'inputs/input.txt'
        self.assertEqual(copied.read_text(encoding='utf-8'), 'user input')
        self.assertEqual(original.read_text(encoding='utf-8'), 'user input')
        manifest = task_closeout.load_materials(self.task)
        inputs = next(
            entry for entry in manifest['entries']
            if entry['id'] == 'MAT-WORKSPACE-INPUTS'
        )
        self.assertTrue(inputs['workspace_managed'])
        self.assertTrue(inputs['cleanup_after_archive'])
        self.assertEqual(len(inputs['origins']), 1)
        origin = inputs['origins'][0]
        self.assertEqual(origin['original'], str(original.resolve()))
        self.assertEqual(origin['task_copy'], str(copied.resolve()))
        self.assertEqual(
            origin['original_snapshot']['sha256'],
            hashlib.sha256(b'user input').hexdigest(),
        )
        self.assertIn(
            'input.txt',
            {item['relative'] for item in inputs['source_snapshot']['files']},
        )
        again = task_closeout.workspace_init(self.task, self.environment)
        self.assertTrue(again['ok'], again)
        self.assertEqual(len(task_closeout.load_materials(self.task)['entries']), 3)

    def test_workspace_sync_inventory_archive_and_source_drift_gate(self):
        task_closeout.workspace_init(self.task, self.environment)
        workspace = self.project / '.local/task-workspaces' / self.task.name
        (workspace / 'inputs/input.txt').write_text('input', encoding='utf-8')
        (workspace / 'deliverables/final.txt').write_text('final', encoding='utf-8')
        (workspace / 'scratch/tmp.txt').write_text('scratch', encoding='utf-8')
        synced = task_closeout.workspace_sync(self.task, self.environment)
        self.assertTrue(synced['ok'], synced)
        rows = {item['workspace']: item for item in synced['entries']}
        self.assertEqual(rows['inputs']['file_count'], 1)
        self.assertEqual(rows['deliverables']['files'][0]['relative'], 'final.txt')
        self.assertEqual(rows['scratch']['file_count'], 1)

        final = workspace / 'deliverables/final.txt'
        final.write_text('final changed before inventory', encoding='utf-8')
        preview = task_closeout.archive_apply(
            self.task, self.environment, write=False
        )
        self.assertFalse(preview['ok'])
        conflict = next(
            item for item in preview['actions']
            if item['entry_id'] == 'MAT-WORKSPACE-DELIVERABLES'
        )
        self.assertEqual(conflict['reason'], 'source_changed_after_registration')
        drift = task_closeout.workspace_sync(self.task, self.environment)
        self.assertTrue(drift['ok'], drift)

        archived = task_closeout.archive_apply(
            self.task, self.environment, write=True
        )
        self.assertTrue(archived['ok'], archived)
        for name in ('inputs', 'deliverables'):
            target = self.vault / f'99 附件/任务归档/{self.task.name}/{name}'
            self.assertTrue(target.is_dir())
        final.write_text('final changed after archive', encoding='utf-8')
        blocked = task_closeout.workspace_sync(self.task, self.environment)
        self.assertFalse(blocked['ok'])
        self.assertEqual(blocked['conflicts'][0]['code'], 'source_target_mismatch')

    def setup_workspace_cleanup_ready(self):
        task_closeout.workspace_init(self.task, self.environment)
        workspace = self.project / '.local/task-workspaces' / self.task.name
        (workspace / 'inputs/input.txt').write_text('input', encoding='utf-8')
        (workspace / 'deliverables/final.txt').write_text('final', encoding='utf-8')
        (workspace / 'scratch/tmp.txt').write_text('scratch', encoding='utf-8')
        self.assertTrue(task_closeout.workspace_sync(
            self.task, self.environment
        )['ok'])
        self.assertTrue(task_closeout.archive_apply(
            self.task, self.environment, write=True
        )['ok'])

        manifest = self.create_closure()
        delivery = hashlib.sha256(manifest.read_bytes()).hexdigest()
        self.make_review_accepted(delivery)
        checked_at = task_closeout.now_text()
        evidence = {}
        for thread_id in ('task-thread-01', 'source-thread-01'):
            path = f'checks/{thread_id}-workspace-state.json'
            self.write_json(path, {
                'thread_id': thread_id, 'status': 'completed',
                'checked_at': checked_at, 'method': 'wait_threads',
                'host_status': 'notLoaded', 'latest_turn_status': 'completed',
            })
            evidence[thread_id] = path
        self.write_json('receipt.json', {
            'schema_version': 1,
            'task_id': self.task.name,
            'receipt_id': 'RCT-WORKSPACE',
            'version': 'version-workspace-01',
            'deliveries': [{
                'id': 'DEL-WORKSPACE-01',
                'version': 'version-workspace-01',
                'status': 'delivered',
                'method': 'test',
                'target_thread_id': 'source-thread-01',
                'observed_at': '2026-12-03T12:00:00+08:00',
                'evidence': self.file_ref(
                    'checks/workspace-receipt-readback.md', 'delivered'
                ),
            }],
        })
        request = self.write_json('workspace-cleanup-request.json', {
            'schema_version': 1,
            'task_id': self.task.name,
            'authorized_at': '2026-12-03T12:01:00+08:00',
            'authorization': {
                'kind': 'user_message',
                'locator': 'message-workspace-cleanup',
                'quote': '归档核验后清理任务工作区副本。',
            },
            'allowed_roots': [f'.local/task-workspaces/{self.task.name}'],
            'entry_ids': [
                'MAT-WORKSPACE-INPUTS',
                'MAT-WORKSPACE-DELIVERABLES',
                'MAT-WORKSPACE-SCRATCH',
            ],
            'thread_states': [{
                'thread_id': 'task-thread-01',
                'status': 'completed',
                'evidence': evidence['task-thread-01'],
            }, {
                'thread_id': 'source-thread-01',
                'status': 'completed',
                'evidence': evidence['source-thread-01'],
            }],
        })
        return workspace, request

    def test_workspace_cleanup_prunes_only_archived_copies_and_scratch(self):
        workspace, request = self.setup_workspace_cleanup_ready()
        check = task_closeout.cleanup_check(
            self.task, request, self.environment
        )
        self.assertTrue(check['ok'], check)
        self.assertEqual(
            {item['action'] for item in check['selected']},
            {'prune_archived_task_copy', 'delete_temporary'},
        )
        applied = task_closeout.cleanup_apply(
            self.task, request, self.environment, confirm=True
        )
        self.assertTrue(applied['applied'], applied)
        for name in ('inputs', 'deliverables', 'scratch'):
            self.assertFalse((workspace / name).exists())
        verified = task_closeout.verify_materials(
            self.task, self.environment, strict_archive=True
        )
        self.assertTrue(verified['ok'], verified)
        self.assertEqual(
            {item['id'] for item in verified['verified'] if item['source_pruned']},
            {'MAT-WORKSPACE-INPUTS', 'MAT-WORKSPACE-DELIVERABLES'},
        )

    def test_workspace_cleanup_blocks_tampered_archive_and_partial_selection(self):
        workspace, request = self.setup_workspace_cleanup_ready()
        target = (
            self.vault / '99 附件' / '任务归档' / self.task.name /
            'deliverables' / 'final.txt'
        )
        target.write_text('tampered', encoding='utf-8')
        blocked = task_closeout.cleanup_check(
            self.task, request, self.environment
        )
        self.assertFalse(blocked['ok'])
        self.assertTrue(any(
            'archive target' in item or 'target_changed' in item
            for item in blocked['blocking']
        ))
        self.assertTrue((workspace / 'deliverables').exists())

        target.write_text('final', encoding='utf-8')
        value = json.loads(request.read_text(encoding='utf-8'))
        value['entry_ids'] = ['MAT-WORKSPACE-SCRATCH']
        request.write_text(
            json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8'
        )
        partial = task_closeout.cleanup_check(
            self.task, request, self.environment
        )
        self.assertFalse(partial['ok'])
        self.assertTrue(any(
            'every task-workspace entry' in item for item in partial['blocking']
        ))

    def test_project_skill_declares_stable_script_entry(self):
        skill = ROOT / '.agents/skills/task-closeout-cleanup/SKILL.md'
        text = skill.read_text(encoding='utf-8')
        self.assertIn('name: task-closeout-cleanup', text)
        self.assertIn('scripts/task_closeout.py review-status', text)
        self.assertIn('scripts/task_closeout.py materials-register', text)
        self.assertIn('workspace-init <task_id>', text)
        self.assertIn('workspace-intake <task_id>', text)
        self.assertIn('workspace-sync <task_id>', text)
        self.assertIn('wait_threads', text)
        self.assertIn('Never delete `contract.md`', text)
        template = json.loads((ROOT / 'templates/task-cleanup-request.json').read_text(
            encoding='utf-8'))
        self.assertEqual(len(template['thread_states']), 2)
        self.assertTrue(all(item['evidence'].endswith('.json')
                            for item in template['thread_states']))
        metadata = (
            ROOT / '.agents/skills/task-closeout-cleanup/agents/openai.yaml'
        ).read_text(encoding='utf-8')
        self.assertIn('$task-closeout-cleanup', metadata)


if __name__ == '__main__':
    unittest.main()
