"""Audit and execute bounded JARVIS task closeout workflows."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
from urllib.parse import unquote
from uuid import uuid4

from brain_health import split_frontmatter
from resolve_environment import (
    EnvironmentConfigError,
    ROOT,
    relative_to,
    require_write_ready,
    resolve_environment,
)
import task_closure
import task_metadata


TASK_ROOT = ROOT / '.local/tasks'
SHANGHAI = timezone(timedelta(hours=8))
IDENTIFIER = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{0,79}$')
THREAD_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{7,79}$')
CONTRACT_REVISION = re.compile(
    r'(?m)^-\s*contract_revision[：:]\s*(\d+)(?:[；;，,\s]|$)'
)
WIKILINK = re.compile(r'!?\[\[([^\]]+)\]\]')
MARKDOWN_LINK = re.compile(r'(?<!!)\[[^\]]+\]\(([^)]+)\)')
REPARSE_FLAG = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
REVIEW_ITEM_STATUSES = {
    'pending',
    'accepted',
    'returned',
    'blocked',
    'transferred',
    'not_required',
}
REVIEW_OUTCOMES = {'accepted', 'partial', 'returned', 'not_required'}
REQUIREMENT_STATUSES = {'open', 'linked', 'resolved'}
STATE_KEYS = ('business', 'knowledge', 'archive', 'receipt', 'cleanup', 'thread')
MATERIAL_ROLES = {'user_original', 'final_output', 'evidence', 'temporary'}
RETENTION = {'required', 'external', 'temporary'}
THREAD_STATES = {'completed', 'active', 'waiting', 'unknown', 'unavailable',
                 'deleted_manual', 'deleted_verified'}
TASK_WORKSPACE_ROOT = Path('.local/task-workspaces')
WORKSPACE_LAYOUT = {
    'inputs': {
        'entry_id': 'MAT-WORKSPACE-INPUTS',
        'role': 'user_original',
        'retention': 'required',
        'cleanup_after_archive': True,
    },
    'deliverables': {
        'entry_id': 'MAT-WORKSPACE-DELIVERABLES',
        'role': 'final_output',
        'retention': 'required',
        'cleanup_after_archive': True,
    },
    'scratch': {
        'entry_id': 'MAT-WORKSPACE-SCRATCH',
        'role': 'temporary',
        'retention': 'temporary',
        'cleanup_after_archive': False,
    },
}
WORKSPACE_ENTRY_IDS = {
    value['entry_id']: name for name, value in WORKSPACE_LAYOUT.items()
}
RESERVED_NAMES = {
    'contract.md',
    'handoff.md',
    'checkpoint.md',
    'review.json',
    'materials.json',
    'workspace.json',
    'receipt.json',
    'receipt.md',
    'loop.sqlite3',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def now_text(value=None):
    current = value or datetime.now(SHANGHAI)
    return current.astimezone(SHANGHAI).replace(microsecond=0).isoformat()


def parse_datetime(value, label):
    require(isinstance(value, str) and value.strip(), f'{label} must be an ISO timestamp')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as exc:
        raise ValueError(f'{label} must be an ISO timestamp') from exc
    require(parsed.tzinfo is not None, f'{label} must include a UTC offset')
    return parsed


def sha256_bytes(value):
    return hashlib.sha256(value).hexdigest()


def sha256_file(path):
    return sha256_bytes(Path(path).read_bytes())


def canonical_digest(value):
    return sha256_bytes(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(',', ':')
    ).encode('utf-8'))


def read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'Cannot read JSON {path}: {exc}') from exc
    require(isinstance(value, dict), f'JSON root must be an object: {path}')
    return value


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def atomic_write(path, data, *, baseline=None, create_only=False):
    """Replace or create one local file while checking a caller-held baseline."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = path.read_bytes() if path.is_file() else None
    if create_only:
        require(original is None, f'Target already exists: {path}')
    elif baseline is not None:
        require(original is not None, f'Baseline target is missing: {path}')
        require(sha256_bytes(original) == baseline, f'Target changed since preview: {path}')
    temporary = path.with_name(f'.{path.name}.{uuid4().hex}.tmp')
    try:
        with temporary.open('xb') as stream:
            stream.write(data)
        current = path.read_bytes() if path.is_file() else None
        require(current == original, f'Target changed during write: {path}')
        if create_only:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_json(path, value, *, baseline=None, create_only=False):
    atomic_write(path, json_bytes(value), baseline=baseline, create_only=create_only)


def is_reparse_point(path):
    path = Path(path)
    if path.is_symlink():
        return True
    attributes = getattr(os.lstat(path), 'st_file_attributes', 0)
    return bool(attributes & REPARSE_FLAG)


def task_directory(task_id, task_root=TASK_ROOT):
    require(isinstance(task_id, str) and IDENTIFIER.fullmatch(task_id), 'Invalid task ID')
    root = Path(task_root).resolve()
    require(root.is_dir(), 'Task root does not exist')
    directory = relative_to(root, task_id, 'task ID')
    require(directory == root / task_id and directory.is_dir(), 'Use an existing task directory')
    return directory


def task_metadata_file(directory):
    metadata = task_metadata.load_card(directory, directory.name)
    require(metadata['_metadata_kind'] == 'structured',
            'Legacy task cards are read-only for closeout execution')
    return metadata


def contract_revision(directory):
    text = (directory / 'contract.md').read_text(encoding='utf-8')
    matches = CONTRACT_REVISION.findall(text)
    require(matches, 'Task card is missing contract_revision')
    return int(matches[0])


def closure_digest(directory):
    path = directory / 'closure/manifest.json'
    return sha256_file(path) if path.is_file() else None


def positive_int(value, label):
    require(type(value) is int and value > 0, f'{label} must be a positive integer')
    return value


def nonempty(value, label):
    require(isinstance(value, str) and value.strip(), f'{label} must be a nonempty string')
    return value.strip()


def validate_items(items):
    require(isinstance(items, list) and items, 'Review items must be a nonempty list')
    by_id = {}
    for index, item in enumerate(items):
        require(isinstance(item, dict), f'Review item {index} must be an object')
        require(set(item) <= {'id', 'name', 'required', 'depends_on'}, 'Unknown review item field')
        item_id = nonempty(item.get('id'), f'items[{index}].id')
        require(IDENTIFIER.fullmatch(item_id), f'Invalid review item id: {item_id}')
        require(item_id not in by_id, f'Duplicate review item: {item_id}')
        nonempty(item.get('name'), f'items[{index}].name')
        require(type(item.get('required', True)) is bool, f'{item_id}.required must be boolean')
        dependencies = item.get('depends_on', [])
        require(isinstance(dependencies, list)
                and all(isinstance(dep, str) and dep for dep in dependencies),
                f'{item_id}.depends_on must be a string list')
        by_id[item_id] = item
    for item in items:
        for dependency in item.get('depends_on', []):
            require(dependency in by_id, f'Unknown dependency {dependency} for {item["id"]}')
            require(dependency != item['id'], f'Review item {item["id"]} cannot depend on itself')
    visiting, visited = set(), set()

    def visit(item_id):
        if item_id in visited:
            return
        require(item_id not in visiting, f'Cyclic review dependency at {item_id}')
        visiting.add(item_id)
        for dependency in by_id[item_id].get('depends_on', []):
            visit(dependency)
        visiting.remove(item_id)
        visited.add(item_id)

    for item_id in by_id:
        visit(item_id)
    return items


def review_path(directory):
    return directory / 'review.json'


def review_init(directory, definition_path):
    spec = read_json(definition_path)
    require(set(spec) <= {'items', 'notes'}, 'Unknown review definition field')
    items = validate_items(spec.get('items'))
    metadata = task_metadata_file(directory)
    value = {
        'schema_version': 1,
        'task_id': directory.name,
        'project_id': metadata['thread']['project_id'],
        'items': items,
        'events': [],
        'notes': spec.get('notes', []),
    }
    require(isinstance(value['notes'], list)
            and all(isinstance(note, str) and note.strip() for note in value['notes']),
            'Review notes must be a string list')
    target = review_path(directory)
    write_json(target, value, create_only=True)
    return {'ok': True, 'path': str(target), 'item_count': len(items)}


def load_review(directory):
    value = read_json(review_path(directory))
    require(value.get('schema_version') == 1, 'Unsupported review schema')
    require(value.get('task_id') == directory.name, 'Review task ID mismatch')
    validate_items(value.get('items'))
    require(isinstance(value.get('events'), list), 'Review events must be a list')
    return value


def _fold_review(review):
    items = {item['id']: item for item in review['items']}
    states = {item_id: 'pending' for item_id in items}
    item_revisions = {item_id: None for item_id in items}
    requirements = {}
    surfaces = {
        key: {'status': 'pending', 'detail': None} for key in STATE_KEYS
    }
    latest = None
    events = review['events']
    for event in events:
        _validate_review_event_shape(event, items)
        for decision in event['decisions']:
            states[decision['item_id']] = decision['status']
            item_revisions[decision['item_id']] = event['contract_revision']
        for requirement in event.get('requirements', []):
            requirements[requirement['id']] = {
                key: requirement.get(key) for key in
                ('id', 'name', 'status', 'next', 'linked_to')
                if key in requirement
            }
        for key, value in event.get('states', {}).items():
            surfaces[key] = {'status': value['status'], 'detail': value.get('detail')}
        for item_id, item in items.items():
            dependencies = item.get('depends_on', [])
            if states[item_id] == 'accepted' and any(
                states.get(dependency) != 'accepted' for dependency in dependencies
            ):
                states[item_id] = 'pending'
            if any(states.get(dependency) == 'returned' for dependency in dependencies):
                if states[item_id] not in {'pending', 'blocked', 'returned'}:
                    states[item_id] = 'pending'
            elif any(states.get(dependency) == 'blocked' for dependency in dependencies):
                if states[item_id] not in {'blocked', 'returned'}:
                    states[item_id] = 'blocked'
        latest = event
    open_items = [
        item_id for item_id, status in states.items()
        if (items[item_id].get('required', True)
            and status not in {'accepted', 'not_required'})
    ]
    open_requirements = [
        requirement for requirement in requirements.values()
        if requirement.get('status') != 'resolved'
    ]
    accepted_count = sum(
        states[item_id] in {'accepted', 'not_required'} for item_id in states
    )
    if not latest:
        overall = '未复核'
    elif open_items or open_requirements:
        returned = any(status == 'returned' for status in states.values())
        overall = '退回' if returned else (
            '部分通过' if accepted_count else '待复核'
        )
    else:
        overall = '通过'
    return {
        'item_states': states,
        'item_revisions': item_revisions,
        'open_items': open_items,
        'requirements': requirements,
        'open_requirements': open_requirements,
        'surfaces': surfaces,
        'latest': latest,
        'overall': overall,
    }


def _validate_review_event_shape(event, items):
    require(isinstance(event, dict), 'Review event must be an object')
    require(set(event) <= {
        'id', 'decided_at', 'contract_revision', 'delivery_version', 'source',
        'outcome', 'decisions', 'requirements', 'states', 'gaps',
    }, 'Unknown review event field')
    require(IDENTIFIER.fullmatch(nonempty(event.get('id'), 'event.id')), 'Invalid review event ID')
    parse_datetime(event.get('decided_at'), 'event.decided_at')
    positive_int(event.get('contract_revision'), 'event.contract_revision')
    nonempty(event.get('delivery_version'), 'event.delivery_version')
    source = event.get('source')
    require(isinstance(source, dict), 'event.source must be an object')
    require(set(source) == {'kind', 'thread_id', 'locator', 'quote'},
            'event.source needs kind, thread_id, locator and quote')
    for key in source:
        nonempty(source[key], f'event.source.{key}')
    require(event.get('outcome') in REVIEW_OUTCOMES, 'Invalid review outcome')
    decisions = event.get('decisions')
    require(isinstance(decisions, list) and decisions, 'Review event needs decisions')
    seen = set()
    for decision in decisions:
        require(isinstance(decision, dict), 'Review decision must be an object')
        require(set(decision) <= {'item_id', 'status', 'note'}, 'Unknown review decision field')
        item_id = decision.get('item_id')
        require(item_id in items, f'Unknown review item: {item_id}')
        require(item_id not in seen, f'Duplicate decision for {item_id}')
        seen.add(item_id)
        require(decision.get('status') in REVIEW_ITEM_STATUSES, 'Invalid review item status')
        if decision.get('status') in {'returned', 'blocked', 'transferred'}:
            nonempty(decision.get('note'), f'{item_id} needs a decision note')
    requirements = event.get('requirements', [])
    require(isinstance(requirements, list), 'event.requirements must be a list')
    requirement_ids = set()
    for requirement in requirements:
        require(isinstance(requirement, dict), 'Requirement must be an object')
        require(set(requirement) <= {'id', 'name', 'status', 'next', 'linked_to'},
                'Unknown requirement field')
        requirement_id = nonempty(requirement.get('id'), 'requirement.id')
        require(IDENTIFIER.fullmatch(requirement_id), 'Invalid requirement ID')
        require(requirement_id not in requirement_ids, f'Duplicate requirement: {requirement_id}')
        requirement_ids.add(requirement_id)
        nonempty(requirement.get('name'), f'{requirement_id}.name')
        require(requirement.get('status') in REQUIREMENT_STATUSES,
                f'{requirement_id}.status is invalid')
        if requirement.get('status') == 'open':
            nonempty(requirement.get('next'), f'{requirement_id}.next')
        if requirement.get('status') == 'linked':
            nonempty(requirement.get('linked_to'), f'{requirement_id}.linked_to')
    states = event.get('states', {})
    require(isinstance(states, dict) and set(states) <= set(STATE_KEYS),
            'Invalid review state keys')
    for key, value in states.items():
        require(isinstance(value, dict) and set(value) <= {'status', 'detail'},
                f'Invalid {key} state')
        nonempty(value.get('status'), f'{key}.status')
        if value.get('detail') is not None:
            nonempty(value.get('detail'), f'{key}.detail')
    gaps = event.get('gaps', [])
    require(isinstance(gaps, list)
            and all(isinstance(gap, str) and gap.strip() for gap in gaps),
            'event.gaps must be a string list')


def review_record(directory, event_path):
    review = load_review(directory)
    event = read_json(event_path)
    items = {item['id']: item for item in review['items']}
    _validate_review_event_shape(event, items)
    existing = next((item for item in review['events'] if item['id'] == event['id']), None)
    if existing is not None:
        if existing == event:
            return {'ok': True, 'status': 'already_recorded', 'event_id': event['id'],
                    **_review_public(directory, review)}
        raise ValueError(f'Review event ID already exists with different content: {event["id"]}')
    previous = _fold_review(review)
    if event['contract_revision'] < max(
        (item['contract_revision'] for item in review['events']), default=0
    ):
        raise ValueError('Review events cannot move backward to an older contract revision')
    review['events'].append(event)
    folded = _fold_review(review)
    for decision in event['decisions']:
        if decision['status'] != 'accepted':
            continue
        item = items[decision['item_id']]
        if any(folded['item_states'][dependency] != 'accepted'
               for dependency in item.get('depends_on', [])):
            raise ValueError(
                f'{decision["item_id"]} cannot be accepted while a dependency is unresolved'
            )
    if event['outcome'] == 'accepted' and folded['open_items']:
        raise ValueError('An accepted event cannot leave required items unresolved')
    if event['outcome'] == 'accepted' and folded['open_requirements']:
        raise ValueError('An accepted event cannot leave requirements unresolved')
    if event['outcome'] == 'accepted':
        stale = [
            item['id'] for item in review['items']
            if item.get('required', True)
            and folded['item_states'][item['id']] in {'accepted', 'not_required'}
            and folded['item_revisions'][item['id']] != event['contract_revision']
        ]
        if stale:
            raise ValueError(
                'A full acceptance must revalidate every required item on the current '
                f'contract revision: {", ".join(stale)}'
            )
    if event['outcome'] == 'returned' and not any(
        decision['status'] == 'returned' for decision in event['decisions']
    ):
        raise ValueError('A returned event needs at least one returned item')
    if (event['outcome'] == 'partial' and not previous['latest']
            and not folded['open_items'] and not folded['open_requirements']):
        raise ValueError('A partial event must leave work or requirements open')
    write_json(review_path(directory), review)
    return {
        'ok': True,
        'status': 'recorded',
        'event_id': event['id'],
        **_review_public(directory, review),
    }


def _review_public(directory, review):
    folded = _fold_review(review)
    items = {item['id']: item for item in review['items']}
    latest = folded['latest']
    current_revision = contract_revision(directory)
    current_delivery = closure_digest(directory)
    coverage_current = bool(
        latest
        and latest['contract_revision'] == current_revision
        and (
            current_delivery is None
            or latest['delivery_version'] == current_delivery
        )
    )
    overall = folded['overall'] if coverage_current else '待复核'
    stale_items = [
        item['id'] for item in review['items']
        if item.get('required', True)
        and folded['item_states'][item['id']] in {'accepted', 'not_required'}
        and folded['item_revisions'][item['id']] != current_revision
    ]
    if stale_items:
        overall = '待复核'
    remaining = [
        {
            'id': item_id,
            'name': items[item_id]['name'],
            'status': folded['item_states'][item_id],
            'next': next(
                (
                    decision.get('note')
                    for event in reversed(review['events'])
                    for decision in event['decisions']
                    if decision['item_id'] == item_id
                ),
                None,
            ),
        }
        for item_id in folded['open_items']
    ]
    gaps = list(latest.get('gaps', [])) if latest else []
    gaps.extend(
        f'Open requirement {item["id"]}: {item.get("next") or item["name"]}'
        for item in folded['open_requirements']
    )
    gaps.extend(
        f'Acceptance item {item_id} needs revalidation on contract revision {current_revision}'
        for item_id in stale_items
    )
    return {
        'overall': overall,
        'coverage': {
            'current': coverage_current,
            'contract_revision': current_revision,
            'delivery_version': current_delivery,
            'reviewed_contract_revision': latest['contract_revision'] if latest else None,
            'reviewed_delivery_version': latest.get('delivery_version') if latest else None,
        },
        'covered_this_review': {
            'event_id': latest['id'] if latest else None,
            'outcome': latest['outcome'] if latest else None,
            'item_states': folded['item_states'],
        },
        'item_states': folded['item_states'],
        'item_revisions': folded['item_revisions'],
        'stale_items': stale_items,
        'remaining_items': remaining,
        'requirements': list(folded['requirements'].values()),
        'surfaces': folded['surfaces'],
        'gaps': gaps,
        'close_eligible': (
            overall == '通过'
            and not remaining
            and not folded['open_requirements']
            and not stale_items
            and not gaps
        ),
    }


def review_status(directory):
    review = load_review(directory)
    return {'ok': True, 'task_id': directory.name, **_review_public(directory, review)}


def materials_path(directory):
    return directory / 'materials.json'


def materials_init(directory, environment=None):
    metadata = task_metadata_file(directory)
    environment = environment or resolve_environment()
    value = {
        'schema_version': 1,
        'task_id': directory.name,
        'instance_id': environment['instance_id'],
        'project_id': metadata['thread']['project_id'],
        'generated_at': now_text(),
        'notes': [],
        'entries': [],
    }
    target = materials_path(directory)
    write_json(target, value, create_only=True)
    return {'ok': True, 'path': str(target)}


def load_materials(directory):
    value = read_json(materials_path(directory))
    require(value.get('schema_version') == 1, 'Unsupported material manifest schema')
    require(value.get('task_id') == directory.name, 'Material manifest task ID mismatch')
    require(isinstance(value.get('entries'), list), 'Material entries must be a list')
    require(isinstance(value.get('notes', []), list), 'Material notes must be a list')
    return value


def _safe_relative(value, label):
    require(isinstance(value, str) and value.strip(), f'{label} must be a relative path')
    portable = value.replace('\\', '/')
    require(not Path(portable).is_absolute()
            and not PureWindowsPath(value).drive
            and '..' not in portable.split('/'),
            f'{label} must stay relative')
    return portable


def _absolute_path(value, label):
    require(isinstance(value, str) and value.strip(), f'{label} must be an absolute path')
    path = Path(value).expanduser()
    require(path.is_absolute(), f'{label} must be absolute')
    return path.resolve()


def _within(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def snapshot(path):
    path = Path(path).resolve()
    require(path.exists(), f'Snapshot source does not exist: {path}')
    require(not is_reparse_point(path), f'Snapshot source is a link or junction: {path}')
    if path.is_file():
        data = path.read_bytes()
        return {
            'kind': 'file',
            'sha256': sha256_bytes(data),
            'size': len(data),
        }
    require(path.is_dir(), f'Unsupported snapshot path: {path}')
    files = []
    total = 0
    for current, dirs, names in os.walk(path):
        current_path = Path(current)
        for directory_name in dirs:
            directory_path = current_path / directory_name
            require(not is_reparse_point(directory_path),
                    f'Directory contains a link or junction: {directory_path}')
        dirs.sort()
        for name in sorted(names):
            item = current_path / name
            require(not is_reparse_point(item), f'Directory contains a link: {item}')
            require(item.is_file(), f'Unsupported directory entry: {item}')
            data = item.read_bytes()
            relative = item.relative_to(path).as_posix()
            files.append({
                'relative': relative,
                'sha256': sha256_bytes(data),
                'size': len(data),
            })
            total += len(data)
    digest = canonical_digest(files)
    return {
        'kind': 'directory',
        'sha256': digest,
        'size': total,
        'files': files,
    }


def _snapshot_equal(left, right):
    return left is not None and right is not None and left == right


def _unknown_directories(path, expected):
    if expected.get('kind') != 'directory':
        return []
    known = set()
    for item in expected.get('files', []):
        parent = Path(item['relative']).parent
        while parent != Path('.'):
            known.add(parent.as_posix())
            parent = parent.parent
    return [child for child in Path(path).rglob('*')
            if child.is_dir() and child.relative_to(path).as_posix() not in known]


def _target_environment_path(environment, relative):
    vault = Path(environment['vault_root'])
    target = relative_to(vault, relative, 'material target')
    require(target == (vault / relative).resolve(),
            'Material targets must not traverse links or junctions')
    return target


def _validate_snapshot_value(value, label):
    require(isinstance(value, dict) and value.get('kind') in {'file', 'directory'},
            f'{label} must be a file or directory snapshot')
    require(isinstance(value.get('sha256'), str)
            and re.fullmatch(r'[0-9a-f]{64}', value['sha256']),
            f'{label}.sha256 must be a lowercase SHA-256')
    require(type(value.get('size')) is int and value['size'] >= 0,
            f'{label}.size must be a nonnegative integer')
    if value['kind'] == 'directory':
        files = value.get('files')
        require(isinstance(files, list), f'{label}.files must be a list')
        for index, item in enumerate(files):
            require(isinstance(item, dict)
                    and set(item) == {'relative', 'sha256', 'size'},
                    f'{label}.files[{index}] has invalid fields')
            _safe_relative(item['relative'], f'{label}.files[{index}].relative')
            require(isinstance(item['sha256'], str)
                    and re.fullmatch(r'[0-9a-f]{64}', item['sha256']),
                    f'{label}.files[{index}].sha256 is invalid')
            require(type(item['size']) is int and item['size'] >= 0,
                    f'{label}.files[{index}].size is invalid')


def _validate_origins(value, source, label):
    require(isinstance(value, list), f'{label} must be a list')
    for index, item in enumerate(value):
        item_label = f'{label}[{index}]'
        require(isinstance(item, dict)
                and set(item) == {
                    'original', 'original_snapshot', 'task_copy',
                    'relative_path', 'captured_at',
                },
                f'{item_label} has invalid fields')
        original = _absolute_path(item['original'], f'{item_label}.original')
        task_copy = _absolute_path(item['task_copy'], f'{item_label}.task_copy')
        relative = _safe_relative(item['relative_path'],
                                  f'{item_label}.relative_path')
        require(_within(task_copy, source),
                f'{item_label}.task_copy must stay inside the registered source')
        require(task_copy.relative_to(source).as_posix() == relative,
                f'{item_label}.relative_path does not match task_copy')
        _validate_snapshot_value(item['original_snapshot'],
                                 f'{item_label}.original_snapshot')
        parse_datetime(item['captured_at'], f'{item_label}.captured_at')
        require(str(original) == item['original'], f'{item_label}.original changed')
        require(str(task_copy) == item['task_copy'], f'{item_label}.task_copy changed')


def _validate_material_entry(directory, environment, entry, existing_ids, existing_targets):
    require(isinstance(entry, dict), 'Material entry must be an object')
    allowed = {
        'id', 'role', 'retention', 'source', 'target', 'missing_reason',
        'referenced_by_task_ids', 'notes', 'workspace_managed',
        'cleanup_after_archive', 'origins',
    }
    require(set(entry) <= allowed, 'Unknown material entry field')
    entry_id = nonempty(entry.get('id'), 'entry.id')
    require(IDENTIFIER.fullmatch(entry_id), f'Invalid material entry ID: {entry_id}')
    require(entry_id not in existing_ids, f'Duplicate material entry ID: {entry_id}')
    role = entry.get('role')
    retention = entry.get('retention')
    require(role in MATERIAL_ROLES, f'Invalid material role: {role}')
    require(retention in RETENTION, f'Invalid retention: {retention}')
    if role in {'user_original', 'final_output'}:
        require(retention == 'required', f'{role} must use required retention')
    if role == 'temporary':
        require(retention == 'temporary', 'Temporary material must use temporary retention')
    source = _absolute_path(entry.get('source'), f'{entry_id}.source')
    target_text = entry.get('target')
    target = None
    if target_text is not None:
        target_text = _safe_relative(target_text, f'{entry_id}.target')
        target = _target_environment_path(environment, target_text)
        require(target_text not in existing_targets,
                f'Duplicate material target: {target_text}')
        archive_prefix = Path('99 附件') / '任务归档' / directory.name
        source_in_vault = _within(source, environment['vault_root'])
        source_relative = (
            source.relative_to(Path(environment['vault_root']).resolve()).as_posix()
            if source_in_vault else None
        )
        require(
            target_text == source_relative
            or target_text == archive_prefix.as_posix()
            or target_text.startswith(archive_prefix.as_posix() + '/'),
            f'{entry_id}.target must be its in-place vault path or stay under {archive_prefix}'
        )
    elif role != 'temporary':
        raise ValueError(f'{entry_id}.target is required for retained material')
    references = entry.get('referenced_by_task_ids', [])
    require(isinstance(references, list)
            and all(isinstance(item, str) and item.strip() for item in references),
            f'{entry_id}.referenced_by_task_ids must be a string list')
    if references:
        require(role != 'temporary', 'Cross-task material cannot be temporary')
    workspace_managed = entry.get('workspace_managed', False)
    require(type(workspace_managed) is bool,
            f'{entry_id}.workspace_managed must be boolean')
    cleanup_after_archive = entry.get('cleanup_after_archive', False)
    require(type(cleanup_after_archive) is bool,
            f'{entry_id}.cleanup_after_archive must be boolean')
    if cleanup_after_archive:
        require(role in {'user_original', 'final_output'}
                and retention == 'required' and target is not None,
                f'{entry_id}.cleanup_after_archive requires retained archived material')
    origins = entry.get('origins', [])
    _validate_origins(origins, source, f'{entry_id}.origins')
    missing_reason = entry.get('missing_reason')
    if missing_reason is not None:
        nonempty(missing_reason, f'{entry_id}.missing_reason')
    notes = entry.get('notes')
    if notes is not None:
        nonempty(notes, f'{entry_id}.notes')
    value = {
        'id': entry_id,
        'role': role,
        'retention': retention,
        'source': str(source),
        'target': target_text,
        'missing_reason': missing_reason,
        'referenced_by_task_ids': references,
        'notes': notes,
        'workspace_managed': workspace_managed,
        'cleanup_after_archive': cleanup_after_archive,
        'origins': origins,
    }
    if source.exists():
        value['source_snapshot'] = snapshot(source)
    else:
        require(missing_reason, f'{entry_id} source is missing; record missing_reason')
        value['source_snapshot'] = None
    if target is not None and target.exists():
        value['target_snapshot'] = snapshot(target)
    else:
        value['target_snapshot'] = None
    value['registered_at'] = now_text()
    return value


def materials_add(directory, entry_path, environment=None):
    return materials_register(directory, read_json(entry_path), environment)


def materials_register(directory, entry, environment=None):
    environment = environment or resolve_environment()
    value = load_materials(directory)
    require(value.get('instance_id') == environment['instance_id'],
            'Material manifest belongs to another instance')
    existing_ids = {item['id'] for item in value['entries']}
    existing_targets = {
        item['target'].replace('\\', '/')
        for item in value['entries'] if item.get('target')
    }
    prepared = _validate_material_entry(
        directory, environment, entry, existing_ids, existing_targets
    )
    original = materials_path(directory).read_bytes()
    value['entries'].append(prepared)
    value['generated_at'] = now_text()
    write_json(materials_path(directory), value, baseline=sha256_bytes(original))
    return {
        'ok': True,
        'entry_id': prepared['id'],
        'source_snapshot': prepared['source_snapshot'],
        'target_snapshot': prepared['target_snapshot'],
    }


def materials_add_batch(directory, batch_path, environment=None):
    environment = environment or resolve_environment()
    value = load_materials(directory)
    require(value.get('instance_id') == environment['instance_id'],
            'Material manifest belongs to another instance')
    batch = read_json(batch_path)
    require(set(batch) == {'entries'}, 'Material batch needs only an entries list')
    require(isinstance(batch['entries'], list) and batch['entries'],
            'Material batch entries must be nonempty')
    existing_ids = {item['id'] for item in value['entries']}
    existing_targets = {
        item['target'].replace('\\', '/')
        for item in value['entries'] if item.get('target')
    }
    prepared = []
    for entry in batch['entries']:
        item = _validate_material_entry(
            directory, environment, entry, existing_ids, existing_targets
        )
        existing_ids.add(item['id'])
        if item.get('target'):
            existing_targets.add(item['target'])
        prepared.append(item)
    original = materials_path(directory).read_bytes()
    value['entries'].extend(prepared)
    value['generated_at'] = now_text()
    write_json(materials_path(directory), value, baseline=sha256_bytes(original))
    return {
        'ok': True,
        'entry_ids': [item['id'] for item in prepared],
        'entry_count': len(prepared),
    }


def _entry_current_snapshots(entry, environment):
    source = Path(entry['source'])
    target = (
        _target_environment_path(environment, entry['target'])
        if entry.get('target') else None
    )
    source_snapshot = snapshot(source) if source.exists() else None
    target_snapshot = snapshot(target) if target is not None and target.exists() else None
    return source, target, source_snapshot, target_snapshot


def verify_materials(directory, environment=None, *, strict_archive=False,
                     delivery_manifest=None):
    environment = environment or resolve_environment()
    if strict_archive and delivery_manifest is None:
        delivery_path = directory / 'closure/manifest.json'
        if delivery_path.is_file():
            delivery_manifest = read_json(delivery_path)
            archive_root = (Path(environment['vault_root']) / '99 附件' /
                            '任务归档' / directory.name)
            task_closure.validate(directory, delivery_manifest, archived_root=archive_root)
    value = load_materials(directory)
    require(value.get('instance_id') == environment['instance_id'],
            'Material manifest belongs to another instance')
    issues = []
    verified = []
    target_roots = []
    target_files = set()
    for entry in value['entries']:
        entry_id = entry['id']
        try:
            source, target, source_now, target_now = _entry_current_snapshots(
                entry, environment
            )
        except (OSError, ValueError, EnvironmentConfigError) as exc:
            issues.append({
                'code': 'path_invalid', 'entry_id': entry_id,
                'blocking': True, 'detail': str(exc),
            })
            continue
        expected_source = entry.get('source_snapshot')
        expected_target = entry.get('target_snapshot')
        reference = None
        expected_file = None
        if delivery_manifest and entry_id in {'MAT-TASK-CARD', 'MAT-REVIEW'}:
            expected_file = 'contract.md' if entry_id == 'MAT-TASK-CARD' else 'review.json'
            reference = (delivery_manifest.get('contract') if expected_file == 'contract.md'
                         else (delivery_manifest.get('closeout') or {}).get('review'))
        delivered_mutable = bool(
            isinstance(reference, dict) and reference.get('file') == expected_file
            and entry.get('source') == str((directory / expected_file).resolve())
            and entry.get('target') == f'99 附件/任务归档/{directory.name}/task/{expected_file}'
            and expected_source == expected_target and expected_target is not None
            and expected_target.get('sha256') == reference.get('sha256')
            and target_now == expected_target and source_now is not None
        )
        source_pruned = bool(
            source_now is None
            and target_now is not None
            and expected_target is not None
            and _snapshot_equal(target_now, expected_target)
            and entry.get('cleanup_after_archive')
        )
        if source_now is None:
            issues.append({
                'code': 'source_missing', 'entry_id': entry_id,
                'blocking': entry['role'] != 'temporary' and not source_pruned,
                'detail': entry.get('missing_reason') or f'Missing source: {source}',
            })
            if source_pruned:
                issues.append({
                    'code': 'source_pruned', 'entry_id': entry_id,
                    'blocking': False,
                    'detail': 'Task copy was removed after verified archive',
                })
        elif (expected_source and not _snapshot_equal(source_now, expected_source)
              and not delivered_mutable):
            issues.append({
                'code': 'source_changed', 'entry_id': entry_id,
                'blocking': True, 'detail': 'Source hash, size or inventory changed',
            })
        if target is not None:
            target_roots.append(target)
            if target_now is None:
                issues.append({
                    'code': 'target_missing', 'entry_id': entry_id,
                    'blocking': strict_archive and entry['role'] != 'temporary',
                    'detail': entry['target'],
                })
            elif expected_target and not _snapshot_equal(target_now, expected_target):
                issues.append({
                    'code': 'target_changed', 'entry_id': entry_id,
                    'blocking': True, 'detail': 'Target hash, size or inventory changed',
                })
            if (source_now is not None and target_now is not None
                    and not _snapshot_equal(source_now, target_now)
                    and not delivered_mutable):
                issues.append({
                    'code': 'source_target_mismatch', 'entry_id': entry_id,
                    'blocking': True, 'detail': 'Source and target content differ',
                })
            if target_now and target_now['kind'] == 'file':
                target_files.add(target.resolve())
        if entry['role'] == 'temporary' and entry['referenced_by_task_ids']:
            issues.append({
                'code': 'temporary_cross_reference', 'entry_id': entry_id,
                'blocking': True, 'detail': 'Material is referenced by another task',
            })
        verified.append({
            'id': entry_id,
            'role': entry['role'],
            'retention': entry['retention'],
            'source_present': source_now is not None,
            'source_pruned': source_pruned,
            'target_present': target_now is not None if target is not None else None,
            'content_match': (
                _snapshot_equal(source_now, target_now)
                if source_now is not None and target_now is not None else None
            ),
            'delivery_snapshot_preserved': delivered_mutable,
        })
    if strict_archive:
        archive_root = (
            Path(environment['vault_root']) / '99 附件' / '任务归档' / directory.name
        )
        if archive_root.is_dir():
            directory_roots = [
                _target_environment_path(environment, entry['target'])
                for entry in value['entries']
                if entry.get('target')
                and (entry.get('target_snapshot') or {}).get('kind') == 'directory'
            ]
            for path in archive_root.rglob('*'):
                if not path.is_file():
                    continue
                resolved = path.resolve()
                if resolved in target_files:
                    continue
                if any(_within(resolved, root) for root in directory_roots):
                    continue
                relative = path.relative_to(Path(environment['vault_root'])).as_posix()
                control_files = {
                    f'99 附件/任务归档/{directory.name}/materials.json',
                    f'99 附件/任务归档/{directory.name}/closure/manifest.json',
                }
                if relative in control_files:
                    continue
                issues.append({
                    'code': 'unregistered_archive_file',
                    'entry_id': None,
                    'blocking': True,
                    'detail': relative,
                })
    blocking = [issue for issue in issues if issue['blocking']]
    return {
        'ok': not blocking,
        'task_id': directory.name,
        'entry_count': len(value['entries']),
        'verified': verified,
        'issues': issues,
        'blocking_count': len(blocking),
        'strict_archive': strict_archive,
    }


def refresh_material_snapshot(directory, entry_id, environment=None, *, confirm=False):
    require(confirm, 'Explicit --confirm is required to refresh a material snapshot')
    environment = environment or resolve_environment()
    manifest = load_materials(directory)
    entry = next((item for item in manifest['entries'] if item['id'] == entry_id), None)
    require(entry is not None, f'Unknown material entry: {entry_id}')
    require(entry.get('target'), 'Only archived material with a target can be refreshed')
    source, target, source_now, target_now = _entry_current_snapshots(entry, environment)
    require(source_now is not None and target_now is not None,
            'Source and target must both exist before refreshing')
    require(_snapshot_equal(source_now, target_now),
            'Source and target differ; review the conflict instead of refreshing')
    original = materials_path(directory).read_bytes()
    entry['source_snapshot'] = source_now
    entry['target_snapshot'] = target_now
    entry['refreshed_at'] = now_text()
    manifest['generated_at'] = now_text()
    write_json(materials_path(directory), manifest, baseline=sha256_bytes(original))
    return {
        'ok': True,
        'entry_id': entry_id,
        'snapshot': source_now,
        'status': 'refreshed',
    }


def _task_workspace(directory, *, create=False):
    project_root = Path(ROOT).resolve()
    workspace = project_root / TASK_WORKSPACE_ROOT / directory.name
    if create:
        parent = workspace.parent
        missing = []
        cursor = parent
        while not cursor.exists():
            missing.append(cursor)
            cursor = cursor.parent
        require(not is_reparse_point(cursor),
                f'Task workspace parent is a link or junction: {cursor}')
        parent.mkdir(parents=True, exist_ok=True)
        require(parent.resolve() == parent,
                'Task workspace root must not traverse links or junctions')
        workspace.mkdir(exist_ok=True)
    require(workspace.is_dir(), f'Task workspace does not exist: {workspace}')
    require(workspace.resolve() == workspace,
            'Task workspace must not traverse links or junctions')
    require(not is_reparse_point(workspace),
            f'Task workspace is a link or junction: {workspace}')
    return workspace


def _workspace_target(directory, name):
    return f'99 附件/任务归档/{directory.name}/{name}'


def _workspace_entry(directory, name):
    spec = WORKSPACE_LAYOUT[name]
    return {
        'id': spec['entry_id'],
        'role': spec['role'],
        'retention': spec['retention'],
        'source': str((_task_workspace(directory) / name).resolve()),
        'target': (
            None if name == 'scratch'
            else _workspace_target(directory, name)
        ),
        'missing_reason': None,
        'referenced_by_task_ids': [],
        'notes': f'Managed task workspace directory: {name}',
        'workspace_managed': True,
        'cleanup_after_archive': spec['cleanup_after_archive'],
        'origins': [],
    }


def _workspace_inventory_row(name, entry, environment):
    current = snapshot(Path(entry['source']))
    target_path = (
        _target_environment_path(environment, entry['target'])
        if entry.get('target') else None
    )
    return {
        'workspace': name,
        'entry_id': entry['id'],
        'source': entry['source'],
        'kind': current['kind'],
        'sha256': current['sha256'],
        'size': current['size'],
        'file_count': len(current.get('files', [])) if current['kind'] == 'directory' else 1,
        'files': current.get('files', []),
        'target': entry.get('target'),
        'target_present': target_path is not None and target_path.exists(),
        'cleanup_after_archive': entry.get('cleanup_after_archive', False),
    }


def workspace_sync(directory, environment=None):
    environment = environment or resolve_environment()
    workspace = _task_workspace(directory, create=True)
    for name in WORKSPACE_LAYOUT:
        path = workspace / name
        path.mkdir(exist_ok=True)
        require(path.is_dir() and not is_reparse_point(path),
                f'Task workspace member must be an unlinked directory: {path}')
    unknown = sorted(
        path.name for path in workspace.iterdir()
        if path.name not in WORKSPACE_LAYOUT
    )
    require(not unknown,
            f'Task workspace contains unregistered top-level entries: {unknown}')
    if not materials_path(directory).is_file():
        materials_init(directory, environment)
    manifest = load_materials(directory)
    require(manifest.get('instance_id') == environment['instance_id'],
            'Material manifest belongs to another instance')
    by_id = {entry['id']: entry for entry in manifest['entries']}
    existing_ids = set(by_id)
    existing_targets = {
        entry['target'].replace('\\', '/')
        for entry in manifest['entries'] if entry.get('target')
    }
    additions = []
    conflicts = []
    updated = []
    now = now_text()
    for name in WORKSPACE_LAYOUT:
        spec = WORKSPACE_LAYOUT[name]
        entry_id = spec['entry_id']
        template = _workspace_entry(directory, name)
        entry = by_id.get(entry_id)
        if entry is None:
            prepared = _validate_material_entry(
                directory, environment, template, existing_ids, existing_targets
            )
            existing_ids.add(entry_id)
            if prepared.get('target'):
                existing_targets.add(prepared['target'])
            additions.append(prepared)
            entry = prepared
        else:
            require(entry.get('workspace_managed') is True,
                    f'{entry_id} exists but is not workspace-managed')
            require(entry.get('role') == spec['role']
                    and entry.get('retention') == spec['retention']
                    and Path(entry['source']) == Path(template['source'])
                    and entry.get('target') == template['target'],
                    f'{entry_id} does not match the task workspace layout')
        source = Path(entry['source'])
        target = (
            _target_environment_path(environment, entry['target'])
            if entry.get('target') else None
        )
        source_now = snapshot(source)
        target_now = snapshot(target) if target is not None and target.exists() else None
        if target_now is not None and not _snapshot_equal(source_now, target_now):
            conflicts.append({
                'entry_id': entry_id,
                'code': 'source_target_mismatch',
                'detail': 'Workspace directory differs from its verified archive',
            })
            continue
        entry['source_snapshot'] = source_now
        entry['target_snapshot'] = target_now
        entry['inventoried_at'] = now
        entry.setdefault('origins', [])
        updated.append(name)
    if conflicts:
        return {
            'ok': False,
            'task_id': directory.name,
            'workspace': str(workspace),
            'conflicts': conflicts,
            'updated': [],
        }
    if additions:
        original = materials_path(directory).read_bytes()
        manifest['entries'].extend(additions)
        manifest['generated_at'] = now
        write_json(materials_path(directory), manifest,
                   baseline=sha256_bytes(original))
        manifest = load_materials(directory)
    else:
        original = materials_path(directory).read_bytes()
        manifest['generated_at'] = now
        write_json(materials_path(directory), manifest,
                   baseline=sha256_bytes(original))
    by_id = {entry['id']: entry for entry in manifest['entries']}
    inventory = [
        _workspace_inventory_row(
            name, by_id[WORKSPACE_LAYOUT[name]['entry_id']], environment
        )
        for name in WORKSPACE_LAYOUT
    ]
    return {
        'ok': True,
        'task_id': directory.name,
        'workspace': str(workspace),
        'updated': updated,
        'entries': inventory,
    }


def workspace_init(directory, environment=None):
    environment = environment or resolve_environment()
    workspace = _task_workspace(directory, create=True)
    for name in WORKSPACE_LAYOUT:
        (workspace / name).mkdir(exist_ok=True)
    result = workspace_sync(directory, environment)
    return {
        **result,
        'init': True,
        'layout': list(WORKSPACE_LAYOUT),
    }


def _discard_new_workspace_path(path):
    path = Path(path)
    if not path.exists():
        return
    require(not is_reparse_point(path), f'Refusing to discard linked path: {path}')
    if path.is_file():
        path.unlink()
        return
    for current, dirs, files in os.walk(path, topdown=False):
        current_path = Path(current)
        for name in files:
            item = current_path / name
            require(not is_reparse_point(item), f'Refusing linked file: {item}')
            item.unlink()
        for name in dirs:
            item = current_path / name
            require(not is_reparse_point(item), f'Refusing linked directory: {item}')
            item.rmdir()
    path.rmdir()


def workspace_intake(directory, source, *, name=None, environment=None):
    environment = environment or resolve_environment()
    source_input = Path(str(source)).expanduser()
    require(source_input.is_absolute(), 'workspace intake source must be absolute')
    require(not is_reparse_point(source_input),
            'Workspace intake source is a link or junction')
    source = source_input.resolve()
    require(source.exists(), f'Workspace intake source does not exist: {source}')
    workspace = _task_workspace(directory, create=True)
    require(not _within(source, workspace),
            'Workspace intake source must not already be inside this task workspace')
    workspace_init(directory, environment)
    inputs = _task_workspace(directory) / 'inputs'
    copy_name = name or source.name
    require(
        isinstance(copy_name, str)
        and copy_name.strip()
        and copy_name not in {'.', '..'}
        and Path(copy_name).name == copy_name
        and '/' not in copy_name
        and '\\' not in copy_name,
        'workspace intake name must be one safe path segment',
    )
    destination = inputs / copy_name
    require(not destination.exists(),
            f'Workspace intake target already exists: {destination}')
    manifest = load_materials(directory)
    input_entry = next(
        (entry for entry in manifest['entries']
         if entry['id'] == WORKSPACE_LAYOUT['inputs']['entry_id']),
        None,
    )
    require(input_entry is not None, 'Workspace inputs entry is not registered')
    if input_entry.get('target'):
        archived_inputs = _target_environment_path(
            environment, input_entry['target']
        )
        require(not archived_inputs.exists(),
                'Workspace inputs are already archived; create a reviewed revision before intake')
    original_before = snapshot(source)
    copied = False
    try:
        _copy_snapshot(source, destination)
        copied = True
        copy_now = snapshot(destination)
        original_after = snapshot(source)
        require(_snapshot_equal(original_before, copy_now)
                and _snapshot_equal(original_before, original_after),
                'Workspace intake source changed during copy')
    except Exception:
        if copied:
            _discard_new_workspace_path(destination)
        raise
    origin = {
        'original': str(source),
        'original_snapshot': original_before,
        'task_copy': str(destination.resolve()),
        'relative_path': destination.relative_to(inputs).as_posix(),
        'captured_at': now_text(),
    }
    original_manifest = materials_path(directory).read_bytes()
    input_entry.setdefault('origins', []).append(origin)
    write_json(materials_path(directory), manifest,
               baseline=sha256_bytes(original_manifest))
    sync = workspace_sync(directory, environment)
    return {
        **sync,
        'intake': {
            'original': origin['original'],
            'sha256': original_before['sha256'],
            'size': original_before['size'],
            'task_copy': origin['task_copy'],
            'copied': True,
        },
    }


def _copy_snapshot(source, target):
    source = Path(source).resolve()
    target = Path(target).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    require(not target.exists(), f'Archive target already exists: {target}')
    staged = target.parent / f'.{target.name}.{uuid4().hex}.tmp'
    try:
        if source.is_file():
            shutil.copyfile(source, staged)
            os.link(staged, target)
        else:
            shutil.copytree(source, staged, symlinks=False)
            os.rename(staged, target)
    finally:
        if staged.exists():
            if staged.is_dir():
                shutil.rmtree(staged)
            else:
                staged.unlink()


def archive_apply(directory, environment=None, *, write=False):
    environment = environment or resolve_environment()
    if write:
        require_write_ready(environment)
    manifest = load_materials(directory)
    require(manifest.get('instance_id') == environment['instance_id'],
            'Material manifest belongs to another instance')
    actions = []
    changed = False
    for entry in manifest['entries']:
        if entry['role'] == 'temporary':
            actions.append({'entry_id': entry['id'], 'action': 'excluded_temporary'})
            continue
        source, target, source_now, target_now = _entry_current_snapshots(
            entry, environment
        )
        if target is None:
            actions.append({'entry_id': entry['id'], 'action': 'no_target'})
            continue
        if source_now is None and target_now is None:
            actions.append({'entry_id': entry['id'], 'action': 'blocked_missing'})
            continue
        if source_now is None and target_now is not None:
            actions.append({'entry_id': entry['id'], 'action': 'archived_source_missing'})
            continue
        expected_source = entry.get('source_snapshot')
        expected_target = entry.get('target_snapshot')
        if source_now is not None and expected_source is not None:
            if not _snapshot_equal(source_now, expected_source):
                actions.append({
                    'entry_id': entry['id'],
                    'action': 'conflict',
                    'reason': 'source_changed_after_registration',
                })
                continue
        if target_now is not None:
            if expected_target is not None and not _snapshot_equal(target_now, expected_target):
                actions.append({
                    'entry_id': entry['id'],
                    'action': 'conflict',
                    'reason': 'target_changed_after_registration',
                })
                continue
            if not _snapshot_equal(source_now, target_now):
                actions.append({
                    'entry_id': entry['id'],
                    'action': 'conflict',
                    'reason': 'source_target_mismatch',
                })
                continue
            actions.append({'entry_id': entry['id'], 'action': 'unchanged'})
            continue
        if source.resolve() == target.resolve():
            actions.append({'entry_id': entry['id'], 'action': 'in_place'})
            continue
        if not write:
            actions.append({'entry_id': entry['id'], 'action': 'would_copy'})
            continue
        _copy_snapshot(source, target)
        copied = snapshot(target)
        require(_snapshot_equal(copied, source_now), f'Archive verification failed: {entry["id"]}')
        entry['target_snapshot'] = copied
        entry['archived_at'] = now_text()
        actions.append({'entry_id': entry['id'], 'action': 'copied'})
        changed = True
    if changed:
        current = materials_path(directory).read_bytes()
        manifest['generated_at'] = now_text()
        write_json(materials_path(directory), manifest, baseline=sha256_bytes(current))
    conflicts = [item for item in actions if item['action'] in {'conflict', 'blocked_missing'}]
    return {
        'ok': not conflicts,
        'dry_run': not write,
        'task_id': directory.name,
        'actions': actions,
        'conflict_count': len(conflicts),
    }


def _material_links(manifest, environment):
    links = []
    for entry in manifest['entries']:
        if not entry.get('target') or entry['role'] == 'temporary':
            continue
        link_target = entry['target']
        snapshot = entry.get('target_snapshot') or {}
        if snapshot.get('kind') == 'directory':
            inventory = {item['relative'] for item in snapshot.get('files', [])}
            if 'FILES.sha256' in inventory:
                link_target = f'{link_target}/FILES.sha256'
        label = Path(entry['target']).name
        links.append({
            'entry_id': entry['id'],
            'role': entry['role'],
            'target': entry['target'],
            'link_target': link_target,
            'wikilink': f'[[{link_target}|{label}]]',
        })
    return links


def summary_location(directory, environment):
    root = Path(environment['project_knowledge_root'])
    require(root.is_dir(), 'Project task-summary root is unavailable')
    return root / f'{directory.name}.md'


def _summary_matches(root, task_id):
    matches = []
    for path in sorted(root.rglob('*.md')):
        if is_reparse_point(path) or not path.is_file():
            continue
        try:
            fields, _ = split_frontmatter(path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError):
            continue
        if fields.get('task_id') == task_id:
            matches.append(path.resolve())
    return matches


def summary_write(directory, body_path, environment=None, *, receipt_target=None,
                  replace_sha=None):
    environment = environment or resolve_environment()
    require_write_ready(environment)
    metadata = task_metadata_file(directory)
    review = review_status(directory)
    materials = load_materials(directory)
    body = Path(body_path).read_text(encoding='utf-8-sig').strip()
    require(body, 'Summary body cannot be empty')
    target = summary_location(directory, environment)
    duplicates = [
        path for path in _summary_matches(Path(environment['project_knowledge_root']),
                                          directory.name)
        if path != target.resolve()
    ]
    require(not duplicates, 'Task ID already exists in another project summary')
    links = [
        link for link in _material_links(materials, environment)
        if link['role'] != 'temporary'
    ]
    if receipt_target:
        receipt_target = _safe_relative(receipt_target, 'receipt_target')
        _target_environment_path(environment, receipt_target)
        links.append({
            'entry_id': 'receipt',
            'role': 'receipt',
            'target': receipt_target,
            'wikilink': f'[[{receipt_target}|交付回执]]',
        })
    created_date = parse_datetime(metadata['created_at'], 'created_at').date().isoformat()
    completed_date = (
        parse_datetime(metadata['completed_at'], 'completed_at').date().isoformat()
        if metadata['completed_at'] else ''
    )
    lines = [
        '---',
        f'title: "{directory.name}：{metadata["task_name"]}"',
        f'date: "{created_date}"',
        f'completed_on: "{completed_date}"',
        'project: "JARVIS"',
        f'task_id: "{directory.name}"',
        f'project_id: "{metadata["thread"]["project_id"]}"',
        f'instance_id: "{environment["instance_id"]}"',
        f'contract_revision: {contract_revision(directory)}',
        f'task_status: "{metadata["status"]}"',
        f'review_status: "{review["overall"]}"',
        'type: "task-summary"',
        'status: "review"',
        'updated: "' + datetime.now(SHANGHAI).date().isoformat() + '"',
        'updated_source: "task_closeout.py"',
        f'source: "{directory.name} closure"',
        '---',
        f'# {directory.name}：{metadata["task_name"]}',
        '',
        body,
        '',
        '## 任务资料与回执',
        '',
    ]
    lines.extend(
        f'- {link["entry_id"]}（{link["role"]}）：{link["wikilink"]}'
        for link in sorted(links, key=lambda item: (item['role'], item['entry_id']))
    )
    lines.extend([
        '',
        '> 本页是任务长期入口。`status: review` 是 Brain 知识状态，'
        '不代表业务验收；任务状态与复核状态分别记录。',
        '',
    ])
    content = '\n'.join(lines).encode('utf-8')
    existing = target.read_bytes() if target.is_file() else None
    if existing == content:
        return {'ok': True, 'status': 'unchanged', 'target': target.relative_to(
            Path(environment['vault_root'])).as_posix(), 'sha256': sha256_bytes(content)}
    if existing is not None:
        require(replace_sha and sha256_bytes(existing) == replace_sha,
                'Summary target differs; provide its current SHA-256 to replace explicitly')
        baseline = replace_sha
    else:
        baseline = None
    atomic_write(
        target, content, baseline=baseline,
        create_only=existing is None,
    )
    return {
        'ok': True,
        'status': 'created' if existing is None else 'replaced',
        'target': target.relative_to(Path(environment['vault_root'])).as_posix(),
        'sha256': sha256_bytes(content),
    }


def find_summary(directory, environment=None):
    environment = environment or resolve_environment()
    root = Path(environment['project_knowledge_root'])
    matches = _summary_matches(root, directory.name)
    require(matches, 'Task summary was not found by task_id')
    require(len(matches) == 1, 'Task ID maps to multiple project summaries')
    path = matches[0]
    fields, _ = split_frontmatter(path.read_text(encoding='utf-8-sig'))
    return {
        'ok': True,
        'task_id': directory.name,
        'path': path.relative_to(Path(environment['vault_root'])).as_posix(),
        'type': fields.get('type'),
        'status': fields.get('status'),
        'task_status': fields.get('task_status'),
        'review_status': fields.get('review_status'),
        'sha256': sha256_file(path),
    }


def _link_exists(vault, target):
    cleaned = unquote(target.split('|', 1)[0].split('#', 1)[0].strip())
    if not cleaned:
        return True
    if re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:', cleaned):
        return True
    candidate = (vault / cleaned.lstrip('/')).resolve()
    require(_within(candidate, vault), f'Link escapes vault: {target}')
    if candidate.suffix == '':
        candidate = candidate.with_suffix('.md')
    return candidate.is_file() or candidate.is_dir()


def link_check(directory, environment=None):
    environment = environment or resolve_environment()
    location = find_summary(directory, environment)
    vault = Path(environment['vault_root'])
    path = vault / location['path']
    text = path.read_text(encoding='utf-8-sig')
    links = [match.group(1) for match in WIKILINK.finditer(text)]
    links.extend(match.group(1) for match in MARKDOWN_LINK.finditer(text))
    missing = [target for target in links if not _link_exists(vault, target)]
    manifest = load_materials(directory)
    missing_material_links = [
        entry['id'] for entry in manifest['entries']
        if entry.get('target') and entry['role'] != 'temporary'
        and entry['target'] not in text
    ]
    return {
        'ok': not missing and not missing_material_links,
        'summary': location['path'],
        'link_count': len(links),
        'missing_links': missing,
        'missing_material_links': missing_material_links,
    }


def receipt_paths(directory):
    return directory / 'receipt.json', directory / 'receipt.md'


def _status_surface(review, key):
    return review['surfaces'][key]


def receipt_build(directory, environment=None, *, summary_target=None,
                  task_card=None, manifest_target=None, replace_sha=None):
    environment = environment or resolve_environment()
    metadata = task_metadata_file(directory)
    review = review_status(directory)
    materials = load_materials(directory)
    verification = verify_materials(directory, environment, strict_archive=False)
    summary_target = summary_target or summary_location(
        directory, environment
    ).relative_to(Path(environment['vault_root'])).as_posix()
    summary_target = _safe_relative(summary_target, 'summary_target')
    manifest_target = manifest_target or (
        f'99 附件/任务归档/{directory.name}/closure/manifest.json'
    )
    manifest_target = _safe_relative(manifest_target, 'manifest_target')
    _target_environment_path(environment, manifest_target)
    task_card = task_card or str(directory / 'contract.md')
    require(Path(task_card).is_absolute(), 'task_card must be absolute')
    links = _material_links(materials, environment)
    final_outputs = [link for link in links if link['role'] == 'final_output']
    originals = [link for link in links if link['role'] == 'user_original']
    evidence = [link for link in links if link['role'] == 'evidence']
    payload = {
        'schema_version': 1,
        'task_id': directory.name,
        'task_name': metadata['task_name'],
        'contract_revision': contract_revision(directory),
        'source_thread_id': metadata['thread']['source_thread_id'],
        'task_thread_id': metadata['thread']['task_thread_id'],
        'task_card': task_card,
        'coverage': review['coverage'],
        'review_overall': review['overall'],
        'statuses': {
            'business': _status_surface(review, 'business'),
            'knowledge': _status_surface(review, 'knowledge'),
            'archive': _status_surface(review, 'archive'),
            'receipt': _status_surface(review, 'receipt'),
            'cleanup': _status_surface(review, 'cleanup'),
            'thread': _status_surface(review, 'thread'),
        },
        'remaining_items': review['remaining_items'],
        'gaps': review['gaps'],
        'archive_ok': verification['ok'],
        'archive_blocking_count': verification['blocking_count'],
        'summary': {'path': summary_target},
        'closure_manifest': {'path': manifest_target},
        'materials': {
            'path': f'99 附件/任务归档/{directory.name}/materials.json',
        },
        'final_outputs': final_outputs,
        'user_originals': originals,
        'evidence': evidence,
        'cleanup_eligible': False,
        'next_entry': f'JARVIS，恢复任务 {directory.name}',
    }
    version = canonical_digest(payload)
    receipt = {
        **payload,
        'receipt_id': f'RCT-{version[:12].upper()}',
        'version': version,
        'generated_at': now_text(),
        'deliveries': [],
    }
    json_target, markdown_target = receipt_paths(directory)
    if json_target.is_file():
        old = read_json(json_target)
        receipt['deliveries'] = old.get('deliveries', [])
        if old.get('version') != version:
            require(replace_sha and sha256_file(json_target) == replace_sha,
                    'Receipt content changed; provide its current SHA-256 to replace explicitly')
    markdown = _render_receipt(receipt)
    old_json = json_target.read_bytes() if json_target.is_file() else None
    write_json(
        json_target, receipt, baseline=sha256_bytes(old_json) if old_json else None,
        create_only=old_json is None,
    )
    old_markdown = markdown_target.read_bytes() if markdown_target.is_file() else None
    atomic_write(
        markdown_target, markdown.encode('utf-8'),
        baseline=sha256_bytes(old_markdown) if old_markdown else None,
        create_only=old_markdown is None,
    )
    return {
        'ok': True,
        'receipt_id': receipt['receipt_id'],
        'version': version,
        'json': str(json_target),
        'markdown': str(markdown_target),
    }


def _render_receipt(receipt):
    lines = [
        f'# {receipt["task_id"]} 交付回执',
        '',
        f'- 回执 ID：`{receipt["receipt_id"]}`',
        f'- 版本：`{receipt["version"]}`',
        f'- 适用契约修订：`{receipt["contract_revision"]}`',
        f'- 来源 thread：`{receipt["source_thread_id"]}`',
        f'- 任务卡：[{Path(receipt["task_card"]).name}]({Path(receipt["task_card"]).as_posix()})',
        f'- 任务总结：[[{receipt["summary"]["path"]}|任务总结]]',
        f'- 交付 manifest：[[{receipt["closure_manifest"]["path"]}|closure manifest]]',
        f'- 资料清单：[[{receipt["materials"]["path"]}|资料清单]]',
        '',
        '## 复核状态',
        '',
    ]
    for key in STATE_KEYS:
        item = receipt['statuses'][key]
        detail = f'；{item["detail"]}' if item.get('detail') else ''
        lines.append(f'- {key}：`{item["status"]}`{detail}')
    lines.extend(['', '## 保留资料', ''])
    for label, entries in (
        ('最终输出', receipt['final_outputs']),
        ('用户原件', receipt['user_originals']),
        ('必要证据', receipt['evidence']),
    ):
        lines.append(f'### {label}')
        lines.append('')
        if entries:
            lines.extend(
                f'- {entry["entry_id"]}：[[{entry["link_target"]}|{Path(entry["target"]).name}]]'
                for entry in entries
            )
        else:
            lines.append('- 无登记项。')
        lines.append('')
    lines.extend(['## 未结项与缺口', ''])
    if receipt['remaining_items'] or receipt['gaps']:
        lines.extend(
            f'- {item["id"]} {item["name"]}：`{item["status"]}`'
            for item in receipt['remaining_items']
        )
        lines.extend(f'- {gap}' for gap in receipt['gaps'])
    else:
        lines.append('- 无。')
    lines.extend([
        '',
        '## 清理与恢复',
        '',
        '- 清理资格：`blocked_until_final_review`',
        f'- 恢复入口：`{receipt["next_entry"]}`',
        '- 会话删除由宿主正式工具单独执行；本回执不授权删除真实 thread。',
        '',
    ])
    return '\n'.join(lines)


def receipt_record(directory, *, status, method, target_thread_id, evidence,
                   observed_at=None, message_id=None):
    require(status in {'sent', 'delivered', 'failed', 'unknown', 'unavailable'},
            'Invalid receipt delivery status')
    device = nonempty(method, 'method')
    target = nonempty(target_thread_id, 'target_thread_id')
    require(THREAD_ID.fullmatch(target), 'Invalid target thread ID')
    evidence_path = _absolute_path(evidence, 'evidence')
    require(_within(evidence_path, directory), 'Delivery evidence must stay in the task directory')
    require(evidence_path.is_file() and evidence_path.stat().st_size > 0,
            'Delivery evidence must be a nonempty file')
    json_target, _ = receipt_paths(directory)
    receipt = read_json(json_target)
    delivery = {
        'id': f'DEL-{uuid4().hex[:12].upper()}',
        'version': receipt['version'],
        'status': status,
        'method': device,
        'target_thread_id': target,
        'message_id': message_id,
        'observed_at': observed_at or now_text(),
        'evidence': {
            'file': evidence_path.relative_to(directory).as_posix(),
            'sha256': sha256_file(evidence_path),
        },
    }
    parse_datetime(delivery['observed_at'], 'observed_at')
    previous = receipt.get('deliveries', [])
    same = next(
        (
            item for item in previous
            if item.get('version') == delivery['version']
            and item.get('status') == status
            and item.get('target_thread_id') == target
            and item.get('message_id') == message_id
        ),
        None,
    )
    if same:
        return {'ok': True, 'status': 'already_recorded', 'delivery': same}
    original = json_target.read_bytes()
    receipt['deliveries'] = [*previous, delivery]
    write_json(json_target, receipt, baseline=sha256_bytes(original))
    return {'ok': True, 'status': 'recorded', 'delivery': delivery}


def receipt_status(directory):
    json_target, _ = receipt_paths(directory)
    receipt = read_json(json_target)
    latest = receipt.get('deliveries', [])[-1] if receipt.get('deliveries') else None
    return {
        'ok': True,
        'task_id': directory.name,
        'receipt_id': receipt.get('receipt_id'),
        'version': receipt.get('version'),
        'latest_delivery': latest,
        'delivered': bool(latest and latest.get('status') in {'sent', 'delivered'}),
    }


def _validate_cleanup_request(directory, request):
    require(isinstance(request, dict), 'Cleanup request must be an object')
    allowed = {
        'schema_version', 'task_id', 'authorized_at', 'authorization',
        'allowed_roots', 'entry_ids', 'thread_states',
    }
    require(set(request) == allowed, 'Cleanup request fields are incomplete or unknown')
    require(request.get('schema_version') == 1, 'Unsupported cleanup request schema')
    require(request.get('task_id') == directory.name, 'Cleanup request task ID mismatch')
    parse_datetime(request.get('authorized_at'), 'authorized_at')
    authorization = request.get('authorization')
    require(isinstance(authorization, dict)
            and set(authorization) == {'kind', 'locator', 'quote'},
            'authorization needs kind, locator and quote')
    for key in authorization:
        nonempty(authorization[key], f'authorization.{key}')
    roots = request.get('allowed_roots')
    require(isinstance(roots, list) and roots, 'allowed_roots must be nonempty')
    resolved_roots = []
    for index, value in enumerate(roots):
        relative = _safe_relative(value, f'allowed_roots[{index}]')
        require(directory.name in Path(relative).parts,
                'Cleanup root must be task-specific')
        root = relative_to(ROOT, relative, 'cleanup root')
        require(root == (ROOT / relative).resolve(),
                'Cleanup root must not traverse links or junctions')
        resolved_roots.append(root)
    entry_ids = request.get('entry_ids')
    require(isinstance(entry_ids, list) and entry_ids
            and all(isinstance(item, str) and IDENTIFIER.fullmatch(item)
                    for item in entry_ids),
            'entry_ids must be a nonempty identifier list')
    require(len(entry_ids) == len(set(entry_ids)), 'Duplicate cleanup entry ID')
    thread_states = request.get('thread_states')
    require(isinstance(thread_states, list) and thread_states,
            'thread_states must be a nonempty list')
    states = {}
    for item in thread_states:
        require(isinstance(item, dict)
                and set(item) == {'thread_id', 'status', 'evidence'},
                'Each thread state needs thread_id, status and evidence')
        thread_id = nonempty(item.get('thread_id'), 'thread_states.thread_id')
        require(THREAD_ID.fullmatch(thread_id), f'Invalid thread ID: {thread_id}')
        require(thread_id not in states, f'Duplicate thread state: {thread_id}')
        require(item.get('status') in THREAD_STATES, 'Invalid thread state')
        evidence_text = item.get('evidence')
        evidence_path = Path(evidence_text).expanduser()
        evidence = (
            _absolute_path(evidence_text, 'thread state evidence')
            if evidence_path.is_absolute()
            else relative_to(directory, evidence_text, 'thread state evidence')
        )
        require(_within(evidence, directory) and evidence.is_file(),
                'Thread state evidence must be a task-local file')
        observed = read_json(evidence)
        require(set(observed) == {'thread_id', 'status', 'checked_at', 'method',
                                  'host_status', 'latest_turn_status'},
                'Thread evidence must contain exact host readback fields')
        require(observed['thread_id'] == thread_id and observed['status'] == item['status'],
                f'Thread evidence does not match request status {item["status"]}')
        require(observed['method'] in {'wait_threads', 'list_threads', 'delete_thread'},
                'Thread evidence must identify a host tool')
        age = datetime.now(timezone.utc) - parse_datetime(
            observed['checked_at'], 'thread evidence checked_at').astimezone(timezone.utc)
        require(timedelta(0) <= age <= timedelta(minutes=5),
                'Thread evidence is stale or from the future')
        if item['status'] == 'completed':
            require(observed['host_status'] in {'idle', 'notLoaded'}
                    and observed['latest_turn_status'] == 'completed',
                    'Completed thread lacks completed host turn evidence')
        if item['status'] == 'deleted_verified':
            require(observed['host_status'] == 'absent'
                    and observed['latest_turn_status'] == 'completed',
                    'Deleted thread lacks host absence and completed-turn evidence')
        states[thread_id] = {**item, 'evidence': str(evidence)}
    return {**request, '_roots': resolved_roots, '_thread_states': states}


def _reserved_path(path):
    path = Path(path)
    if path.name in RESERVED_NAMES:
        return True
    try:
        path.relative_to(ROOT / '.local/tasks')
    except ValueError:
        return False
    return bool(set(part.casefold() for part in path.parts)
                & {'closure', 'evidence', 'decisions'})


def cleanup_check(directory, request_path, environment=None):
    environment = environment or resolve_environment()
    try:
        request = _validate_cleanup_request(directory, read_json(request_path))
    except (OSError, ValueError, TypeError) as exc:
        return {'ok': False, 'task_id': directory.name,
                'blocking': [f'Cleanup request invalid: {exc}'], 'checks': {},
                'selected': [], 'thread_actions': 'host-only', 'cleanup_scope': []}
    blocking, checks = [], {}
    try:
        review = review_status(directory)
        checks['review'] = review
        if not review['coverage']['current']:
            blocking.append('Latest review does not cover the current contract or delivery version')
        if review['overall'] != '通过':
            blocking.append(f'Review overall is {review["overall"]}, not 通过')
        for key in ('business', 'knowledge'):
            status = review['surfaces'][key]['status']
            if status not in {'accepted', 'not_required', 'approved', 'skipped', 'completed'}:
                blocking.append(f'{key} status is not terminal: {status}')
    except (OSError, ValueError) as exc:
        checks['review'] = {'error': str(exc)}
        blocking.append(f'Review unavailable: {exc}')
    manifest_result = None
    delivery_manifest = None
    manifest_file = directory / 'closure/manifest.json'
    if manifest_file.is_file():
        try:
            delivery_manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
            archive_root = (Path(environment['vault_root']) / '99 附件' /
                            '任务归档' / directory.name)
            manifest_result = task_closure.validate(
                directory, delivery_manifest, archived_root=archive_root
            )
        except (OSError, ValueError, TypeError) as exc:
            blocking.append(f'Closure manifest invalid: {exc}')
            delivery_manifest = None
    else:
        blocking.append('Closure manifest is missing')
    checks['closure'] = manifest_result
    try:
        materials = verify_materials(directory, environment, strict_archive=True,
                                     delivery_manifest=delivery_manifest)
        checks['materials'] = materials
        if not materials['ok']:
            blocking.append('Material verification has blocking issues')
    except (OSError, ValueError, EnvironmentConfigError) as exc:
        checks['materials'] = {'error': str(exc)}
        blocking.append(f'Material verification unavailable: {exc}')
    try:
        receipt = receipt_status(directory)
        checks['receipt'] = receipt
        if not receipt['delivered']:
            blocking.append('Receipt has no delivered readback record')
        elif receipt['latest_delivery'].get('version') != receipt.get('version'):
            blocking.append('Latest receipt delivery does not cover the current receipt version')
    except (OSError, ValueError) as exc:
        checks['receipt'] = {'error': str(exc)}
        blocking.append(f'Receipt unavailable: {exc}')
    metadata = task_metadata_file(directory)
    required_threads = (
        metadata['thread']['source_thread_id'],
        metadata['thread']['task_thread_id'],
    )
    for thread_id in required_threads:
        if not thread_id:
            blocking.append('Task card is missing a source or task thread ID')
        elif thread_id not in request['_thread_states']:
            blocking.append(f'Cleanup request is missing thread state for {thread_id}')
    source_thread_id = metadata['thread']['source_thread_id']
    for thread_id, item in request['_thread_states'].items():
        if item['status'] in {'waiting', 'unknown', 'deleted_manual'} or (
            item['status'] == 'active' and thread_id != source_thread_id
        ):
            blocking.append(f'Thread {thread_id} is {item["status"]}; cleanup must skip')
        if item['status'] == 'unavailable':
            blocking.append(f'Thread {thread_id} availability is unresolved')
    manifest = load_materials(directory)
    entries = {entry['id']: entry for entry in manifest['entries']}
    workspace_entry_ids = {
        entry['id'] for entry in manifest['entries']
        if entry.get('workspace_managed')
    }
    requested_workspace_ids = workspace_entry_ids & set(request['entry_ids'])
    if requested_workspace_ids and requested_workspace_ids != workspace_entry_ids:
        blocking.append(
            'Cleanup request must include every task-workspace entry together'
        )
    owned = [Path(entry['source']).resolve() for entry in manifest['entries']]
    for root in request['_roots']:
        if not root.exists():
            blocking.append(f'Cleanup root is missing: {root}')
            continue
        if is_reparse_point(root):
            blocking.append(f'Cleanup root is a link or junction: {root}')
            continue
        for path in root.rglob('*'):
            if is_reparse_point(path):
                blocking.append(f'Unregistered link in cleanup root: {path}')
            elif path.is_dir() and not any(
                path.resolve() == item or _within(path, item)
                for item in owned
            ):
                blocking.append(f'Unregistered directory in cleanup root: {path}')
            elif path.is_file() and not any(path.resolve() == item or _within(path, item)
                                                for item in owned):
                blocking.append(f'Unregistered file in cleanup root: {path}')
    selected = []
    for entry_id in request['entry_ids']:
        entry = entries.get(entry_id)
        if entry is None:
            blocking.append(f'Unknown cleanup entry: {entry_id}')
            continue
        temporary = (
            entry['role'] == 'temporary'
            and entry['retention'] == 'temporary'
        )
        archived_copy = bool(
            entry.get('cleanup_after_archive')
            and entry['role'] in {'user_original', 'final_output'}
            and entry['retention'] == 'required'
            and entry.get('target')
        )
        if not temporary and not archived_copy:
            blocking.append(f'{entry_id} is neither temporary nor an archived task copy')
            continue
        if entry.get('referenced_by_task_ids'):
            blocking.append(f'{entry_id} is referenced by another task')
            continue
        source = Path(entry['source']).resolve()
        if not source.exists():
            blocking.append(f'{entry_id} source is missing')
            continue
        if not any(_within(source, root) for root in request['_roots']):
            blocking.append(f'{entry_id} is outside all allowed roots')
            continue
        if _reserved_path(source):
            blocking.append(f'{entry_id} points at a protected task file')
            continue
        if is_reparse_point(source):
            blocking.append(f'{entry_id} is a link or junction')
            continue
        now = snapshot(source)
        if not _snapshot_equal(now, entry.get('source_snapshot')):
            blocking.append(f'{entry_id} changed after registration')
            continue
        if _unknown_directories(source, now):
            blocking.append(f'{entry_id} contains unregistered directories')
            continue
        if archived_copy:
            target = _target_environment_path(environment, entry['target'])
            expected_target = entry.get('target_snapshot')
            if not target.exists():
                blocking.append(f'{entry_id} archive target is missing')
                continue
            target_now = snapshot(target)
            if (expected_target is None
                    or not _snapshot_equal(target_now, expected_target)
                    or not _snapshot_equal(target_now, now)):
                blocking.append(f'{entry_id} archive target is missing, changed or mismatched')
                continue
        selected.append({
            'entry_id': entry_id,
            'path': str(source),
            'snapshot': now,
            'action': 'delete_temporary' if temporary else 'prune_archived_task_copy',
        })
    return {
        'ok': not blocking,
        'task_id': directory.name,
        'blocking': blocking,
        'checks': checks,
        'selected': selected,
        'thread_actions': 'host-only; task_closeout.py does not archive or delete threads',
        'cleanup_scope': [str(root) for root in request['_roots']],
    }


def _delete_verified(path, expected):
    path = Path(path).resolve()
    current = snapshot(path)
    require(_snapshot_equal(current, expected), 'Cleanup target changed before deletion')
    require(not _unknown_directories(path, expected),
            'Cleanup target contains unregistered directories')
    if path.is_file():
        path.unlink()
        return
    for current_dir, dirs, files in os.walk(path, topdown=False):
        current_path = Path(current_dir)
        for name in files:
            item = current_path / name
            require(not is_reparse_point(item), f'Refusing linked file: {item}')
            item.unlink()
        for name in dirs:
            item = current_path / name
            require(not is_reparse_point(item), f'Refusing linked directory: {item}')
            item.rmdir()
    path.rmdir()


def cleanup_apply(directory, request_path, environment=None, *, confirm=False):
    require(confirm, 'Explicit --confirm is required for file cleanup')
    result = cleanup_check(directory, request_path, environment)
    if not result['ok']:
        return {**result, 'applied': False, 'reason': 'preflight_blocked'}
    deleted = []
    for item in result['selected']:
        _delete_verified(item['path'], item['snapshot'])
        deleted.append({
            'entry_id': item['entry_id'],
            'path': item['path'],
            'action': item['action'],
            'bytes': item['snapshot']['size'],
            'deleted': True,
        })
    return {
        'ok': True,
        'task_id': directory.name,
        'applied': True,
        'deleted': deleted,
        'deleted_bytes': sum(item['bytes'] for item in deleted),
        'physical_reclaim_verified': False,
        'thread_actions_performed': False,
        'limitations': [
            'File deletion is based on an immediate recheck, not an atomic filesystem transaction.',
            'Physical disk reclaim and host thread deletion are not verified by this script.',
        ],
    }


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task-root', type=Path, default=TASK_ROOT,
                        help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest='command', required=True)

    review_init_parser = commands.add_parser('review-init')
    review_init_parser.add_argument('task_id')
    review_init_parser.add_argument('definition', type=Path)

    review_record_parser = commands.add_parser('review-record')
    review_record_parser.add_argument('task_id')
    review_record_parser.add_argument('event', type=Path)

    review_status_parser = commands.add_parser('review-status')
    review_status_parser.add_argument('task_id')

    materials_init_parser = commands.add_parser('materials-init')
    materials_init_parser.add_argument('task_id')
    materials_init_parser.add_argument('--connector-vault')

    materials_add_parser = commands.add_parser('materials-add')
    materials_add_parser.add_argument('task_id')
    materials_add_parser.add_argument('entry', type=Path)
    materials_add_parser.add_argument('--connector-vault')

    materials_register_parser = commands.add_parser('materials-register')
    materials_register_parser.add_argument('task_id')
    materials_register_parser.add_argument('--id', required=True)
    materials_register_parser.add_argument('--role', required=True, choices=sorted(MATERIAL_ROLES))
    materials_register_parser.add_argument('--retention', required=True, choices=sorted(RETENTION))
    materials_register_parser.add_argument('--source', required=True)
    materials_register_parser.add_argument('--target')
    materials_register_parser.add_argument('--connector-vault')

    materials_batch_parser = commands.add_parser('materials-add-batch')
    materials_batch_parser.add_argument('task_id')
    materials_batch_parser.add_argument('batch', type=Path)
    materials_batch_parser.add_argument('--connector-vault')

    materials_verify_parser = commands.add_parser('materials-verify')
    materials_verify_parser.add_argument('task_id')
    materials_verify_parser.add_argument('--connector-vault')
    materials_verify_parser.add_argument('--strict-archive', action='store_true')

    materials_refresh_parser = commands.add_parser('materials-refresh')
    materials_refresh_parser.add_argument('task_id')
    materials_refresh_parser.add_argument('entry_id')
    materials_refresh_parser.add_argument('--connector-vault')
    materials_refresh_parser.add_argument('--confirm', action='store_true')

    workspace_init_parser = commands.add_parser('workspace-init')
    workspace_init_parser.add_argument('task_id')
    workspace_init_parser.add_argument('--connector-vault')

    workspace_intake_parser = commands.add_parser('workspace-intake')
    workspace_intake_parser.add_argument('task_id')
    workspace_intake_parser.add_argument('source')
    workspace_intake_parser.add_argument('--name')
    workspace_intake_parser.add_argument('--connector-vault')

    workspace_sync_parser = commands.add_parser('workspace-sync')
    workspace_sync_parser.add_argument('task_id')
    workspace_sync_parser.add_argument('--connector-vault')

    archive_apply_parser = commands.add_parser('archive-apply')
    archive_apply_parser.add_argument('task_id')
    archive_apply_parser.add_argument('--connector-vault')
    archive_apply_parser.add_argument('--write', action='store_true')

    summary_write_parser = commands.add_parser('summary-write')
    summary_write_parser.add_argument('task_id')
    summary_write_parser.add_argument('--body', type=Path, required=True)
    summary_write_parser.add_argument('--connector-vault')
    summary_write_parser.add_argument('--receipt-target')
    summary_write_parser.add_argument('--replace-sha')

    find_summary_parser = commands.add_parser('find-summary')
    find_summary_parser.add_argument('task_id')
    find_summary_parser.add_argument('--connector-vault')

    link_check_parser = commands.add_parser('link-check')
    link_check_parser.add_argument('task_id')
    link_check_parser.add_argument('--connector-vault')

    receipt_build_parser = commands.add_parser('receipt-build')
    receipt_build_parser.add_argument('task_id')
    receipt_build_parser.add_argument('--connector-vault')
    receipt_build_parser.add_argument('--summary-target')
    receipt_build_parser.add_argument('--task-card')
    receipt_build_parser.add_argument('--manifest-target')
    receipt_build_parser.add_argument('--replace-sha')

    receipt_record_parser = commands.add_parser('receipt-record')
    receipt_record_parser.add_argument('task_id')
    receipt_record_parser.add_argument('--status', required=True,
                                       choices=('sent', 'delivered', 'failed', 'unknown', 'unavailable'))
    receipt_record_parser.add_argument('--method', required=True)
    receipt_record_parser.add_argument('--target-thread-id', required=True)
    receipt_record_parser.add_argument('--evidence', required=True)
    receipt_record_parser.add_argument('--observed-at')
    receipt_record_parser.add_argument('--message-id')

    receipt_status_parser = commands.add_parser('receipt-status')
    receipt_status_parser.add_argument('task_id')

    cleanup_check_parser = commands.add_parser('cleanup-check')
    cleanup_check_parser.add_argument('task_id')
    cleanup_check_parser.add_argument('request', type=Path)
    cleanup_check_parser.add_argument('--connector-vault')

    cleanup_apply_parser = commands.add_parser('cleanup-apply')
    cleanup_apply_parser.add_argument('task_id')
    cleanup_apply_parser.add_argument('request', type=Path)
    cleanup_apply_parser.add_argument('--connector-vault')
    cleanup_apply_parser.add_argument('--confirm', action='store_true')
    return parser


def _dispatch(args):
    root = args.task_root.resolve()
    directory = task_directory(args.task_id, root)
    environment = None
    if any(
        hasattr(args, name) for name in
        ('connector_vault',)
    ) and args.command not in {'review-init', 'review-record', 'review-status',
                               'receipt-record', 'receipt-status'}:
        environment = resolve_environment(connector_vault=args.connector_vault)
    if args.command == 'review-init':
        return review_init(directory, args.definition)
    if args.command == 'review-record':
        return review_record(directory, args.event)
    if args.command == 'review-status':
        return review_status(directory)
    if args.command == 'materials-init':
        return materials_init(directory, environment)
    if args.command == 'materials-add':
        return materials_add(directory, args.entry, environment)
    if args.command == 'materials-register':
        return materials_register(directory, {
            'id': args.id, 'role': args.role, 'retention': args.retention,
            'source': args.source, 'target': args.target,
        }, environment)
    if args.command == 'materials-add-batch':
        return materials_add_batch(directory, args.batch, environment)
    if args.command == 'materials-verify':
        return verify_materials(directory, environment, strict_archive=args.strict_archive)
    if args.command == 'materials-refresh':
        return refresh_material_snapshot(
            directory, args.entry_id, environment, confirm=args.confirm)
    if args.command == 'workspace-init':
        return workspace_init(directory, environment)
    if args.command == 'workspace-intake':
        return workspace_intake(
            directory, args.source, name=args.name, environment=environment
        )
    if args.command == 'workspace-sync':
        return workspace_sync(directory, environment)
    if args.command == 'archive-apply':
        return archive_apply(directory, environment, write=args.write)
    if args.command == 'summary-write':
        return summary_write(
            directory, args.body, environment,
            receipt_target=args.receipt_target, replace_sha=args.replace_sha,
        )
    if args.command == 'find-summary':
        return find_summary(directory, environment)
    if args.command == 'link-check':
        return link_check(directory, environment)
    if args.command == 'receipt-build':
        return receipt_build(
            directory, environment, summary_target=args.summary_target,
            task_card=args.task_card, manifest_target=args.manifest_target,
            replace_sha=args.replace_sha,
        )
    if args.command == 'receipt-record':
        return receipt_record(
            directory, status=args.status, method=args.method,
            target_thread_id=args.target_thread_id, evidence=args.evidence,
            observed_at=args.observed_at, message_id=args.message_id,
        )
    if args.command == 'receipt-status':
        return receipt_status(directory)
    if args.command == 'cleanup-check':
        return cleanup_check(directory, args.request, environment)
    return cleanup_apply(
        directory, args.request, environment, confirm=args.confirm
    )


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = _dispatch(args)
    except (OSError, ValueError, TypeError, EnvironmentConfigError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('ok') else 3


if __name__ == '__main__':
    raise SystemExit(main())
