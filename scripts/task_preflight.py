"""Read-only checks before allocating a task or creating its dedicated chat."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TITLE_FORMAT = '【<task_id>】<任务名称>【<当前状态>】'
SUPPORTED_POLICY = {'completion': 'A3', 'plan_approval': 'B2', 'simple_task': 'C2'}


def check_governance(root=ROOT):
    root = Path(root)
    for name in ('task_metadata.py', 'task_preflight.py'):
        if not (root / 'scripts' / name).is_file():
            raise ValueError(f'Task governance incomplete: missing scripts/{name}; synchronize approved rules, never invent a legacy ID')
    config = json.loads((root / 'config/defaults.json').read_text(encoding='utf-8'))
    lifecycle = config.get('task_lifecycle', {})
    policy = lifecycle.get('orchestration_policy')
    if policy != SUPPORTED_POLICY:
        raise ValueError('Task governance incomplete: expected approved A3 / B2 / C2 policy')
    metadata = lifecycle.get('task_metadata', {})
    formats = {'execution': 'T-YYMM-NNN', 'research': 'S-YYYY-NNN', 'learning': 'L-YYYY-NNN'}
    if (metadata.get('task_id_format') != 'T-YYMM-NNN'
            or metadata.get('task_id_formats') != formats
            or type(metadata.get('long_task_allocation_enabled')) is not bool
            or metadata.get('authority') != 'contract.md'
            or lifecycle.get('session_binding', {}).get('title') != TITLE_FORMAT):
        raise ValueError('Task governance incomplete: defaults disagree with the approved ID/title format')
    for name in ('docs/rules/session.md', 'docs/task-lifecycle.md', 'templates/task.md'):
        text = (root / name).read_text(encoding='utf-8')
        if any(value not in text for value in formats.values()) or TITLE_FORMAT not in text:
            raise ValueError(f'Task governance incomplete: stale ID/title rules in {name}')
    return {'ok': True, 'read_only': True, 'orchestration_policy': policy,
            'task_id_format': 'T-YYMM-NNN', 'title_format': TITLE_FORMAT,
            'task_id_formats': formats, 'long_task_allocation_enabled': metadata['long_task_allocation_enabled']}


def check_new_task(task_root, task_id, proposed_title=None):
    from task_metadata import TASK_ID_PATTERN, _task_directory, load_structured_metadata, title_for
    from task_metadata import require_unique_thread
    if not TASK_ID_PATTERN.fullmatch(task_id):
        raise ValueError('New tasks require an allocated T/S/L ID; legacy IDs are read-only')
    directory = _task_directory(task_root, task_id)
    metadata = load_structured_metadata(directory / 'contract.md', task_id)
    if task_id[0] in 'SL':
        path = directory / 'type-source.json'
        if path.resolve() != path:
            raise ValueError('Type source must not be redirected')
        reserved = json.loads(path.read_text(encoding='utf-8'))
        if reserved != {key: metadata[key] for key in ('task_id', 'task_type', 'type_source')}:
            raise ValueError('Long task card does not match the allocation record')
        thread = metadata['thread']
        if not thread['source_thread_id'] or not thread['project_id'] or thread['source_thread_id'] == thread['task_thread_id']:
            raise ValueError('Long task needs the originating chat and a separate dedicated thread in its project')
    if metadata.get('parent_task_id'):
        from task_phases import check_dispatch
        check_dispatch(task_root, metadata)
    thread = metadata['thread']
    require_unique_thread(task_root, task_id, thread['project_id'], thread['task_thread_id'])
    expected = title_for(metadata)
    if proposed_title is not None and proposed_title != expected:
        raise ValueError(f'Proposed chat title must equal {expected}')
    return {'ok': True, 'read_only': True, 'task_id': task_id, 'title': expected}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--task-root', type=Path)
    parser.add_argument('--task-id')
    parser.add_argument('--proposed-title')
    args = parser.parse_args(argv)
    try:
        result = check_governance(args.root)
        if args.task_id:
            result.update(check_new_task(args.task_root or args.root / '.local/tasks', args.task_id, args.proposed_title))
        elif args.proposed_title is not None:
            raise ValueError('--proposed-title requires --task-id')
    except (OSError, ValueError, TypeError, ImportError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
