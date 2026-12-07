"""Estimate local Codex files that permanent thread deletion could remove."""
import argparse
import json
import os
from pathlib import Path
import re

import task_metadata


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CODEX_HOME = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')).resolve()
THREAD_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{7,79}$')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def human_bytes(size):
    size = int(size)
    units = ('B', 'KiB', 'MiB', 'GiB', 'TiB')
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f'{value:.0f} {unit}' if unit == 'B' else f'{value:.2f} {unit}'
        value /= 1024
    return f'{size} B'


def _sum_files(paths):
    unique = sorted({path.resolve() for path in paths if path.is_file()})
    return sum(path.stat().st_size for path in unique), len(unique)


def collect(thread_id, codex_home=DEFAULT_CODEX_HOME):
    require(isinstance(thread_id, str) and THREAD_ID.fullmatch(thread_id), 'Invalid thread ID')
    home = Path(codex_home).resolve()
    require(home.is_dir(), 'Codex home does not exist')

    session_files = []
    sessions = home / 'sessions'
    if sessions.is_dir():
        session_files.extend(path for path in sessions.rglob('*.jsonl')
                             if thread_id in path.name)
    archives = home / 'archived_sessions'
    if archives.is_dir():
        session_files.extend(path for path in archives.rglob('*')
                             if path.is_file() and thread_id in path.name)

    visualizations = []
    visual_root = home / 'visualizations'
    if visual_root.is_dir():
        visualizations.extend(path for path in visual_root.rglob('*')
                              if path.is_file() and thread_id in path.parts)

    logs = []
    log_root = home / 'log'
    if log_root.is_dir():
        logs.extend(path for path in log_root.rglob('*')
                    if path.is_file() and thread_id in path.name)

    categories = [
        {'id': 'conversation_records', 'label': '对话记录', 'paths': session_files},
        {'id': 'thread_visualizations', 'label': 'thread 专属可视化/临时文件',
         'paths': visualizations},
        {'id': 'thread_logs', 'label': 'thread 日志', 'paths': logs},
    ]
    components = []
    total = 0
    for category in categories:
        size, count = _sum_files(category['paths'])
        total += size
        components.append({
            'id': category['id'],
            'label': category['label'],
            'bytes': size,
            'human_size': human_bytes(size),
            'file_count': count,
        })

    releasable = [item['label'] for item in components if item['bytes']]
    summary = (
        f"可释放：{'、'.join(releasable)}；合计约 {human_bytes(total)}。"
        if releasable else '可释放：暂无可核验的 thread 本地文件；合计 0 B。'
    )
    return {
        'ok': True,
        'read_only': True,
        'thread_id': thread_id,
        'codex_home': str(home),
        'components': components,
        'total_bytes': total,
        'human_total': human_bytes(total),
        'releasable_content': releasable,
        'summary_line': summary,
        'limitations': [
            'Counts local files identifiable by thread ID only.',
            'Archiving thread is not treated as reclaiming space.',
            'SQLite/WAL shrinkage and physical disk reclaim can differ after deletion.',
        ],
    }


def task_thread_id(task_id, task_root=task_metadata.TASK_ROOT):
    require(isinstance(task_id, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,79}', task_id),
            'Invalid task ID')
    directory = Path(task_root).resolve() / task_id
    require(directory.is_dir(), 'Task directory does not exist')
    metadata = task_metadata.load_card(directory, task_id)
    require(metadata['_metadata_kind'] == 'structured',
            'Legacy tasks do not define structured thread metadata')
    thread_id = metadata['thread']['task_thread_id']
    require(thread_id is not None, 'Task has no bound thread')
    return thread_id


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--task-id')
    source.add_argument('--thread-id')
    parser.add_argument('--codex-home', type=Path, default=DEFAULT_CODEX_HOME)
    args = parser.parse_args(argv)
    try:
        thread_id = args.thread_id or task_thread_id(args.task_id)
        result = collect(thread_id, args.codex_home)
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=True))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
