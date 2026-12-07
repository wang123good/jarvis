from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import thread_storage


class ThreadStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name) / '.codex'
        self.home.mkdir()
        self.thread_id = '01a23b20-ebea-7c72-b997-21218f481d42'

    def write(self, relative, size):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x' * size)
        return path

    def test_sums_only_thread_owned_local_files(self):
        self.write(f'sessions/2026/12/03/rollout-a-{self.thread_id}.jsonl', 1200)
        self.write(f'sessions/2026/12/03/rollout-b-{self.thread_id}_child.jsonl', 300)
        self.write(f'visualizations/2026/12/03/{self.thread_id}/image.bin', 400)
        self.write(f'log/{self.thread_id}.log', 100)
        self.write('sessions/2026/12/03/other-thread.jsonl', 9999)
        result = thread_storage.collect(self.thread_id, self.home)
        self.assertEqual(result['total_bytes'], 2000)
        self.assertEqual(result['human_total'], '1.95 KiB')
        self.assertEqual(result['releasable_content'],
                         ['对话记录', 'thread 专属可视化/临时文件', 'thread 日志'])
        self.assertEqual(result['summary_line'],
                         '可释放：对话记录、thread 专属可视化/临时文件、thread 日志；合计约 1.95 KiB。')

    def test_missing_thread_files_are_zero_and_read_only(self):
        before = sorted(path.relative_to(self.home) for path in self.home.rglob('*'))
        result = thread_storage.collect(self.thread_id, self.home)
        after = sorted(path.relative_to(self.home) for path in self.home.rglob('*'))
        self.assertEqual(result['total_bytes'], 0)
        self.assertEqual(result['summary_line'],
                         '可释放：暂无可核验的 thread 本地文件；合计 0 B。')
        self.assertEqual(before, after)

    def test_invalid_thread_and_missing_home_fail(self):
        with self.assertRaisesRegex(ValueError, 'Invalid thread ID'):
            thread_storage.collect('../outside', self.home)
        with self.assertRaisesRegex(ValueError, 'Codex home does not exist'):
            thread_storage.collect(self.thread_id, self.home / 'missing')

    def test_cli_outputs_summary_line(self):
        self.write(f'sessions/2026/12/03/rollout-{self.thread_id}.jsonl', 2048)
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = thread_storage.main([
                '--thread-id', self.thread_id, '--codex-home', str(self.home),
            ])
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(output.getvalue())['summary_line'],
                         '可释放：对话记录；合计约 2.00 KiB。')

    def test_rules_template_and_defaults_require_concise_summary(self):
        delivery = (ROOT / 'docs/rules/delivery.md').read_text(encoding='utf-8')
        lifecycle = (ROOT / 'docs/task-lifecycle.md').read_text(encoding='utf-8')
        template = (ROOT / 'templates/task.md').read_text(encoding='utf-8')
        self.assertIn('**J08**', delivery)
        self.assertIn('scripts/thread_storage.py', delivery)
        self.assertIn('可释放：<内容类别>；合计约 <大小>', lifecycle)
        self.assertIn('Thread 释放空间摘要', template)
        defaults = json.loads((ROOT / 'config/defaults.json').read_text(encoding='utf-8'))
        metadata = defaults['task_lifecycle']['task_metadata']
        self.assertEqual(metadata['thread_storage_estimator'], 'scripts/thread_storage.py')
        self.assertFalse(metadata['archive_counts_as_storage_release'])


if __name__ == '__main__':
    unittest.main()
