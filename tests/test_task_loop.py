from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import test_task_metadata
import task_metadata


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


class TaskLoopTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        scripts = root / 'scripts'
        scripts.mkdir()
        for name in ('task_loop.py', 'resolve_environment.py', 'task_metadata.py', 'task_phases.py'):
            shutil.copyfile(SCRIPTS / name, scripts / name)
        self.cli = [sys.executable, str(scripts / 'task_loop.py'), 'TEST-LOOP']
        self.directory = root / '.local/tasks/TEST-LOOP'
        self.directory.mkdir(parents=True)
        self.contract = self.directory / 'contract.md'
        self.contract.write_text('Approved test fixture', encoding='utf-8')

    def call(self, *args, error=False):
        result = subprocess.run([*self.cli, *args], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2 if error else 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def steps(self):
        return [
            {'id': 'prepare', 'depends_on': [], 'acceptance': [], 'action': 'prepare',
             'verify': 'check preparation', 'failure_key': 'prepare'},
            {'id': 'finish', 'depends_on': ['prepare'], 'acceptance': ['result'], 'action': 'finish',
             'verify': 'check result', 'failure_key': 'finish'},
        ]

    def write(self, name, content):
        target = self.directory / name
        target.write_text(content, encoding='utf-8')
        return target

    def init(self, max_attempts=4):
        spec = {'contract_revision': 1, 'plan_revision': 1, 'approval': 'test fixture',
                'expires_at': (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                'max_attempts': max_attempts, 'max_additional_retries': 1,
                'acceptance': {'result': 'Result verified'}, 'steps': self.steps()}
        return self.call('init', str(self.write('plan.json', json.dumps(spec))))

    def claim(self, expected):
        claim = self.call('next')
        self.assertEqual(claim['decision'], 'execute')
        self.assertEqual(claim['attempt']['step']['id'], expected)
        return claim['attempt']['id']

    def record(self, attempt, outcome, filename):
        self.write(filename, f'{attempt} {outcome}')
        return self.call('record', attempt, outcome, '--evidence', filename)

    def test_failed_step_replans_and_recovers_in_fresh_process(self):
        self.init()
        failed = self.claim('prepare')
        self.record(failed, 'failed', 'failure.txt')
        replacement = self.steps()
        replacement[0]['action'] = 'correct the preparation input'
        new_plan = self.write('replacement.json', json.dumps({'plan_revision': 2, 'steps': replacement}))
        self.call('replan', str(new_plan), '--evidence', 'failure.txt')

        active = self.claim('prepare')
        self.assertEqual(self.call('status')['decision'], 'reconcile')
        self.assertEqual(self.call('next')['attempt']['id'], active)
        self.record(active, 'unknown', 'unknown.txt')
        self.assertEqual(self.call('next')['decision'], 'reconcile')
        self.record(active, 'passed', 'actual-preparation.txt')
        self.assertEqual(self.call('pause')['decision'], 'paused')
        self.assertEqual(self.call('next')['decision'], 'paused')
        self.assertEqual(self.call('resume')['decision'], 'ready')
        finished = self.record(self.claim('finish'), 'passed', 'result.txt')
        self.assertEqual(finished['decision'], 'ready_to_deliver')
        self.assertEqual(finished['acceptance_evidence']['result'][0]['file'], 'result.txt')
        self.assertEqual(self.call('status')['state']['attempts_used'], 3)
        self.assertEqual(self.call('status')['state']['failures'], {'prepare': 1})

        self.write('actual-preparation.txt', 'altered evidence')
        self.assertEqual(self.call('next')['decision'], 'revalidate')

    def test_budget_and_contract_changes_block_claims(self):
        self.init(max_attempts=1)
        attempt = self.claim('prepare')
        self.call('record', attempt, 'passed', '--evidence', 'missing.txt', error=True)
        self.assertEqual(self.call('status')['decision'], 'reconcile')
        self.record(attempt, 'not-run', 'reconciliation.txt')
        self.assertEqual(self.call('next')['decision'], 'budget_exhausted')
        self.contract.write_text('Changed approval basis', encoding='utf-8')
        self.assertEqual(self.call('next')['decision'], 'review_contract')

    def test_card_status_title_reconciliation_and_renewal(self):
        fixture = test_task_metadata.TaskMetadataTests()
        fixture.root = self.directory.parent
        card = fixture.metadata()
        task_id = card['task_id']
        self.directory = fixture.write_structured(card)
        self.contract = self.directory / 'contract.md'
        self.cli[-1] = task_id
        self.init()
        task_metadata.check_title(fixture.root, task_id, task_metadata.title_for(card), '2026-12-03T10:00:00+08:00')
        self.assertEqual(self.call('status')['decision'], 'ready')
        task_metadata.set_status(fixture.root, task_id, '已暂停')
        self.assertEqual(self.call('next')['decision'], 'card_blocked')
        task_metadata.set_status(fixture.root, task_id, '执行中')
        attempt = self.claim('prepare')
        with self.assertRaisesRegex(ValueError, 'active'):
            task_metadata.set_status(fixture.root, task_id, '已交付待验收')
        self.record(attempt, 'failed', 'failed.txt')
        with self.contract.open('a', encoding='utf-8') as stream:
            stream.write('new scope')
        self.assertEqual(self.call('next')['decision'], 'review_contract')
        spec = json.loads((self.directory / 'plan.json').read_text(encoding='utf-8'))
        spec.update(contract_revision=2, approval='updated authority')
        path = self.write('renew.json', json.dumps(spec))
        self.assertEqual(self.call('renew', str(path), '--evidence', 'failed.txt')['decision'], 'ready')
        state = self.call('status')['state']
        self.assertEqual((state['attempts_used'], state['failures']), (1, {'prepare': 1}))

    def test_no_progress_requires_explicit_new_approach(self):
        self.init()
        for index in range(2):
            self.record(self.claim('prepare'), 'failed', f'failure-{index}.txt')
        self.assertEqual(self.call('resume')['decision'], 'no_progress')
        replacement = dict(plan_revision=2, steps=self.steps())
        path = self.write('new.json', json.dumps(replacement))
        args = ('replan', str(path), '--evidence', 'failure-1.txt', '--switch-reason', 'alternate input')
        self.call(*args, error=True)
        replacement['steps'][0].update(action='obtain a different input', failure_key='input')
        self.write('new.json', json.dumps(replacement))
        self.assertEqual(self.call(*args)['decision'], 'ready')
        state = self.call('status')['state']
        self.assertEqual((state['no_progress'], state['attempts_used'], state['failures']), (0, 2, {'prepare': 2}))
