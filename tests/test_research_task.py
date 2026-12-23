import json
from pathlib import Path
import tempfile
import unittest

import test_task_metadata
import research_task as research
import task_metadata as metadata
import task_phases
import task_preflight


class ResearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.id = metadata.allocate_task_id(self.root, task_type='research', type_source='start', year='2026')['task_id']
        self.fixture = test_task_metadata.TaskMetadataTests()
        self.fixture.root = self.root
        self.card = self.fixture.metadata(self.id, task_thread_id=None, status='待复核')
        self.card.update(task_type='research', type_source='start')
        self.fixture.write_structured(self.card)
        self.path = self.root / self.id / research.FILE
        self.revision = 0

    def initialize(self, charter=True):
        research.record(self.root, self.id, self.card['thread']['source_thread_id'], 0, {'kind': 'init'})
        task_preflight.check_new_task(self.root, self.id, metadata.title_for(self.card))
        metadata.bind_thread(self.root, self.id, 'research-chat', 'project-01', metadata.title_for(self.card))
        if charter:
            self.add('charter', theme='Agents', scope='Memory, planning and evaluation')

    def add(self, kind, ref=None, **fields):
        snapshot = research.record(self.root, self.id, 'research-chat', self.revision,
                                   dict(kind=kind, ref=ref or f'turn-{self.revision}', **fields))
        self.revision = snapshot['revision']
        return snapshot

    def route(self, level='B'):
        return self.add('route', issue='Q01', level=level,
                        reason='unclear_link' if level in ('C', 'D') else 'Informs memory evaluation',
                        title='Cross-domain prompt')

    def drift(self, trigger, decision='clear'):
        return self.add('drift', issue='Q01', trigger=trigger, decision=decision, reason='Checked against approved scope')

    def claim(self):
        return self.add('knowledge', issue='Q01', claim_id='K01', state='hypothesis',
                        claim='Memory might improve completion', evidence='source-1', conditions='Test workload',
                        strength='unverified', checked_on='2026-12-23', moc='Agent Memory')

    def test_new_s_requires_initialization_and_approved_charter(self):
        with self.assertRaisesRegex(ValueError, 'Initialize'):
            task_preflight.check_new_task(self.root, self.id)
        self.initialize(charter=False)
        with self.assertRaisesRegex(ValueError, 'Confirm the research charter'):
            metadata.set_status(self.root, self.id, '执行中')
        self.add('charter', theme='Agents', scope='Memory')
        metadata.set_status(self.root, self.id, '执行中')

    def test_mistake_is_excluded_and_cannot_be_experiment_or_knowledge(self):
        self.initialize()
        state = self.route('D')
        self.assertEqual(state['routing']['Q01']['decision'], 'pending')
        self.assertNotIn('Cross-domain prompt', self.path.read_text(encoding='utf-8'))
        self.assertEqual(state['agenda'], {})
        with self.assertRaisesRegex(ValueError, 'not admitted'):
            self.claim()
        self.add('decide', issue='Q01', decision='mistaken')
        with self.assertRaisesRegex(ValueError, 'not admitted'):
            self.add('experiment', issue='Q01', child='T-2612-001', phase='P01')
        self.assertEqual(research.load(self.root, self.id)['agenda'], {})
        self.assertNotIn('Q01', json.dumps(research.recovery(research.load(self.root, self.id))))

    def test_scope_confirmation_is_separate_from_admission_and_drift(self):
        self.initialize()
        self.route('C')
        self.add('decide', issue='Q01', decision='admit', title='Evaluation', reason='Compare feedback loops')
        self.claim()
        self.drift('review', 'review')
        with self.assertRaisesRegex(ValueError, 'direction check'):
            self.claim()
        self.add('route', issue='Q02', level='A', title='Control', reason='Control')
        other = self.add('experiment', issue='Q02', child='T-2612-002', phase='P01')
        self.assertEqual(list(research.recovery(other)['agenda']), ['Q02'])
        with self.assertRaisesRegex(ValueError, 'Pending drift'):
            self.drift('dispatch')
        self.drift('review', 'refocus')
        self.assertEqual(self.claim()['knowledge']['K01']['publication'], 'candidate_only')
        self.add('charter', theme='Agents', scope='Evaluation', affected=['Q01'])
        recovered = research.recovery(research.load(self.root, self.id))
        self.assertEqual(list(recovered['agenda']), ['Q02'])
        self.assertIn('T-2612-002', recovered['experiment_refs'])
        self.assertEqual(recovered['recheck_issues'], ['Q01'])
        self.drift('review')
        with self.assertRaisesRegex(ValueError, 'current charter'):
            self.claim()
        self.add('agenda', issue='Q01', state='prioritized', relation='Evaluation', next_step='Controls')
        self.claim()
        self.assertEqual(research.load(self.root, self.id)['charter_revision'], 2)

    def test_dispatch_uses_research_approval_and_existing_phase_budget(self):
        self.initialize()
        metadata.set_status(self.root, self.id, '执行中')
        self.route()
        child = self.fixture.metadata('T-2612-001', task_thread_id=None, status='待复核')
        child['thread']['source_thread_id'] = 'research-chat'
        child.update(parent_task_id=self.id, parent_thread_id='research-chat', phase_id='P01', dispatch_ref='launch')
        self.fixture.write_structured(child)
        phase = dict(phase_id='P01', state='ready', depends_on=[], children=[child['task_id']],
                     budget=dict(limits={'steps': 1}, used={'steps': 0}, reserved={child['task_id']: {'steps': 1}}))
        (self.root / self.id / 'phase-plan.json').write_text(json.dumps(dict(schema_version=1,
            parent_task_id=self.id, contract_revision=1, plan_revision=1, phases=[phase])), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'matching dispatch approval'):
            task_phases.check_dispatch(self.root, child)
        self.add('experiment', ref='launch', issue='Q01', child=child['task_id'], phase='P01')
        self.assertEqual(task_phases.check_dispatch(self.root, child), {'steps': 1})
        with self.assertRaisesRegex(ValueError, 'matching dispatch approval'):
            task_phases.check_dispatch(self.root, dict(child, dispatch_ref='another-ref'))
        self.drift('adjacent', 'review')
        with self.assertRaisesRegex(ValueError, 'direction check'):
            task_phases.check_dispatch(self.root, child)

    def test_dormancy_stale_revision_and_wrong_chat(self):
        self.initialize()
        self.add('activity', state='dormant')
        before = self.path.read_bytes()
        for chat, revision, error in (('other-chat', self.revision, 'bound S chat'),
                                      ('research-chat', 0, 'revision changed')):
            with self.assertRaisesRegex(ValueError, error):
                research.record(self.root, self.id, chat, revision, {'kind': 'activity', 'state': 'tracking', 'ref': 'r'})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.add('activity', state='exploring')['activity'], 'exploring')

    def test_continuous_start_and_exit_without_plan(self):
        self.card['parent_mode'] = 'continuous'
        metadata.write_metadata(self.path.parent / 'contract.md', self.card)
        self.initialize(charter=False)
        self.assertEqual(research.load(self.root, self.id)['charter']['approval_ref'], 'start')
        result = metadata.set_status(self.root, self.id, '执行中')
        self.assertTrue(result['expected_title'].endswith('【进行中】'))
        metadata.set_status(self.root, self.id, '已取消')


if __name__ == '__main__':
    unittest.main()
