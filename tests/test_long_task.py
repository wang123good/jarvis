import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest

import test_task_metadata
import long_task
import task_metadata as metadata
import task_preflight


class LongTaskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.fixture = test_task_metadata.TaskMetadataTests()
        self.fixture.root = self.root

    def parent(self, kind):
        parent = metadata.allocate_task_id(self.root, '2612', kind, 'user-start')
        card = self.fixture.metadata(parent['task_id'], task_thread_id=None)
        card.update(task_type=kind, type_source='user-start')
        self.fixture.write_structured(card)
        title = metadata.title_for(card)
        task_preflight.check_new_task(self.root, card['task_id'], title)
        with self.assertRaisesRegex(ValueError, 'project'):
            metadata.bind_thread(self.root, card['task_id'], 'parent-chat', 'wrong-project', title)
        metadata.bind_thread(self.root, card['task_id'], 'parent-chat', 'project-01', title)
        return card['task_id']

    def child(self, parent):
        child = metadata.allocate_task_id(self.root, '2612')['task_id']
        card = self.fixture.metadata(child, task_thread_id=None, status='已交付待验收')
        card['thread']['source_thread_id'] = 'parent-chat'
        card.update(parent_task_id=parent, parent_thread_id='parent-chat', phase_id='P01', dispatch_ref='user-dispatch')
        directory = self.fixture.write_structured(card)
        title = metadata.title_for(card)
        with self.assertRaisesRegex(ValueError, 'distinct'):
            metadata.bind_thread(self.root, child, 'parent-chat', 'project-01', title)
        metadata.bind_thread(self.root, child, 'child-chat', 'project-01', title)
        return child, directory

    def receipt(self, parent, child, directory, rev=1, **overrides):
        summary = directory / f'closure/task-summary-r{rev}.md'
        summary.parent.mkdir(exist_ok=True)
        summary.write_text(f'Summary {rev}\n', encoding='utf-8')
        ref = {'file': summary.relative_to(directory).as_posix(), 'sha256': long_task.sha(summary)}
        data = dict(revision=rev, contract_revision=1, plan_revision=rev, child_task_id=child,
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
        result = self.event(child, 'decide', digest, '--decision', 'accepted_partial', '--disposition', 'parent P02')
        self.assertEqual(result['events']['decide']['disposition'], 'parent P02')
        self.event(child, 'notes', digest, '--decision', 'skipped')
        metadata.set_status(self.root, child, '已验收')
        path = folder / 'receipts/1.decide.json'
        event = json.loads(path.read_text(encoding='utf-8'))
        event['thread_id'] = 'wrong-chat'
        path.write_text(json.dumps(event), encoding='utf-8')
        self.invoke(child, 'status', exit_code=2)

    def test_type_source_and_concurrent_independent_sequences(self):
        with self.assertRaisesRegex(ValueError, 'explicit user'):
            metadata.allocate_task_id(self.root, '2612', 'learning')
        kinds = ['execution', 'research', 'learning'] * 6
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda kind: metadata.allocate_task_id(self.root, '2612', kind, 'user-start')['task_id'], kinds))
        self.assertEqual(len(set(ids)), len(kinds))
        for prefix in 'TSL':
            self.assertEqual(sorted(x for x in ids if x.startswith(prefix)), [f'{prefix}-2612-{i:03d}' for i in range(1, 7)])
        self.assertEqual(metadata.allocate_task_id(self.root, '2701', 'research', 'user-start')['task_id'], 'S-2701-001')
        (self.root / 'L-2612-999').mkdir()
        self.assertEqual(metadata.allocate_task_id(self.root, '2612', 'learning', 'user-start')['task_id'], 'L-2612-1000')
        card = self.fixture.metadata('S-2612-002')
        card.update(task_type='research', type_source='wrong-ref')
        self.fixture.write_structured(card)
        with self.assertRaisesRegex(ValueError, 'allocation record'):
            task_preflight.check_new_task(self.root, card['task_id'])
        card['task_type'] = 'learning'
        with self.assertRaisesRegex(ValueError, 'prefix'):
            metadata.validate_metadata(card)
