import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import brain_topics as t
from environment_isolation import configure_fixture


TOPIC = '03 wiki/主题/alpha/same.md'
TWIN = '03 wiki/主题/beta/same.md'
MOC = '03 wiki/索引/alpha.md'
MOC2 = '03 wiki/索引/beta.md'
SOURCE = '03 wiki/参考资料/summary.md'
QUOTE = 'Verify the actual selection.'


def note(kind, status='active', body='Human text.\n'):
    return f'---\ntitle: same\ntype: {kind}\nstatus: {status}\nupdated: 2026-12-17\n---\n# Test\n\n{body}'


class TopicsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / 'vault'
        self.repo = root / 'repo'
        self.work = root / 'work'
        self.vault.mkdir()
        self.repo.mkdir()
        self.env = configure_fixture(self.repo, self.vault)
        self.registry = {'schema_version': 1, 'revision': 1, 'topics': [
            dict(id=tid, name=name, aliases=[], include=['validation'], exclude=['unrelated'],
                 moc_path=moc, scope='shared', status='active')
            for tid, name, moc in [('alpha', 'First', MOC), ('beta', 'Second', MOC2)]]}
        t.save(self.vault / t.REGISTRY, self.registry, True)
        self.put(MOC, note('index'))
        self.put(MOC2, note('index'))
        self.put(TOPIC, note('topic').replace('\n', '\r\n'))
        self.put(TWIN, note('topic'))
        self.put(SOURCE, note('reference', body=QUOTE + '\n'))
        self.before = self.snapshot()
        self.candidate = {'action': 'reuse', 'target': TOPIC, 'topic_ids': ['alpha'], 'reason': 'same approach',
                          'share_ref': 'approved card', 'evidence': [{'source': 'summary', 'quote': QUOTE}]}
        self.request = {'vault_fingerprint': t.digest(str(self.vault.resolve())), 'project': 'jarvis', 'task_id': 'case',
                        'date': '2026-12-17', 'operation': 'publish', 'targets': [TOPIC, MOC],
                        'initialize': [TOPIC, MOC], 'candidates': [self.candidate], 'sources': [
                            {'id': 'summary', 'root': 'vault', 'kind': 'task_summary', 'scope': 'shared',
                             'share_ref': 'approved source', 'path': SOURCE, 'sha256': t.digest(self.raw(SOURCE))}]}

    def put(self, name, text):
        file = self.vault / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode())

    def raw(self, name):
        return (self.vault / name).read_bytes()

    def snapshot(self):
        return {p.relative_to(self.vault).as_posix(): p.read_bytes() for p in self.vault.rglob('*') if p.is_file()}

    def preview(self):
        return t.preview(self.env, self.request)

    def apply(self, proposal):
        return t.apply(self.env, self.request, proposal, proposal['proposal_hash'], self.work, 'review record')

    def verify(self, proposal):
        return t.verify(self.env, self.request, proposal, proposal['proposal_hash'])

    def restore(self, proposal):
        return t.restore(self.env, self.request, proposal, proposal['proposal_hash'], self.work, 'approved restoration')

    def test_bidirectional_exact_paths_and_repeat_noop(self):
        proposal = self.preview()
        self.assertEqual(self.snapshot(), self.before)
        self.assertTrue(self.apply(proposal)['verified'])
        self.assertIn(t.link(MOC).encode(), self.raw(TOPIC))
        self.assertIn(t.link(TOPIC).encode(), self.raw(MOC))
        self.assertNotIn(t.link(TWIN).encode(), self.raw(MOC))
        self.assertIn(b'Human text.\r\n', self.raw(TOPIC))
        self.assertNotIn(b'\n', self.raw(TOPIC).replace(b'\r\n', b''))
        self.assertEqual(self.raw(SOURCE), self.before[SOURCE])
        self.assertEqual(self.raw(TWIN), self.before[TWIN])
        self.assertEqual(self.preview()['changes'], [])
        with self.assertRaisesRegex(ValueError, 'Existing attempt'):
            self.apply(proposal)

    def test_multiple_topics_manual_link_and_unassigned(self):
        self.put(MOC, note('index', body=f'Curated: {t.link(TOPIC)}\n'))
        self.candidate.update(topic_ids=['alpha', 'beta'], secondary_reasons={'beta': 'different applicability'})
        self.request['targets'].append(MOC2)
        self.request['initialize'].append(MOC2)
        self.request['candidates'].append({'action': 'no_reuse', 'reason': 'one-off result'})
        proposal = self.preview()
        self.apply(proposal)
        self.assertIn(t.link(MOC2).encode(), self.raw(TOPIC))
        self.assertEqual(self.raw(MOC).count(t.link(TOPIC).encode()), 1)
        self.assertEqual(proposal['coverage'][-1]['disposition'], 'local_only')

    def test_review_stage_is_separate_from_publish(self):
        target = '03 wiki/主题/alpha/new.md'
        self.candidate.update(action='new', target=target, title='Title', claim='The claim', conditions='Only in scope')
        self.request.update(operation='stage', targets=[target], initialize=[])
        proposal = self.preview()
        self.apply(proposal)
        self.assertIn(b'status: review', self.raw(target))
        self.assertIn(t.link(SOURCE).encode(), self.raw(target))
        self.assertNotIn(t.link(MOC).encode(), self.raw(target))
        self.assertEqual(self.raw(MOC), self.before[MOC])
        self.assertEqual(self.preview()['changes'], [])
        result = self.restore(proposal)
        self.assertEqual(result['new_files_preserved'], [target])
        self.candidate['action'] = 'reuse'
        self.request.update(operation='publish', targets=[target, MOC])
        with self.assertRaisesRegex(ValueError, 'current Wiki'):
            self.preview()

    def test_private_and_supplement_do_not_write(self):
        self.request['sources'][0]['scope'] = 'project'
        self.assertEqual(self.preview()['coverage'][0]['disposition'], 'private_or_unapproved')
        self.assertEqual(self.preview()['changes'], [])
        self.request['sources'][0]['scope'] = 'shared'
        self.candidate['action'] = 'supplement'
        self.assertEqual(self.preview()['coverage'][0]['disposition'], 'separate_content_review')
        self.assertEqual(self.preview()['changes'], [])

    def test_project_summary_cannot_be_relabelled_shared(self):
        name = self.env['resolved_pointer']['project']['root'] + '/summary.md'
        self.put(name, note('task-summary', body=QUOTE))
        self.request['sources'][0].update(path=name, sha256=t.digest(self.raw(name)))
        self.assertEqual(self.preview()['changes'], [])

    def test_source_and_registry_drift_stop_before_writes(self):
        proposal = self.preview()
        self.put(SOURCE, note('reference', body='Updated.'))
        with self.assertRaisesRegex(ValueError, 'Source changed'):
            self.apply(proposal)
        self.put(SOURCE, self.before[SOURCE].decode())
        self.registry['revision'] += 1
        t.save(self.vault / t.REGISTRY, self.registry)
        with self.assertRaisesRegex(ValueError, 'registry'):
            self.apply(proposal)
        self.assertEqual(self.raw(MOC), self.before[MOC])
        self.assertEqual(self.raw(TOPIC), self.before[TOPIC])

    def test_human_drift_and_edited_block(self):
        proposal = self.preview()
        self.put(MOC, note('index', body='Edited outside block.'))
        with self.assertRaisesRegex(ValueError, 'baseline'):
            self.apply(proposal)
        self.apply(self.preview())
        self.put(MOC, self.raw(MOC).decode().replace('validation', 'manual correction'))
        with self.assertRaisesRegex(ValueError, 'Managed block edited'):
            self.preview()

    def test_interruption_verify_and_restore(self):
        proposal = self.preview()
        writer = t.write_exact

        def interrupt(path, raw, baseline):
            if path == self.vault / MOC:
                raise OSError('simulated stop')
            writer(path, raw, baseline)

        with patch.object(t, 'write_exact', side_effect=interrupt):
            with self.assertRaisesRegex(OSError, 'simulated stop'):
                self.apply(proposal)
        result = self.verify(proposal)
        self.assertFalse(result['verified'])
        self.assertEqual(result['files'], {TOPIC: 'expected', MOC: 'baseline'})
        with self.assertRaisesRegex(ValueError, 'Existing attempt'):
            self.apply(proposal)
        self.assertEqual(self.restore(proposal)['restored'], [TOPIC])
        self.assertEqual(self.snapshot(), self.before)

    def test_restore_does_not_overwrite_later_edits(self):
        proposal = self.preview()
        self.apply(proposal)
        newer = self.raw(MOC).decode() + '\nHuman addition.\n'
        self.put(MOC, newer)
        with self.assertRaisesRegex(ValueError, 'preserve human changes'):
            self.restore(proposal)
        self.assertEqual(self.raw(MOC), newer.encode())

    def test_alias_path_and_approval_refusals(self):
        self.registry['topics'][1]['aliases'] = [' ＦＩＲＳＴ ']
        t.save(self.vault / t.REGISTRY, self.registry)
        with self.assertRaisesRegex(ValueError, 'Ambiguous topic'):
            self.preview()
        self.registry['topics'][1]['aliases'] = []
        t.save(self.vault / t.REGISTRY, self.registry)
        proposal = self.preview()
        with self.assertRaisesRegex(ValueError, 'approval'):
            t.apply(self.env, self.request, proposal, proposal['proposal_hash'], self.work, '')
        with self.assertRaisesRegex(ValueError, 'outside the vault'):
            t.apply(self.env, self.request, proposal, proposal['proposal_hash'], self.vault / 'logs', 'approval')
        tampered = copy.deepcopy(proposal)
        tampered['changes'][0]['text'] = 'replaced'
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.apply(tampered)
        self.candidate['target'] = '03 wiki/主题/../../outside.md'
        with self.assertRaisesRegex(ValueError, 'relative path'):
            self.preview()

    def test_missing_block_not_initialized_and_fake_quote(self):
        self.request['initialize'] = []
        with self.assertRaisesRegex(ValueError, 'explicit initialization'):
            self.preview()
        self.candidate['evidence'][0]['quote'] = 'Fake evidence.'
        with self.assertRaisesRegex(ValueError, 'excerpt not found'):
            self.preview()

    def test_hidden_link_does_not_suppress_backlink(self):
        self.put(MOC, note('index', body=f'<!-- {t.link(TOPIC)} -->\n'))
        self.apply(self.preview())
        self.assertEqual(self.raw(MOC).count(t.link(TOPIC).encode()), 2)
        self.put(MOC, note('index', body='```\n'))
        with self.assertRaisesRegex(ValueError, 'Ambiguous managed block'):
            self.preview()

    def test_existing_member_without_backlink_refuses_new_batch(self):
        self.apply(self.preview())
        self.put(TOPIC, note('topic').replace('status: active', 'topic_ids: ["alpha"]\nstatus: active'))
        self.candidate['target'] = TWIN
        self.request.update(targets=[TWIN, MOC], initialize=[TWIN])
        with self.assertRaisesRegex(ValueError, 'missing backlink'):
            self.preview()

    def test_draft_registry_supports_read_only_without_formal_registry(self):
        draft = self.repo / 'draft.json'
        (self.vault / t.REGISTRY).rename(draft)
        unchanged = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'read-only'):
            t.preview(self.env, self.request, draft)
        self.request['operation'] = 'preview'
        result = t.preview(self.env, self.request, draft)
        self.assertEqual(self.snapshot(), unchanged)
        self.assertTrue(result['registry_draft'])
        self.assertTrue(result['source_coverage'][0]['referenced'])
        with self.assertRaisesRegex(ValueError, 'approval'):
            self.apply(result)


if __name__ == '__main__':
    unittest.main()
