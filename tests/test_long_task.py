import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import test_task_metadata
import long_task
import task_metadata as metadata
import task_preflight
import task_loop


class LongTaskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.fixture = test_task_metadata.TaskMetadataTests()
        self.fixture.root = self.root

    def parent(self, kind, legacy_id=None):
        if legacy_id:
            directory = self.root / legacy_id
            directory.mkdir()
            (directory / 'type-source.json').write_text(json.dumps({
                'task_id': legacy_id, 'task_type': kind, 'type_source': 'user-start',
            }), encoding='utf-8')
            task_id = legacy_id
        else:
            task_id = metadata.allocate_task_id(self.root, task_type=kind, type_source='user-start', year='2026')['task_id']
            if kind == 'research':
                # Existing phase/receipt scenarios exercise pre-v0.3 research cards.
                source = self.root / task_id / 'type-source.json'
                allocation = json.loads(source.read_text(encoding='utf-8'))
                del allocation['research_policy']
                source.write_text(json.dumps(allocation), encoding='utf-8')
        card = self.fixture.metadata(task_id, task_thread_id=None)
        card.update(task_type=kind, type_source='user-start')
        self.fixture.write_structured(card)
        title = metadata.title_for(card)
        task_preflight.check_new_task(self.root, card['task_id'], title)
        with self.assertRaisesRegex(ValueError, 'project'):
            metadata.bind_thread(self.root, card['task_id'], 'parent-chat', 'wrong-project', title)
        metadata.bind_thread(self.root, card['task_id'], 'parent-chat', 'project-01', title)
        return card['task_id']

    def child(self, parent, *, approved=True):
        child = metadata.allocate_task_id(self.root, '2612')['task_id']
        card = self.fixture.metadata(child, task_thread_id=None, status='已交付待验收')
        card['thread']['source_thread_id'] = 'parent-chat'
        card.update(parent_task_id=parent, parent_thread_id='parent-chat', phase_id='P01', dispatch_ref='user-dispatch')
        directory = self.fixture.write_structured(card)
        plan = {'schema_version': 1, 'parent_task_id': parent, 'contract_revision': 1, 'plan_revision': 1,
                'phases': [{'phase_id': 'P01', 'state': 'active', 'depends_on': [], 'children': [child],
                            'budget': {'limits': {}, 'used': {}, 'reserved': {}}}]}
        (self.root / parent / 'phase-plan.json').write_text(json.dumps(plan), encoding='utf-8')
        title = metadata.title_for(card)
        with self.assertRaisesRegex(ValueError, 'distinct'):
            metadata.bind_thread(self.root, child, 'parent-chat', 'project-01', title)
        metadata.bind_thread(self.root, child, 'child-chat', 'project-01', title)
        if approved:
            metadata.record_approved_revisions(self.root, child, 1, 1, 'user-revision-1')
        return child, directory

    def receipt(self, parent, child, directory, rev=1, **overrides):
        summary = directory / f'closure/task-summary-r{rev}.md'
        summary.parent.mkdir(exist_ok=True)
        summary.write_text(f'Summary {rev}\n', encoding='utf-8')
        ref = {'file': summary.relative_to(directory).as_posix(), 'sha256': long_task.sha(summary)}
        data = dict(revision=rev, contract_revision=1, plan_revision=1,
                    revision_approval_ref='user-revision-1', child_task_id=child,
                    parent_task_id=parent, phase_id='P01', parent_thread_id='parent-chat',
                    child_thread_id='child-chat', outcome='delivered', result='checked',
                    budget='one used', open_items='none', in_flight='none', evidence=[ref], summary=ref)
        data.update(overrides)
        path = self.root / f'input-{rev}.json'
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def invoke(self, child, *args, exit_code=0):
        out = io.StringIO()
        with redirect_stdout(out):
            status = long_task.main(['--task-root', str(self.root), child, *args])
        self.assertEqual(status, exit_code, out.getvalue())
        return json.loads(out.getvalue())

    def submit(self, child, path, exit_code=0):
        return self.invoke(child, 'submit', '--thread-id', 'child-chat', '--input', str(path), exit_code=exit_code)

    def event(self, child, name, sha256, *args, thread='parent-chat', exit_code=0):
        return self.invoke(child, name, '--thread-id', thread, '--receipt-sha256', sha256, '--ref', 'human-or-observation',
                           *args, exit_code=exit_code)

    def test_isolated_research_pass_with_sent_event(self):
        parent = self.parent('research')
        child, folder = self.child(parent)
        path = self.receipt(parent, child, folder)
        initial = self.submit(child, path)
        self.assertEqual(initial['delivery'], 'pending')
        self.assertEqual(self.submit(child, path)['sha256'], initial['sha256'])
        digest = initial['sha256']
        with self.assertRaisesRegex(ValueError, 'human acceptance'):
            metadata.set_status(self.root, child, '已验收')
        self.event(child, 'decide', digest, '--decision', 'accepted', exit_code=2)
        sent = self.event(child, 'sent', digest, '--approval-ref', 'user-return-approval', thread='child-chat')
        self.assertEqual(sent['delivery'], 'sent')
        self.event(child, 'receive', digest, thread='wrong-chat', exit_code=2)
        self.assertEqual(self.event(child, 'receive', digest)['delivery'], 'received')
        self.event(child, 'decide', digest, '--decision', 'accepted')
        metadata.set_status(self.root, child, '已交付待笔记复核')
        with self.assertRaisesRegex(ValueError, 'notes decision'):
            metadata.set_status(self.root, child, '已验收')
        self.event(child, 'notes', digest, '--decision', 'approved')
        metadata.set_status(self.root, child, '已验收')
        scope = metadata.summarize(self.root, parent_task_id=parent)
        self.assertEqual((scope['top_level_count'], scope['child_count']), (0, 1))
        self.assertEqual(scope['tasks'][0]['status'], '已验收')

    def test_continuous_parent_cannot_lose_a_child_ledger(self):
        parent = self.parent('learning')
        path = self.root / parent / 'contract.md'
        card = metadata.load_structured_metadata(path, parent)
        card['parent_mode'] = 'continuous'
        metadata._set_status_fields(card, card['status'])
        metadata.write_metadata(path, card)
        import task_phases
        self.assertEqual(task_phases.inspect_plan(self.root, card, closing=True), {})
        self.child(parent)
        (path.parent / 'phase-plan.json').rename(path.parent / 'missing.json')
        with self.assertRaisesRegex(ValueError, 'phase-plan'):
            metadata.set_status(self.root, parent, '已取消')

    def test_child_phase_dependency_reservation_and_parent_close(self):
        parent = self.parent('research')
        child, folder = self.child(parent)
        path = self.root / parent / 'phase-plan.json'
        plan = json.loads(path.read_text(encoding='utf-8'))
        phase = plan['phases'][0]
        phase['phase_id'] = 'P99'
        path.write_text(json.dumps(plan), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'phase mismatch'):
            task_preflight.check_new_task(self.root, child)
        phase.update(phase_id='P01', depends_on=['P00'])
        plan['phases'].insert(0, dict(phase, phase_id='P00', children=[], depends_on=[]))
        path.write_text(json.dumps(plan), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'unmet'):
            metadata.set_status(self.root, child, '执行中')
        plan['phases'][0]['state'] = 'accepted'
        phase['budget'] = dict(limits={'steps': 4}, used={'steps': 1}, reserved={child: {'steps': 4}})
        path.write_text(json.dumps(plan), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'budget exceeded'):
            metadata.set_status(self.root, child, '执行中')
        phase['budget']['reserved'][child]['steps'] = 3
        path.write_text(json.dumps(plan), encoding='utf-8')
        metadata.set_status(self.root, child, '执行中')
        card = metadata.load_structured_metadata(folder / 'contract.md')
        with self.assertRaisesRegex(ValueError, 'reserved child steps'):
            task_loop.check_card(card, folder, dict(contract_revision=1, plan_revision=1,
                                                  approval='user-revision-1', max_attempts=4))
        with self.assertRaisesRegex(ValueError, 'Unfinished child'):
            metadata.set_status(self.root, parent, '已取消')
        with self.assertRaisesRegex(ValueError, 'settlement'):
            metadata.set_status(self.root, child, '已取消')
        metadata.set_status(self.root, child, '已取消', usage={'steps': 2})
        phase.update(state='cancelled', decision_ref='stop')
        path.write_text(json.dumps(plan), encoding='utf-8')
        metadata.set_status(self.root, parent, '已取消')

    def test_linked_renewal_and_parent_rechecks_receipt(self):
        parent = self.parent('research')
        child, folder = self.child(parent)
        metadata.set_status(self.root, child, '执行中')
        step = dict(id='prepare', action='draft', verify='read', failure_key='draft', depends_on=[], acceptance=['result'])
        plan = dict(steps=[step], approval='user-revision-1', contract_revision=1, plan_revision=1,
                    expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                    max_attempts=3, max_additional_retries=1, acceptance={'result': 'written'})
        path = folder / 'plan.json'
        path.write_text(json.dumps(plan), encoding='utf-8')
        state = task_loop.initial_state(folder, path)
        self.assertEqual(task_loop.next_decision(state, folder)['decision'], 'ready')
        (folder / 'approval.txt').write_text('approved', encoding='utf-8')
        from argparse import Namespace
        args = Namespace(plan=path, evidence='approval.txt', switch_reason=None)
        with self.assertRaisesRegex(ValueError, 'Linked'):
            task_loop.revise(state, folder, args)
        plan.update(plan_revision=2, approval='user-plan-2')
        step['action'] = 'revised draft'
        path.write_text(json.dumps(plan), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'approved child'):
            task_loop.renew(state, folder, args)
        metadata.record_approved_revisions(self.root, child, 1, 2, 'user-plan-2')
        self.assertEqual(task_loop.next_decision(state, folder)['decision'], 'review_contract')
        task_loop.renew(state, folder, args)
        self.assertEqual(task_loop.next_decision(state, folder)['decision'], 'ready')
        metadata.set_status(self.root, child, '已交付待验收')
        receipt = self.receipt(parent, child, folder, plan_revision=2, revision_approval_ref='user-plan-2')
        digest = self.submit(child, receipt)['sha256']
        self.event(child, 'receive', digest)
        self.event(child, 'decide', digest, '--decision', 'accepted')
        self.event(child, 'notes', digest, '--decision', 'skipped')
        metadata.set_status(self.root, child, '已验收')
        phase_path = self.root / parent / 'phase-plan.json'
        phases = json.loads(phase_path.read_text(encoding='utf-8'))
        phases['phases'][0]['state'] = 'accepted'
        phase_path.write_text(json.dumps(phases), encoding='utf-8')
        metadata.set_status(self.root, parent, '已交付待验收')
        (folder / 'closure/task-summary-r1.md').write_text('altered', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'changed'):
            metadata.set_status(self.root, parent, '已验收')

    def test_parallel_children_blocked(self):
        parent = self.parent('learning')
        child, folder = self.child(parent)
        metadata.set_status(self.root, child, '执行中')
        sibling = metadata.allocate_task_id(self.root, '2612')['task_id']
        card = metadata.load_structured_metadata(folder / 'contract.md')
        card.update(task_id=sibling, status='待复核')
        card['thread']['task_thread_id'] = 'sibling-chat'
        card['thread']['title_sync'].update(status='pending', expected_title=metadata.title_for(card))
        self.fixture.write_structured(card)
        path = self.root / parent / 'phase-plan.json'
        plan = json.loads(path.read_text(encoding='utf-8'))
        plan['phases'][0]['children'].append(sibling)
        path.write_text(json.dumps(plan), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'running'):
            metadata.set_status(self.root, sibling, '执行中')

    def test_notes_revision_keeps_business_decision_and_reopen_blocks_old_receipt(self):
        parent = self.parent('research')
        child, folder = self.child(parent)
        digest = self.submit(child, self.receipt(parent, child, folder))['sha256']
        self.event(child, 'receive', digest)
        self.event(child, 'decide', digest, '--decision', 'accepted')
        self.event(child, 'notes', digest, '--decision', 'returned')
        metadata.set_status(self.root, child, '笔记待修改')
        (folder / 'closure/new.md').write_text('revision', encoding='utf-8')
        self.invoke(child, 'notes', '--thread-id', 'parent-chat', '--receipt-sha256', digest,
                    '--ref', 'fresh decision', '--candidate', 'closure/new.md', '--decision', 'approved')
        metadata.set_status(self.root, child, '已验收')
        metadata.set_status(self.root, child, '待复核', reopen_ref='user reopen')
        with self.assertRaisesRegex(ValueError, 'approve'):
            metadata.set_status(self.root, child, '执行中')

    def test_learning_pull_return_and_revision(self):
        parent = self.parent('learning')
        child, folder = self.child(parent)
        first = self.submit(child, self.receipt(parent, child, folder, outcome='partial', in_flight='unknown'))
        digest = first['sha256']
        self.event(child, 'receive', digest)  # No send event needed for a manual parent read.
        self.event(child, 'decide', digest, '--decision', 'accepted_partial', '--disposition', 'defer', exit_code=2)
        self.event(child, 'decide', digest, '--decision', 'returned')
        second = self.submit(child, self.receipt(parent, child, folder, rev=2))
        self.assertEqual(second['revision'], 2)
        self.event(child, 'receive', digest, exit_code=2)
        self.assertEqual(second['delivery'], 'pending')
        self.event(child, 'receive', second['sha256'])
        self.event(child, 'decide', second['sha256'], '--decision', 'accepted')
        self.submit(child, self.receipt(parent, child, folder, rev=3), exit_code=2)
        (folder / second['receipt']['summary']['file']).write_text('drift', encoding='utf-8')
        self.invoke(child, 'status', exit_code=2)

    def test_partial_acceptance_requires_disposition(self):
        parent = self.parent('research')
        child, folder = self.child(parent)
        state = self.submit(child, self.receipt(parent, child, folder, outcome='partial', open_items='one check'))
        digest = state['sha256']
        self.event(child, 'receive', digest)
        result = self.event(child, 'decide', digest, '--decision', 'accepted_partial', exit_code=2)
        self.assertIn('disposition', result['error'])
        self.event(child, 'decide', digest, '--decision', 'accepted_partial', '--disposition', 'defer', exit_code=2)
        scope = dict(accepted='draft', remaining='one check', owner='parent', destination='P02', blocking=True)
        result = self.event(child, 'decide', digest, '--decision', 'accepted_partial', '--disposition', json.dumps(scope))
        self.assertEqual(result['events']['decide']['disposition'], scope)
        self.event(child, 'notes', digest, '--decision', 'skipped')
        metadata.set_status(self.root, child, '已验收')
        path = folder / 'receipts/1.decide.json'
        event = json.loads(path.read_text(encoding='utf-8'))
        event['thread_id'] = 'wrong-chat'
        path.write_text(json.dumps(event), encoding='utf-8')
        self.invoke(child, 'status', exit_code=2)

    def test_contract_change_invalidates_previous_acceptance_and_notes(self):
        parent = self.parent('research')
        child, folder = self.child(parent)
        path = self.receipt(parent, child, folder)
        first = self.submit(child, path)
        digest = first['sha256']
        self.event(child, 'receive', digest)
        self.event(child, 'decide', digest, '--decision', 'accepted')
        metadata.set_status(self.root, child, '已交付待笔记复核')
        self.event(child, 'notes', digest, '--decision', 'approved')
        log = folder / 'receipts'
        original = {p.name: p.read_bytes() for p in log.glob('1*.json')}

        metadata.record_approved_revisions(self.root, child, 2, 1, 'user-contract-2')
        self.assertEqual(metadata.load_card(folder)['status'], '已交付待验收')
        state = self.invoke(child, 'status')
        self.assertEqual(state['revision_status'], 'stale')
        self.assertEqual(state['sha256'], digest)
        self.assertEqual(state['events']['notes']['decision'], 'approved')
        self.assertIn('stale', self.submit(child, path, exit_code=2)['error'])
        for status in ('已交付待笔记复核', '已验收'):
            with self.assertRaisesRegex(ValueError, 'stale'):
                metadata.set_status(self.root, child, status)

        fresh = self.submit(child, self.receipt(parent, child, folder, rev=2,
                                                contract_revision=2, revision_approval_ref='user-contract-2'))
        self.assertEqual(fresh['revision_status'], 'current')
        self.assertEqual(fresh['events'], {})
        self.assertEqual(self.invoke(child, 'status', '--revision', '1')['events'], state['events'])
        with self.assertRaisesRegex(ValueError, 'human acceptance'):
            metadata.set_status(self.root, child, '已验收')
        self.event(child, 'receive', fresh['sha256'])
        self.event(child, 'decide', fresh['sha256'], '--decision', 'accepted')
        with self.assertRaisesRegex(ValueError, 'notes decision'):
            metadata.set_status(self.root, child, '已验收')
        self.event(child, 'notes', fresh['sha256'], '--decision', 'skipped')
        metadata.set_status(self.root, child, '已验收')
        self.assertEqual(original, {p.name: p.read_bytes() for p in log.glob('1*.json')})

    def test_plan_change_rejects_stale_receipt_events_and_new_submission(self):
        parent = self.parent('learning')
        child, folder = self.child(parent)
        first = self.submit(child, self.receipt(parent, child, folder))
        digest = first['sha256']
        self.event(child, 'receive', digest)
        metadata.record_approved_revisions(self.root, child, 1, 2, 'user-plan-2')
        self.assertIn('stale', self.event(child, 'decide', digest, '--decision', 'accepted', exit_code=2)['error'])
        self.assertIn('stale', self.submit(child, self.receipt(parent, child, folder, rev=2,
                                                              revision_approval_ref='user-plan-2'), exit_code=2)['error'])
        self.assertIn('stale', self.submit(child, self.receipt(parent, child, folder, rev=2,
                                                              plan_revision=2), exit_code=2)['error'])
        self.assertEqual(self.invoke(child, 'status')['revision_status'], 'stale')
        self.assertFalse((folder / 'receipts/1.decide.json').exists())
        with self.assertRaisesRegex(ValueError, 'stale'):
            metadata.set_status(self.root, child, '已验收')
        for contract, plan, approval in ((1, 1, 'old'), (1, 2, 'replacement'), (1, 4, 'skip'),
                                          (1, 3, 'user-plan-2')):
            with self.assertRaises(ValueError):
                metadata.record_approved_revisions(self.root, child, contract, plan, approval)

    def test_legacy_receipt_stays_unusable_after_approval_is_recorded(self):
        parent = self.parent('learning')
        child, folder = self.child(parent, approved=False)
        path = self.receipt(parent, child, folder)
        self.assertIn('no recorded approved', self.submit(child, path, exit_code=2)['error'])
        legacy = long_task.read(path)
        del legacy['revision_approval_ref']
        log = folder / 'receipts'
        log.mkdir(exist_ok=True)
        long_task.save(log / '1.json', legacy)
        digest = long_task.sha(log / '1.json')
        for name, decision in (('received', None), ('decide', 'accepted'), ('notes', 'skipped')):
            long_task.save(log / f'1.{name}.json', dict(receipt_sha256=digest, thread_id='parent-chat',
                                                      ref='legacy-record', decision=decision))
        self.assertEqual(self.invoke(child, 'status')['revision_status'], 'missing_approval')
        with self.assertRaisesRegex(ValueError, 'no recorded approved'):
            metadata.set_status(self.root, child, '已验收')
        metadata.record_approved_revisions(self.root, child, 1, 1, 'user-revision-1')
        with self.assertRaisesRegex(ValueError, 'stale'):
            metadata.set_status(self.root, child, '已验收')
        self.submit(child, self.receipt(parent, child, folder, rev=2))
        self.assertEqual(self.invoke(child, 'status', '--revision', '1')['sha256'], digest)

    def test_approval_change_and_closure_are_serialized(self):
        parent = self.parent('research')
        child, folder = self.child(parent)
        digest = self.submit(child, self.receipt(parent, child, folder))['sha256']
        self.event(child, 'receive', digest)
        self.event(child, 'decide', digest, '--decision', 'accepted')
        self.event(child, 'notes', digest, '--decision', 'skipped')
        entered, resume = Event(), Event()
        original_write = metadata.write_metadata

        def pause_write(*args):
            entered.set()
            self.assertTrue(resume.wait(5))
            original_write(*args)

        with patch.object(metadata, 'write_metadata', side_effect=pause_write), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(metadata.record_approved_revisions, self.root, child, 1, 2, 'user-plan-2')
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaisesRegex(ValueError, 'busy'):
                    metadata.set_status(self.root, child, '已验收')
            finally:
                resume.set()
            pending.result()
        with self.assertRaisesRegex(ValueError, 'stale'):
            metadata.set_status(self.root, child, '已验收')

    def test_type_source_and_concurrent_independent_sequences(self):
        with self.assertRaisesRegex(ValueError, 'explicit user'):
            metadata.allocate_task_id(self.root, task_type='learning', year='2026')
        with self.assertRaisesRegex(ValueError, 'not --month'):
            metadata.allocate_task_id(self.root, '2612', 'research', 'user-start')
        with self.assertRaisesRegex(ValueError, 'only for S/L'):
            metadata.allocate_task_id(self.root, year='2026')
        kinds = ['execution', 'research', 'learning'] * 6
        def allocate(kind):
            period = {'month': '2612'} if kind == 'execution' else {'year': '2026'}
            return metadata.allocate_task_id(self.root, task_type=kind, type_source='user-start', **period)['task_id']
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(allocate, kinds))
        self.assertEqual(len(set(ids)), len(kinds))
        for prefix, period in (('T', '2612'), ('S', '2026'), ('L', '2026')):
            self.assertEqual(sorted(x for x in ids if x.startswith(prefix)), [f'{prefix}-{period}-{i:03d}' for i in range(1, 7)])
        self.assertEqual(metadata.allocate_task_id(self.root, task_type='research', type_source='user-start', year='2027')['task_id'], 'S-2027-001')
        (self.root / 'L-2026-999').mkdir()
        self.assertEqual(allocate('learning'), 'L-2026-1000')
        card = self.fixture.metadata('S-2026-002')
        card.update(task_type='research', type_source='wrong-ref')
        self.fixture.write_structured(card)
        with self.assertRaisesRegex(ValueError, 'allocation record'):
            task_preflight.check_new_task(self.root, card['task_id'])
        card['task_type'] = 'learning'
        with self.assertRaisesRegex(ValueError, 'prefix'):
            metadata.validate_metadata(card)

    def test_calendar_boundary_and_monthly_parent_compatibility(self):
        utc = timezone.utc
        for instant, year, expected in (
            (datetime(2026, 11, 30, 16, tzinfo=utc), '2026', 'S-2026-001'),
            (datetime(2026, 12, 31, 15, 59, tzinfo=utc), '2026', 'S-2026-002'),
            (datetime(2026, 12, 31, 16, tzinfo=utc), '2027', 'S-2027-001'),
        ):
            with patch.object(metadata, 'current_year', return_value=metadata.current_year(instant)):
                result = metadata.allocate_task_id(self.root, task_type='research', type_source='user-start')
            self.assertEqual((result['year'], result['task_id']), (year, expected))
        parent = self.parent('research', legacy_id='S-2612-999')
        child, folder = self.child(parent)
        result = self.submit(child, self.receipt(parent, child, folder))
        self.assertEqual(self.event(child, 'receive', result['sha256'])['delivery'], 'received')

    def unbound_card(self, kind, project_id='project-01'):
        task_id = metadata.allocate_task_id(self.root, task_type=kind, type_source='user-start', year='2026')['task_id']
        card = self.fixture.metadata(task_id, task_thread_id=None)
        card.update(task_type=kind, type_source='user-start')
        card['thread']['project_id'] = project_id
        self.fixture.write_structured(card)
        if kind == 'research':
            from research_task import record
            record(self.root, task_id, card['thread']['source_thread_id'], 0, {'kind': 'init'})
        return task_id, metadata.title_for(card)

    def test_thread_owner_is_unique_within_project(self):
        owner = self.parent('research')
        contender, title = self.unbound_card('learning')
        path = self.root / contender / 'contract.md'
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, f'already bound to {owner}'):
            metadata.bind_thread(self.root, contender, 'parent-chat', 'project-01', title)
        self.assertEqual(before, path.read_bytes())
        owner_card = metadata.load_card(self.root / owner)
        metadata.bind_thread(self.root, owner, 'parent-chat', 'project-01', metadata.title_for(owner_card))
        other, other_title = self.unbound_card('learning', 'project-02')
        metadata.bind_thread(self.root, other, 'parent-chat', 'project-02', other_title)

    def test_existing_duplicate_blocks_preflight_and_parent_receipt(self):
        owner = self.parent('research')
        child, folder = self.child(owner)
        receipt = self.receipt(owner, child, folder)
        contender, title = self.unbound_card('learning')
        path = self.root / contender / 'contract.md'
        card = metadata.load_structured_metadata(path, contender)
        owner_card = metadata.load_card(self.root / owner)
        card['thread']['task_thread_id'] = owner_card['thread']['task_thread_id']
        card['thread']['title_sync'] = dict(owner_card['thread']['title_sync'], expected_title=title, observed_title=title)
        metadata.write_metadata(path, card)
        with self.assertRaisesRegex(ValueError, f'already bound to {contender}'):
            task_preflight.check_new_task(self.root, owner)
        result = self.submit(child, receipt, exit_code=2)
        self.assertIn(contender, result['error'])
        self.assertFalse((folder / 'receipts').exists())

    def test_concurrent_binding_cannot_claim_same_thread(self):
        first, first_title = self.unbound_card('research')
        second, second_title = self.unbound_card('learning')
        writing, resume = Event(), Event()
        original_write = metadata.write_metadata

        def pause_write(path, card):
            writing.set()
            self.assertTrue(resume.wait(5))
            return original_write(path, card)

        with patch.object(metadata, 'write_metadata', side_effect=pause_write), ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(metadata.bind_thread, self.root, first, 'shared-chat', 'project-01', first_title)
            try:
                self.assertTrue(writing.wait(5))
                with self.assertRaisesRegex(ValueError, 'writer is busy'):
                    metadata.bind_thread(self.root, second, 'shared-chat', 'project-01', second_title)
            finally:
                resume.set()
            self.assertTrue(result.result(timeout=5)['ok'])
        with self.assertRaisesRegex(ValueError, f'already bound to {first}'):
            metadata.bind_thread(self.root, second, 'shared-chat', 'project-01', second_title)
