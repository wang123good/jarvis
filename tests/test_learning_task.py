import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_task_metadata as fixtures
import learning_task as learning
import learning_memory as memory
import brain_router


def event(kind, day=1, **data):
    return dict(kind=kind, date=f'2026-01-{day:02}', ref=f'user-{day}', **data)


CHARTER = event('charter', theme='AI', scope='Agents', goal='Build', baseline='Unknown', moc='index.md')
UNIT = event('unit', unit='U1', issue='Q1', title='Agent', source='Book', next_step='Explain',
             skills=[dict(name='Tools', target='K3', core=True)])


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.state = learning.replay([CHARTER, event('route', issue='Q1', level='B'), UNIT])
        self.unit = self.state['units']['U1']
        self.skill = self.unit['skills']['Tools']

    def add(self, kind, day=1, **data):
        learning.apply(self.state, event(kind, day, unit='U1', **data))

    def quiz(self, day=1, prompt='Explain', level='K3', transfer=False):
        self.add('quiz', day, id=str(day), type='stage', questions=[dict(skill='Tools', level=level,
                 prompt=prompt, transfer=transfer, rubric='Hidden marking key', source='Chapter 2')])

    def answer(self, day=1, mode='independent', score=4, critical=False):
        self.add('answer', day, id=str(day), index=1, mode=mode, score=score, critical=critical,
                 feedback='Feedback', error='Confusion', remedy='Compare')

    def test_reading_hints_variants_and_delayed_transfer(self):
        self.add('read')
        self.assertEqual(self.skill['state'], '已接触')
        self.quiz()
        self.answer(mode='hinted')
        self.assertEqual(self.unit['assessment'], 'needs_review')
        self.assertEqual(self.state['results'][0]['percent'], 0)
        self.quiz(2, 'Design')
        self.answer(2)
        self.assertEqual(self.skill['state'], '独立掌握')
        self.assertEqual(self.skill['due'], '2026-01-03')
        self.quiz(9, 'Transfer', 'K5', True)
        self.answer(9)
        self.assertEqual(self.skill['state'], '稳定掌握')
        self.quiz(10, 'Other')
        self.answer(10, critical=True)
        self.assertEqual(self.skill['state'], '待巩固')
        self.assertEqual(self.unit['assessment'], 'needs_review')
        with self.assertRaisesRegex(ValueError, 'variant'):
            self.quiz(11, 'Other')

    def test_repeat_does_not_prove_transfer_or_retention(self):
        self.quiz()
        self.answer()
        with self.assertRaisesRegex(ValueError, 'new problem'):
            self.quiz(10, transfer=True)
        self.quiz(10)
        self.answer(10)
        self.assertEqual(self.skill['state'], '独立掌握')
        self.assertEqual(learning.report(learning.replay([]), '2026-01-01')['activity'], 'no_learning_journal')

    def test_weak_level_or_insufficient_score_cannot_pass(self):
        self.quiz(level='K2')
        self.answer()
        self.assertEqual(self.skill['state'], '初步理解')
        self.assertFalse(self.state['results'][-1]['passed'])
        self.quiz(2)
        self.answer(2, score=3)
        self.assertFalse(self.state['results'][-1]['passed'])

    def test_no_answer_leak_and_skip_does_not_certify(self):
        self.quiz()
        out = learning.report(self.state, '2026-01-01', True)
        self.assertNotIn('Hidden', json.dumps(out))
        self.assertEqual(out['quiz']['prompt'], 'Explain')
        self.add('defer', id='1', until='2026-01-03')
        self.assertNotIn('prompt', learning.report(self.state, '2026-01-02')['quiz'])
        self.add('skip', id='1')
        self.assertEqual(self.unit['assessment'], 'untested')

    def test_unrelated_not_recovered(self):
        for level in ('C', 'D'):
            state = learning.replay([CHARTER, event('route', issue='Q1', level=level)])
            learning.apply(state, event('decide', issue='Q1', decision='mistaken'))
            with self.assertRaisesRegex(ValueError, 'admitted'):
                learning.apply(state, UNIT)
            self.assertNotIn('Q1', json.dumps(learning.report(state, '2026-01-01', True)))

    def test_scoped_review_defer_and_revision(self):
        self.quiz()
        self.add('defer', id='1', until='2026-01-05')
        learning.apply(self.state, dict(UNIT, unit='U2', issue='Q2', level='A'))
        learning.apply(self.state, event('plan', unit='U2', active=True, next_step='Practice'))
        learning.apply(self.state, event('quiz', unit='U2', id='other', type='quick',
                       questions=self.state['quizzes']['U1']['questions']))
        self.assertEqual(learning.report(self.state, '2026-01-01', True)['quiz']['id'], 'other')
        self.add('direction', decision='review')
        with self.assertRaisesRegex(ValueError, 'direction'):
            self.add('read')
        learning.apply(self.state, event('read', unit='U2'))
        self.assertNotIn('U1', learning.report(self.state, '2026-01-01', True)['units'])
        learning.apply(self.state, event('charter', 2, theme='AI', goal='Revised', affected=['U1']))
        self.assertFalse(self.unit['active'])
        self.assertTrue(self.state['units']['U2']['active'])
        self.assertEqual(list(self.state['quizzes']), ['U2'])
        self.assertTrue(self.state['results'][0]['superseded'])
        self.assertEqual(self.state['charter']['moc'], 'index.md')

    def test_minimal_learning_route_cannot_override_pending_issue(self):
        state = learning.replay([event('charter', theme='Agents'), event('route', issue='Q1', level='C')])
        with self.assertRaisesRegex(ValueError, 'admitted'):
            learning.apply(state, dict(UNIT, level='A'))

    def test_chat_revision_and_memory_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = fixtures.TaskMetadataTests()
            root = fixture.root = Path(tmp)
            card = fixture.metadata('L-2026-001')
            card.update(task_type='learning', type_source='start')
            folder = fixture.write_structured(card)
            def record(rev, data, chat='thread-01'):
                return learning.record(root, folder.name, chat, rev, data)
            with self.assertRaisesRegex(ValueError, 'bound'):
                record(0, CHARTER, 'other')
            record(0, CHARTER)
            with self.assertRaisesRegex(ValueError, 'Stale'):
                record(0, CHARTER)
            record(1, event('route', issue='Q1', level='A'))
            record(2, UNIT)
            evidence = event('memory', unit='U1', status='applied', suite={}, report='review-1',
                             source_review='reviewed', application='answer', other_thread='thread-01')
            with self.assertRaisesRegex(ValueError, 'another chat'):
                record(3, evidence)
            evidence['other_thread'] = 'another'
            audit = dict(moc='index.md', metrics={}, files={}, checked_at='today', M1=True, M2=True, M3=False)
            with patch.object(memory, 'run_suite', return_value=audit):
                with self.assertRaisesRegex(ValueError, 'MOC checks'):
                    record(3, evidence)
                audit['M3'] = True
                record(3, evidence)
            state = learning.replay(learning.read(root, folder.name)[-1]['events'])
            self.assertEqual(state['units']['U1']['memory']['status'], 'applied')
            self.assertEqual(state['units']['U1']['assessment'], 'untested')

    def test_first_unit_uses_initiation_and_later_moc_preserves_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = fixtures.TaskMetadataTests()
            root = fixture.root = Path(tmp).resolve()
            card = fixture.metadata('L-2026-001')
            card.update(task_type='learning', type_source='start', parent_mode='continuous')
            import task_metadata
            task_metadata._set_status_fields(card, card['status'])
            fixture.write_structured(card)
            def record(revision, item):
                return learning.record(root, card['task_id'], 'thread-01', revision, item)['events']
            events = record(0, dict(UNIT, level='A'))
            self.assertEqual(events[0]['ref'], 'start')
            record(2, event('read', unit='U1'))
            events = record(3, event('charter', 2, theme=card['task_name'], affected=[], moc='index.md'))
            state = learning.replay(events)
            self.assertTrue(state['units']['U1']['active'])
            self.assertEqual(state['units']['U1']['skills']['Tools']['state'], '已接触')
            self.assertEqual(state['charter']['moc'], 'index.md')


class MemoryTests(unittest.TestCase):
    def test_real_router_filters_and_wikilinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            config = json.loads((fixtures.ROOT / '.codex/obsidian-kb.json').read_text(encoding='utf-8'))
            for scope in brain_router.project_scopes(config):
                (vault / scope.root).mkdir(parents=True, exist_ok=True)
            root = config['layers']['domain'][0]
            index, target = root + '/Index.md', root + '/Alpha.md'
            (vault / index).write_text('---\nstatus: active\n---\n[[Alpha]]', encoding='utf-8')
            suite = dict(moc=index, cases=[dict(group=g, query=q, expected=[target]) for g, q in
                         [('exact', 'Alpha'), ('natural', 'Alpha example'), ('cross', 'Alpha application')]])
            for status in ('review', 'active'):
                (vault / target).write_text(f'---\nstatus: {status}\n---\nAlpha example application', encoding='utf-8')
                result = memory.audit(config, vault, suite)
                self.assertTrue(result['M1'] and result['M2'])
                self.assertEqual(result['M3'], status == 'active')
            with patch.object(brain_router, 'build_project_context', side_effect=AssertionError):
                result = memory.audit(config, vault, dict(tier='incremental', moc=index, changed=[target]))
                self.assertTrue(result['M1'] and result['M2'])
                self.assertIsNone(result['M3'])
            result = memory.audit(config, vault, dict(suite, tier='topic'))
            self.assertTrue(result['M3'])
            self.assertIsNone(result['M4'])
            (vault / index).write_text('---\nstatus: active\n---\n[[Gone]]', encoding='utf-8')
            self.assertFalse(memory.audit(config, vault, suite)['M2'])
