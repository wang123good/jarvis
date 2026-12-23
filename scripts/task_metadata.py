"""Allocate task IDs and validate structured task metadata stored in contract.md."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from functools import wraps
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
TASK_ROOT = ROOT / '.local/tasks'
SHANGHAI = timezone(timedelta(hours=8))
MONTH_PERIOD = r'[0-9]{2}(?:0[1-9]|1[0-2])'
YEAR_PERIOD = r'(?!0000)[0-9]{4}'
# The four-digit S/L period also accepts existing monthly IDs without rewriting them.
TASK_ID_PATTERN = re.compile(rf'^(?:T-{MONTH_PERIOD}|[SL]-{YEAR_PERIOD})-[0-9]{{3,}}$')
TASK_PREFIXES = {'execution': 'T', 'research': 'S', 'learning': 'L'}
TASK_DIRECTORY_PATTERN = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{0,79}$')
METADATA_PATTERN = re.compile(
    r'```json[ \t]+task-metadata[ \t]*\r?\n(?P<body>.*?)\r?\n```',
    re.DOTALL,
)
STATUSES = (
    '待澄清',
    '待复核',
    '执行中',
    '待用户决策',
    '已暂停',
    '已交付待验收',
    '已交付待笔记复核',
    '笔记待修改',
    '已交付无需验收',
    '已验收',
    '已取消',
    '失败/停止',
)
CONCLUSION_STATES = {'pending', 'complete', 'unknown', 'not_applicable'}
SKILL_STATES = {
    'not_evaluated',
    'none',
    'reuse_existing',
    'template_or_script',
    'skill_candidate',
    'deferred',
    'not_applicable',
}
DESIGN_STATES = {
    'not_evaluated',
    'none',
    'candidate',
    'adopted',
    'rejected',
    'deferred',
    'not_applicable',
}
TITLE_SYNC_STATES = {'pending', 'synced', 'failed', 'unavailable', 'not_applicable'}
TITLE_PHRASE_MIN_CHARS = 1
TITLE_PHRASE_MAX_CHARS = 10
REVISION_FIELDS = ('contract_revision', 'plan_revision')
COMPLETED = {'已验收', '已交付无需验收'}
CLOSED = COMPLETED | {'已取消'}
DATE_FIELDS = ('created', 'delivered', 'accepted', 'closed', 'completed', 'applicable')
REVIEWED = {'已交付待笔记复核', '笔记待修改', '已验收', '已交付无需验收'}
DELIVERED = '已交付待验收'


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


def safe_relative_path(value, label):
    require(isinstance(value, str) and value.strip(), f'{label} must be a nonempty relative path')
    portable = value.replace('\\', '/')
    require(not Path(portable).is_absolute() and not PureWindowsPath(value).drive
            and '..' not in portable.split('/'), f'{label} must stay relative')


def month_text(value):
    require(isinstance(value, str) and re.fullmatch(r'\d{4}', value), 'Month must use YYMM')
    month = int(value[2:])
    require(1 <= month <= 12, 'Month must use YYMM with a month from 01 to 12')
    return value


def current_month(value=None):
    return (value or datetime.now(SHANGHAI)).strftime('%y%m')


def current_year(value=None):
    current = value.astimezone(SHANGHAI) if value is not None else datetime.now(SHANGHAI)
    return f'{current.year:04d}'


def allocate_task_id(task_root=TASK_ROOT, month=None, task_type='execution', type_source=None, *, year=None):
    """Atomically reserve the next ID by creating its task directory."""
    require(task_type in TASK_PREFIXES, 'Unknown task type')
    if task_type == 'execution':
        require(year is None, '--year is only for S/L tasks')
        period_field = 'month'
        period = month_text(current_month() if month is None else month)
    else:
        require(month is None, 'S/L tasks use --year, not --month')
        require(isinstance(type_source, str) and type_source.strip(),
                'S/L allocation requires the explicit user initiation reference')
        period_field = 'year'
        period = current_year() if year is None else year
        require(isinstance(period, str) and re.fullmatch(YEAR_PERIOD, period), 'Year must use YYYY')
    root = Path(task_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    prefix = f'{TASK_PREFIXES[task_type]}-{period}-'
    highest = 0
    for child in root.iterdir():
        if not child.is_dir():
            continue
        match = re.fullmatch(re.escape(prefix) + r'(\d{3,})', child.name)
        if match:
            highest = max(highest, int(match.group(1)))
    candidate = highest
    while True:
        candidate += 1
        task_id = f'{prefix}{candidate:03d}'
        directory = root / task_id
        try:
            directory.mkdir()
        except FileExistsError:
            continue
        if task_type != 'execution':
            with (directory / 'type-source.json').open('x', encoding='utf-8') as stream:
                allocation = {'task_id': task_id, 'task_type': task_type, 'type_source': type_source}
                if task_type == 'research':
                    allocation['research_policy'] = 1
                json.dump(allocation, stream, ensure_ascii=False)
        return {'task_id': task_id, 'directory': str(directory), period_field: period, 'task_type': task_type}


def task_type_for(task_id):
    if not TASK_ID_PATTERN.fullmatch(task_id):
        return None
    return next(kind for kind, prefix in TASK_PREFIXES.items() if prefix == task_id[0])


def title_phrase_for(metadata):
    thread = metadata.get('thread')
    if isinstance(thread, dict) and thread.get('title_phrase'):
        return thread['title_phrase']
    return metadata['task_name']


def display_status(metadata):
    status = metadata['status']
    if 'parent_mode' not in metadata:
        return status
    if status in COMPLETED:
        return '已完成'
    if status == '已取消':
        return '已终止'
    if status in ('已暂停', '失败/停止'):
        return '已暂停'
    return '进行中' if status == '执行中' else '待确认'


def title_for(metadata):
    return f"【{metadata['task_id']}】{title_phrase_for(metadata)}【{display_status(metadata)}】"


def _validate_decision(value, field, allowed):
    require(isinstance(value, dict) and set(value) == {'state', 'note'},
            f'{field} needs state and note')
    require(value['state'] in allowed, f'Invalid {field}.state')
    require(value['note'] is None or
            (isinstance(value['note'], str) and value['note'].strip()), f'Invalid {field}.note')


def validate_approved_revisions(value):
    require(isinstance(value, dict) and set(value) == {*REVISION_FIELDS, 'approval_ref'},
            'Approved revisions need contract_revision, plan_revision and approval_ref')
    require(all(type(value[key]) is int and value[key] >= 1 for key in REVISION_FIELDS),
            'Approved revisions must be positive integers')
    require(isinstance(value['approval_ref'], str) and value['approval_ref'].strip(),
            'Approved revisions need a human approval reference')


def validate_title_phrase(value):
    require(isinstance(value, str), 'title_phrase must be a string')
    require(value and value == value.strip(),
            'title_phrase must be nonempty without surrounding whitespace')
    require(value.isprintable(), 'title_phrase must be single-line printable text')
    require('【' not in value and '】' not in value,
            'title_phrase cannot contain title brackets')
    require(TITLE_PHRASE_MIN_CHARS <= len(value) <= TITLE_PHRASE_MAX_CHARS,
            f'title_phrase must be {TITLE_PHRASE_MIN_CHARS}-{TITLE_PHRASE_MAX_CHARS} characters')


def validate_metadata(metadata, expected_task_id=None):
    require(isinstance(metadata, dict), 'Task metadata must be an object')
    required = {
        'schema_version', 'task_id', 'task_name', 'category', 'created_at',
        'completed_at', 'status', 'conclusion', 'skill_decision',
        'jarvis_design_decision', 'evidence', 'thread',
    }
    require(required <= set(metadata), 'Task metadata is missing required fields')
    require(type(metadata['schema_version']) is int and metadata['schema_version'] == 1,
            'Unsupported task metadata schema')
    require(isinstance(metadata['task_id'], str) and TASK_ID_PATTERN.fullmatch(metadata['task_id']),
            'Invalid task_id')
    if expected_task_id is not None:
        require(metadata['task_id'] == expected_task_id, 'Task ID does not match its directory')
    kind = task_type_for(metadata['task_id'])
    if 'parent_mode' in metadata:
        require(kind in ('research', 'learning') and metadata['parent_mode'] in ('continuous', 'batched'),
                'Invalid long task parent mode')
    require(metadata.get('task_type', 'execution') == kind, 'Task type does not match its ID prefix')
    if kind != 'execution':
        require(isinstance(metadata.get('type_source'), str) and metadata['type_source'].strip(),
                'S/L cards need the explicit user initiation reference')
    parent = metadata.get('parent_task_id')
    phase = metadata.get('phase_id')
    if parent is not None or phase is not None:
        require(kind == 'execution' and isinstance(parent, str) and
                task_type_for(parent) in {'research', 'learning'}, 'Only T can be a child of S/L')
        require(isinstance(phase, str) and re.fullmatch(r'P\d{2,}', phase), 'Child needs a phase ID')
        require(all(isinstance(metadata.get(key), str) and metadata[key].strip()
                    for key in ('parent_thread_id', 'dispatch_ref')), 'Child needs a parent thread and dispatch approval reference')
    else:
        require(metadata.get('parent_thread_id') is None and metadata.get('dispatch_ref') is None,
                'Parent binding requires a parent task and phase')
    if 'approved_revisions' in metadata:
        require(parent is not None, 'Receipt revision approval is only for a linked T child')
        validate_approved_revisions(metadata['approved_revisions'])
    require(isinstance(metadata['task_name'], str) and metadata['task_name'].strip()
            and '\n' not in metadata['task_name'] and '\r' not in metadata['task_name'],
            'task_name must be one nonempty line')
    require(isinstance(metadata['category'], str) and metadata['category'].strip(),
            'category must be nonempty')
    parse_datetime(metadata['created_at'], 'created_at')
    if metadata['completed_at'] is not None:
        parse_datetime(metadata['completed_at'], 'completed_at')
    for field in ('delivered_at', 'accepted_at', 'closed_at'):
        if metadata.get(field) is not None:
            parse_datetime(metadata[field], field)
    for field in ('delivery_revision', 'reopen_count'):
        if field in metadata:
            require(type(metadata[field]) is int and metadata[field] >= 0, f'Invalid {field}')
    require(isinstance(metadata.get('status_history', []), list), 'Invalid status history')
    require(metadata['status'] in STATUSES, 'Invalid task status')
    conclusion = metadata['conclusion']
    require(isinstance(conclusion, dict) and set(conclusion) == {'state', 'text'},
            'conclusion needs state and text')
    require(conclusion['state'] in CONCLUSION_STATES, 'Invalid conclusion.state')
    require(conclusion['text'] is None or
            (isinstance(conclusion['text'], str) and conclusion['text'].strip()),
            'Invalid conclusion.text')
    if conclusion['state'] == 'complete':
        require(conclusion['text'] is not None, 'A complete conclusion needs text')
    _validate_decision(metadata['skill_decision'], 'skill_decision', SKILL_STATES)
    _validate_decision(metadata['jarvis_design_decision'], 'jarvis_design_decision', DESIGN_STATES)
    evidence = metadata['evidence']
    require(isinstance(evidence, list) and evidence, 'evidence must be a nonempty list')
    for index, path in enumerate(evidence):
        safe_relative_path(path, f'evidence[{index}]')
    thread = metadata['thread']
    required_thread = {'source_thread_id', 'task_thread_id', 'project_id', 'title_sync'}
    require(isinstance(thread, dict) and
            required_thread <= set(thread) <= required_thread | {'title_phrase'},
            'thread metadata is incomplete')
    if 'title_phrase' in thread:
        validate_title_phrase(thread['title_phrase'])
    for field in ('source_thread_id', 'task_thread_id', 'project_id'):
        require(thread[field] is None or
                (isinstance(thread[field], str) and thread[field].strip()),
                f'Invalid thread.{field}')
    sync = thread['title_sync']
    require(isinstance(sync, dict) and
            set(sync) == {'status', 'expected_title', 'observed_title', 'checked_at', 'error'},
            'thread.title_sync is incomplete')
    require(sync['status'] in TITLE_SYNC_STATES, 'Invalid thread title sync status')
    expected = title_for(metadata)
    if sync['status'] == 'not_applicable':
        require(thread['task_thread_id'] is None, 'A bound thread cannot have a not_applicable title sync')
        require(sync['expected_title'] is None and sync['observed_title'] is None,
                'A not_applicable title sync cannot carry titles')
    else:
        require(thread['task_thread_id'] is not None, 'Title sync requires a task_thread_id')
        require(sync['expected_title'] == expected, 'Stored expected title is stale')
    if sync['status'] == 'synced':
        require(sync['observed_title'] == expected, 'Synced title does not match the task card')
        parse_datetime(sync['checked_at'], 'thread.title_sync.checked_at')
        require(sync['error'] is None, 'A synced title cannot carry an error')
    elif sync['status'] == 'failed':
        parse_datetime(sync['checked_at'], 'thread.title_sync.checked_at')
        require(sync['observed_title'] is not None and sync['error'] is not None,
                'A failed title sync needs observed title and error')
    elif sync['status'] == 'pending':
        require(sync['observed_title'] is None and sync['checked_at'] is None and sync['error'] is None,
                'A pending title sync cannot claim an observation')
    elif sync['status'] == 'unavailable':
        parse_datetime(sync['checked_at'], 'thread.title_sync.checked_at')
        require(sync['observed_title'] is None and isinstance(sync['error'], str)
                and sync['error'].strip(),
                'An unavailable thread needs a check time and reason, but no observed title')
    return metadata


def metadata_block(metadata):
    return '```json task-metadata\n' + json.dumps(
        metadata, ensure_ascii=False, indent=2) + '\n```'


def load_structured_metadata(path, expected_task_id=None):
    text = Path(path).read_text(encoding='utf-8')
    match = METADATA_PATTERN.search(text)
    require(match is not None, 'Missing task-metadata block')
    try:
        metadata = json.loads(match.group('body'))
    except ValueError as exc:
        raise ValueError(f'Invalid task-metadata JSON: {exc}') from exc
    return validate_metadata(metadata, expected_task_id)


def contract_baseline(path):
    path = Path(path)
    require(path.resolve() == path.absolute(), 'Redirected task card')
    text = path.read_text(encoding='utf-8')
    match = METADATA_PATTERN.search(text)
    if not match:
        require('task-metadata' not in text, 'Malformed task metadata')
        return text, None
    require(not METADATA_PATTERN.search(text, match.end()), 'Ambiguous task metadata')
    card = validate_metadata(json.loads(match.group('body')), path.parent.name)
    fixed = {key: value for key, value in card.items() if key not in {
        'status', 'completed_at', 'delivered_at', 'accepted_at', 'closed_at', 'status_history',
        'conclusion', 'skill_decision', 'jarvis_design_decision', 'evidence', 'budget_usage', 'review_result',
        'delivery_revision', '_metadata_kind', '_missing_fields', '_warnings'}}
    fixed['thread'] = {key: value for key, value in card['thread'].items() if key != 'title_sync'}
    body = text[:match.start()] + metadata_block(dict(sorted(fixed.items()))) + text[match.end():]
    return _replace_status_line(body, '<runtime>'), card


def baseline_pin(path):
    baseline, card = contract_baseline(path)
    if card:
        baseline = json.dumps([baseline, card.get('delivery_revision', 0)], ensure_ascii=False)
    return {'file': 'contract.md', 'mode': 'baseline-v1',
            'sha256': hashlib.sha256(baseline.encode('utf-8')).hexdigest()}


def _line(text, label):
    match = re.search(rf'(?m)^-\s*{re.escape(label)}[：:]\s*(.*)$', text)
    return match.group(1).strip() if match else None


def _status_from_line(value):
    if value:
        for status in sorted(STATUSES, key=len, reverse=True):
            if status in value:
                return status
    return None


def _timestamp_from_line(value):
    if not value:
        return None
    match = re.search(r'\d{4}-\d{2}-\d{2}T[^\s；;，,）)]+(?:[+-]\d{2}:\d{2})?', value)
    if not match:
        return None
    try:
        parse_datetime(match.group(0), 'timestamp')
    except ValueError:
        return None
    return match.group(0)


def parse_legacy_contract(path, task_id):
    text = Path(path).read_text(encoding='utf-8')
    heading = re.search(r'(?m)^#\s+([^：:\r\n]+)[：:]\s*(.+)$', text)
    heading_id = heading.group(1).strip() if heading else None
    task_name = heading.group(2).strip() if heading else None
    status = _status_from_line(_line(text, '状态'))
    category = _line(text, '类别') or _line(text, '任务类别')
    created_at = _timestamp_from_line(_line(text, '创建时间'))
    completed_text = _line(text, '完成时间')
    completed_at = None if completed_text and '未完成' in completed_text else _timestamp_from_line(completed_text)
    conclusion_text = _line(text, '任务结论简报')
    skill_text = _line(text, 'Skill 固化判断') or _line(text, 'Skill 决策')
    design_text = _line(text, 'JARVIS 设计固化判断') or _line(text, '设计固化判断')
    missing = []
    for name, value in (
        ('task_name', task_name),
        ('category', category),
        ('created_at', created_at),
        ('status', status),
        ('conclusion', conclusion_text),
        ('skill_decision', skill_text),
        ('jarvis_design_decision', design_text),
    ):
        if value is None:
            missing.append(name)
    warnings = []
    if heading_id and heading_id != task_id:
        warnings.append(f'Heading task ID {heading_id} differs from directory task ID {task_id}')
    return {
        'schema_version': 1,
        'task_id': task_id,
        'task_name': task_name,
        'category': category,
        'created_at': created_at,
        'completed_at': completed_at,
        'status': status,
        'conclusion': {'state': 'unknown' if conclusion_text is None else 'complete',
                       'text': conclusion_text},
        'skill_decision': {'state': 'unknown' if skill_text is None else 'recorded',
                           'note': skill_text},
        'jarvis_design_decision': {'state': 'unknown' if design_text is None else 'recorded',
                                   'note': design_text},
        'evidence': ['contract.md'],
        'thread': None,
        '_metadata_kind': 'legacy',
        '_missing_fields': missing,
        '_warnings': warnings,
    }


def load_card(directory, task_id=None):
    directory = Path(directory)
    task_id = task_id or directory.name
    contract = directory / 'contract.md'
    require(contract.is_file(), 'Missing contract.md')
    text = contract.read_text(encoding='utf-8')
    if TASK_ID_PATTERN.fullmatch(task_id) and METADATA_PATTERN.search(text):
        metadata = load_structured_metadata(contract, task_id)
        metadata['_metadata_kind'] = 'structured'
        metadata['_missing_fields'] = []
        metadata['_warnings'] = []
        return metadata
    require(not task_id.startswith(('S-', 'L-')), 'S/L cards require a valid ID and structured metadata')
    return parse_legacy_contract(contract, task_id)


def _replace_status_line(text, status):
    pattern = re.compile(r'(?m)^-\s*状态[：:].*$')
    require(pattern.search(text) is not None, 'Task card is missing its status line')
    return pattern.sub(f'- 状态：{status}', text, count=1)


def write_metadata(contract, metadata):
    contract = Path(contract)
    metadata = {key: value for key, value in metadata.items() if key not in ('_metadata_kind', '_missing_fields', '_warnings')}
    validate_metadata(metadata, contract.parent.name)
    original = contract.read_bytes()
    text = original.decode('utf-8')
    match = METADATA_PATTERN.search(text)
    require(match is not None, 'Task card is missing its task-metadata block')
    updated = text[:match.start()] + metadata_block(metadata) + text[match.end():]
    updated = _replace_status_line(updated, metadata['status'])
    temporary = contract.with_name(f'.{contract.name}.{uuid4().hex}.tmp')
    try:
        with temporary.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(updated)
        require(contract.read_bytes() == original, 'Task card changed while metadata was being updated')
        os.replace(temporary, contract)
    finally:
        if temporary.exists():
            temporary.unlink()


def _task_directory(task_root, task_id):
    require(TASK_DIRECTORY_PATTERN.fullmatch(task_id), 'Invalid task directory ID')
    root = Path(task_root).resolve()
    directory = (root / task_id).resolve()
    require(directory == root / task_id and directory.is_dir(), 'Use an existing task directory')
    return directory


def require_unique_thread(task_root, task_id, project_id, thread_id):
    if not thread_id or not project_id:
        return
    root = Path(task_root).resolve()
    for directory in sorted(root.iterdir()):
        if directory.name == task_id or not TASK_ID_PATTERN.fullmatch(directory.name):
            continue
        path = directory / 'contract.md'
        if not path.is_file():
            continue
        require(path.resolve() == path, f'Redirected task card: {directory.name}')
        match = METADATA_PATTERN.search(path.read_text(encoding='utf-8'))
        if not match:
            continue  # Historical cards without structured thread metadata cannot claim a thread.
        try:
            other = json.loads(match.group('body'))['thread']
            other_project, other_thread = other['project_id'], other['task_thread_id']
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f'Cannot verify thread ownership of {directory.name}') from exc
        if (isinstance(other_project, str) and other_project.strip() == project_id.strip()
                and isinstance(other_thread, str) and other_thread.strip() == thread_id.strip()):
            raise ValueError(f'Thread is already bound to {directory.name} in this project')


@contextmanager
def task_mutation_lock(task_root):
    path = Path(task_root).resolve() / '.thread-binding.lock'
    try:
        stream = path.open('x', encoding='utf-8')
    except FileExistsError as exc:
        raise ValueError('Task metadata or receipt writer is busy; check the existing writer before retrying') from exc
    try:
        with stream:
            stream.write(str(os.getpid()))
        yield
    finally:
        path.unlink()


def serialized_mutation(operation):
    @wraps(operation)
    def locked(task_root, *args, **kwargs):
        with task_mutation_lock(task_root):
            return operation(task_root, *args, **kwargs)
    return locked


def linked_parent(task_root, child):
    parent_id = child['parent_task_id']
    directory = _task_directory(task_root, parent_id)
    parent = load_structured_metadata(directory / 'contract.md', parent_id)
    thread = parent['thread']
    require(thread['task_thread_id'] is not None and thread['task_thread_id'] == child['parent_thread_id'],
            'Parent thread binding does not match')
    require(thread['project_id'] and thread['project_id'] == child['thread']['project_id'],
            'Parent and child must belong to the same project')
    require(child['thread']['source_thread_id'] == thread['task_thread_id'] and
            child['thread']['task_thread_id'] != thread['task_thread_id'], 'Child needs a separate thread from its parent')
    require_unique_thread(task_root, parent_id, thread['project_id'], thread['task_thread_id'])
    return parent


def _set_status_fields(metadata, status):
    metadata['status'] = status
    sync = metadata['thread']['title_sync']
    expected = title_for(metadata)
    if metadata['thread']['task_thread_id'] is None:
        sync.update(status='not_applicable', expected_title=None,
                    observed_title=None, checked_at=None, error=None)
    elif sync['status'] == 'unavailable':
        sync['expected_title'] = expected
    else:
        sync.update(status='pending', expected_title=expected,
                    observed_title=None, checked_at=None, error=None)
    return expected


def check_in_flight(directory):
    database = directory / 'loop.sqlite3'
    if not database.exists():
        return 0
    require(database.resolve() == database.absolute(), 'Redirected loop ledger')
    try:
        with closing(sqlite3.connect(database.absolute().as_uri() + '?mode=ro', uri=True)) as connection:
            row = connection.execute('SELECT state FROM events ORDER BY seq DESC LIMIT 1').fetchone()
            require(row, 'No loop state available')
            state = json.loads(row[0])
            require(state['active'] is None, 'Reconcile active attempt first')
            return state['attempts_used']
    except (sqlite3.Error, KeyError, TypeError) as exc:
        raise ValueError('Cannot confirm loop activity') from exc


@serialized_mutation
def record_approved_revisions(task_root, task_id, contract_revision, plan_revision, approval_ref):
    directory = _task_directory(task_root, task_id)
    path = directory / 'contract.md'
    require(path.resolve() == path, 'Redirected task card is not allowed')
    metadata = load_structured_metadata(path, task_id)
    require(metadata.get('parent_task_id'), 'Expected a linked T child task')
    approved = dict(contract_revision=contract_revision, plan_revision=plan_revision, approval_ref=approval_ref)
    validate_approved_revisions(approved)
    prior = metadata.get('approved_revisions')
    result = {'ok': True, 'task_id': task_id, 'approved_revisions': approved}
    if approved == prior:
        return result
    check_in_flight(directory)
    require(metadata['status'] not in {'已验收', '已取消', '已交付无需验收'},
            'Child is closed; explicitly reopen before recording a new approval')
    if prior is not None:
        deltas = [approved[key] - prior[key] for key in REVISION_FIELDS]
        require(all(delta in (0, 1) for delta in deltas) and any(deltas),
                'Advance each changed approved revision by one; never reuse or roll back an approval')
        require(approval_ref != prior['approval_ref'], 'New revisions need a new human approval reference')
    metadata['approved_revisions'] = approved
    if metadata['status'] in {'已交付待笔记复核', '笔记待修改'}:
        _set_status_fields(metadata, '已交付待验收')
        metadata.pop('accepted_at', None)
        metadata.pop('review_result', None)
        metadata['completed_at'] = None
    write_metadata(path, metadata)
    return result


@serialized_mutation
def set_status(task_root, task_id, status, completed_at=None, clear_completed_at=False, *,
               reopen_ref=None, usage=None):
    require(status in STATUSES, 'Invalid task status')
    require(not (completed_at and clear_completed_at), 'Choose set or clear completion time')
    directory = _task_directory(task_root, task_id)
    metadata = load_card(directory, task_id)
    require(metadata['_metadata_kind'] == 'structured',
            'Legacy task cards are read-only; add structured metadata before changing status')
    previous = metadata['status']
    if status in CLOSED | REVIEWED | {DELIVERED}:
        attempts = check_in_flight(directory)
        if isinstance(usage, dict) and 'steps' in usage:
            require(type(usage['steps']) is int and usage['steps'] >= attempts, 'Usage below ledger attempts')
    child = bool(metadata.get('parent_task_id'))
    parent = task_type_for(task_id) != 'execution'
    stamp = now_text()
    require(completed_at is None or status in COMPLETED, 'Completion requires final acceptance')
    if completed_at is not None:
        parse_datetime(completed_at, 'completed_at')
    require(not clear_completed_at or status not in CLOSED, 'Closed tasks need a completion time')
    require(not reopen_ref or previous in CLOSED, 'Only closed tasks can be reopened')
    if previous in CLOSED:
        require(status == '待复核' and reopen_ref and reopen_ref.strip(), 'Reopen to 待复核 with --reopen-ref')
        metadata['reopen_count'] = metadata.get('reopen_count', 0) + 1
        if child:
            metadata['reopened_approval'] = metadata.get('approved_revisions')
        for field in ('accepted_at', 'closed_at', 'review_result'):
            metadata.pop(field, None)
        metadata['completed_at'] = None
    if status in REVIEWED:
        require(previous in {DELIVERED, '已交付待笔记复核', '笔记待修改'}, 'Record delivery before acceptance')
        require(metadata['conclusion']['state'] != 'pending', 'Record the delivery conclusion first')
        if parent:
            from task_phases import inspect_plan
            inspect_plan(task_root, metadata, closing=True)
        if child:
            require(status != '已交付无需验收', 'Linked T children require human acceptance')
            from long_task import require_parent_acceptance
            review = require_parent_acceptance(task_root, task_id, status)
        else:
            from task_closure import review_card
            review = review_card(directory, status)
        metadata['review_result'] = review
        if not metadata.get('accepted_at'):
            metadata['accepted_at'] = completed_at or stamp
    elif previous in REVIEWED - CLOSED and status not in {'已取消', '待复核'}:
        raise ValueError('Return changed business scope to 待复核 first')
    if previous in REVIEWED - CLOSED and status == '待复核':
        metadata.pop('accepted_at', None)
        metadata.pop('review_result', None)
        metadata['reopen_count'] = metadata.get('reopen_count', 0) + 1
        if child:
            metadata['reopened_approval'] = metadata.get('approved_revisions')
    if status == DELIVERED:
        require(previous in {'执行中', DELIVERED}, 'Delivery requires an executing task')
        if previous != DELIVERED:
            metadata['delivery_revision'] = metadata.get('delivery_revision', 0) + 1
            metadata['completed_at'] = None
        if not metadata.get('delivered_at'):
            metadata['delivered_at'] = stamp
    if status in CLOSED:
        metadata['closed_at'] = completed_at or stamp
        metadata['completed_at'] = None if status == '已取消' else metadata['closed_at']
    else:
        metadata['completed_at'] = None
    dates = [parse_datetime(metadata[field], field) for field in
             ('created_at', 'delivered_at', 'accepted_at', 'closed_at') if metadata.get(field)]
    require(dates == sorted(dates), 'Task timestamps must follow creation, delivery, acceptance and closure order')
    require(usage is None or (child and status in CLOSED), 'Settle usage only on child closure')
    if child or (parent and status not in REVIEWED):
        from task_phases import check_transition
        check_transition(task_root, metadata, status, usage)
    history = metadata.setdefault('status_history', [])
    history.append({'from': previous, 'to': status, 'at': stamp, 'reopen_ref': reopen_ref,
                    'review': metadata.get('review_result')})
    expected = _set_status_fields(metadata, status)
    write_metadata(directory / 'contract.md', metadata)
    return {'ok': True, 'task_id': task_id, 'status': status,
            'completed_at': metadata['completed_at'], 'expected_title': expected,
            'title_sync': metadata['thread']['title_sync']['status']}


@serialized_mutation
def set_title_phrase(task_root, task_id, phrase):
    directory = _task_directory(task_root, task_id)
    metadata = load_card(directory, task_id)
    require(metadata['_metadata_kind'] == 'structured',
            'Legacy task cards are read-only; add structured metadata before changing title phrase')
    phrase = phrase.strip()
    validate_title_phrase(phrase)
    if metadata['thread'].get('title_phrase') != phrase:
        metadata['thread']['title_phrase'] = phrase
        expected = _set_status_fields(metadata, metadata['status'])
        write_metadata(directory / 'contract.md', metadata)
    else:
        expected = title_for(metadata)
    return {'ok': True, 'task_id': task_id, 'title_phrase': phrase,
            'expected_title': expected,
            'title_sync': metadata['thread']['title_sync']['status']}


def bind_thread(task_root, task_id, thread_id, project_id, observed_title):
    from task_preflight import check_new_task
    directory = _task_directory(task_root, task_id)
    path = directory / 'contract.md'
    with task_mutation_lock(task_root):
        check_new_task(task_root, task_id, observed_title)
        metadata = load_structured_metadata(path, task_id)
        thread = metadata['thread']
        require(thread['project_id'] == project_id and project_id, 'Observed project does not match the card')
        require(thread_id.strip() and thread_id == thread_id.strip() and thread_id != thread['source_thread_id'],
                'Use a distinct dedicated thread without surrounding whitespace')
        require(thread['task_thread_id'] in (None, thread_id), 'Task already has a different bound thread')
        require_unique_thread(task_root, task_id, project_id, thread_id)
        thread['task_thread_id'] = thread_id
        thread['title_sync'].update(status='synced', expected_title=observed_title, observed_title=observed_title,
                                    checked_at=now_text(), error=None)
        write_metadata(path, metadata)
    return {'ok': True, 'task_id': task_id, 'thread_id': thread_id, 'project_id': project_id, 'title': observed_title}


@serialized_mutation
def check_title(task_root, task_id, observed_title, checked_at=None):
    directory = _task_directory(task_root, task_id)
    metadata = load_card(directory, task_id)
    require(metadata['_metadata_kind'] == 'structured',
            'Legacy task cards do not define title synchronization')
    require(metadata['thread']['task_thread_id'] is not None,
            'Task has no bound thread')
    expected = title_for(metadata)
    sync = metadata['thread']['title_sync']
    sync['expected_title'] = expected
    sync['observed_title'] = observed_title
    sync['checked_at'] = checked_at or now_text()
    if observed_title == expected:
        sync['status'] = 'synced'
        sync['error'] = None
        ok = True
    else:
        sync['status'] = 'failed'
        sync['error'] = 'Observed title does not match the task card'
        ok = False
    write_metadata(directory / 'contract.md', metadata)
    return {'ok': ok, 'task_id': task_id, 'expected_title': expected,
            'observed_title': observed_title, 'title_sync': sync['status'],
            'error': sync['error']}


@serialized_mutation
def mark_thread_unavailable(task_root, task_id, reason, checked_at=None):
    require(isinstance(reason, str) and reason.strip(), 'Thread unavailability needs a reason')
    directory = _task_directory(task_root, task_id)
    metadata = load_card(directory, task_id)
    require(metadata['_metadata_kind'] == 'structured',
            'Legacy task cards do not define title synchronization')
    require(metadata['thread']['task_thread_id'] is not None, 'Task has no bound thread')
    sync = metadata['thread']['title_sync']
    sync.update(status='unavailable', expected_title=title_for(metadata),
                observed_title=None, checked_at=checked_at or now_text(), error=reason)
    write_metadata(directory / 'contract.md', metadata)
    return {'ok': True, 'task_id': task_id, 'title_sync': sync['status']}


def _date_value(metadata, field):
    completion = metadata.get('completed_at') if metadata.get('status') in COMPLETED else None
    if field == 'applicable':
        field = 'completed' if completion else 'created'
    if field == 'completed':
        return completion, 'completed_at'
    key = f'{field}_at'
    return metadata.get(key), key


def _as_date(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.astimezone(SHANGHAI).date() if parsed.tzinfo else parsed.date()
    except ValueError:
        return None


def _public_task(metadata):
    return {
        'task_id': metadata['task_id'],
        'task_type': task_type_for(metadata['task_id']) if metadata['_metadata_kind'] == 'structured' else None,
        'parent_task_id': metadata.get('parent_task_id'),
        'phase_id': metadata.get('phase_id'),
        'display_status': display_status(metadata),
        'task_name': metadata['task_name'],
        'category': metadata['category'],
        'created_at': metadata['created_at'],
        'completed_at': metadata['completed_at'],
        'delivered_at': metadata.get('delivered_at'),
        'accepted_at': metadata.get('accepted_at'),
        'closed_at': metadata.get('closed_at'),
        'review_result': metadata.get('review_result'),
        'status': metadata['status'],
        'conclusion': metadata['conclusion'],
        'skill_decision': metadata['skill_decision'],
        'jarvis_design_decision': metadata['jarvis_design_decision'],
        'evidence': metadata['evidence'],
        'metadata_kind': metadata['_metadata_kind'],
        'missing_fields': metadata['_missing_fields'],
        'warnings': metadata['_warnings'],
    }


def summarize(task_root=TASK_ROOT, from_date=None, to_date=None, date_field='created',
              category=None, status=None, task_type=None, parent_task_id=None):
    require(date_field in DATE_FIELDS, 'Invalid date field')
    start = date.fromisoformat(from_date) if from_date else None
    end = date.fromisoformat(to_date) if to_date else None
    require(not start or not end or start <= end, 'Start date must not be after end date')
    root = Path(task_root).resolve()
    require(root.is_dir(), 'Task root does not exist')
    tasks, missing_contracts, invalid_cards, undated = [], [], [], []
    legacy_ids = []
    for directory in sorted((path for path in root.iterdir() if path.is_dir()),
                            key=lambda path: (path.name[:2] != 'T-', path.name)):
        contract = directory / 'contract.md'
        if not contract.is_file():
            missing_contracts.append(directory.name)
            continue
        try:
            metadata = load_card(directory, directory.name)
        except (OSError, ValueError, TypeError) as exc:
            invalid_cards.append({'task_id': directory.name, 'error': str(exc)})
            continue
        if metadata['_metadata_kind'] == 'legacy':
            legacy_ids.append(directory.name)
        dated, basis = _date_value(metadata, date_field)
        selected_date = _as_date(dated)
        if selected_date is None:
            undated.append(directory.name)
            if start or end or date_field not in ('created', 'applicable'):
                continue
        if start and selected_date < start:
            continue
        if end and selected_date > end:
            continue
        if category is not None and metadata.get('category') != category:
            continue
        if status is not None and metadata.get('status') != status:
            continue
        task = _public_task(metadata)
        if task_type is not None and task['task_type'] != task_type:
            continue
        if parent_task_id is not None and task['parent_task_id'] != parent_task_id:
            continue
        task['date_value'] = dated
        task['date_basis'] = basis
        tasks.append(task)
    status_counts = Counter(task['status'] or '未知' for task in tasks)
    category_counts = Counter(task['category'] or '未知' for task in tasks)
    return {
        'ok': True,
        'read_only': True,
        'task_root': str(root),
        'filters': {
            'from': from_date,
            'to': to_date,
            'date_field': date_field,
            'category': category,
            'status': status,
            'task_type': task_type,
            'parent_task_id': parent_task_id,
        },
        'task_count': len(tasks),
        'top_level_count': sum(not task['parent_task_id'] for task in tasks),
        'child_count': sum(bool(task['parent_task_id']) for task in tasks),
        'structured_count': sum(task['metadata_kind'] == 'structured' for task in tasks),
        'legacy_count': sum(task['metadata_kind'] == 'legacy' for task in tasks),
        'by_status': dict(sorted(status_counts.items())),
        'by_category': dict(sorted(category_counts.items())),
        'tasks': tasks,
        'undated_task_ids': undated,
        'legacy_directories': legacy_ids,
        'missing_contracts': missing_contracts,
        'invalid_cards': invalid_cards,
        'date_note': 'Only explicit metadata dates are used; file modification time and thread titles are ignored.',
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task-root', type=Path, default=TASK_ROOT,
                        help='Override the task directory for tests or controlled inspection')
    commands = parser.add_subparsers(dest='command', required=True)
    allocate = commands.add_parser('allocate')
    allocate.add_argument('--month', help='T only: YYMM; defaults to the current Asia/Shanghai month')
    allocate.add_argument('--year', help='S/L only: YYYY; defaults to the current Asia/Shanghai year')
    allocate.add_argument('--type', choices=TASK_PREFIXES, default='execution')
    allocate.add_argument('--type-source', help='Reference to the explicit user initiation for S/L')
    show = commands.add_parser('show')
    show.add_argument('task_id')
    title = commands.add_parser('title')
    title.add_argument('task_id')
    change = commands.add_parser('set-status')
    change.add_argument('task_id')
    change.add_argument('status', choices=STATUSES)
    change.add_argument('--reopen-ref')
    change.add_argument('--usage', type=json.loads, help='Cumulative child usage by budget dimension')
    completion = change.add_mutually_exclusive_group()
    completion.add_argument('--completed-at')
    completion.add_argument('--clear-completed-at', action='store_true')
    phrase = commands.add_parser('set-title-phrase')
    phrase.add_argument('task_id')
    phrase.add_argument('--phrase', required=True)
    approval = commands.add_parser('record-approved-revisions')
    approval.add_argument('task_id')
    approval.add_argument('--contract-revision', type=int, required=True)
    approval.add_argument('--plan-revision', type=int, required=True)
    approval.add_argument('--approval-ref', required=True)
    check = commands.add_parser('check-title')
    check.add_argument('task_id')
    check.add_argument('--observed-title', required=True)
    bind = commands.add_parser('bind-thread')
    bind.add_argument('task_id')
    bind.add_argument('--thread-id', required=True)
    bind.add_argument('--project-id', required=True)
    bind.add_argument('--observed-title', required=True)
    unavailable = commands.add_parser('mark-thread-unavailable')
    unavailable.add_argument('task_id')
    unavailable.add_argument('--reason', required=True)
    summary = commands.add_parser('summary')
    summary.add_argument('--from', dest='from_date')
    summary.add_argument('--to', dest='to_date')
    summary.add_argument('--date-field', choices=DATE_FIELDS,
                         default='created')
    summary.add_argument('--category')
    summary.add_argument('--status', choices=STATUSES)
    summary.add_argument('--type', choices=TASK_PREFIXES)
    summary.add_argument('--parent-task-id')
    args = parser.parse_args(argv)
    try:
        if args.command == 'allocate':
            from task_preflight import check_governance
            governance = check_governance(ROOT)
            require(args.type == 'execution' or governance['long_task_allocation_enabled'],
                    'New S/L allocation is disabled; existing cards remain readable')
            result = allocate_task_id(args.task_root, args.month, args.type, args.type_source, year=args.year)
        elif args.command == 'show':
            directory = _task_directory(args.task_root, args.task_id)
            result = load_card(directory, args.task_id)
        elif args.command == 'title':
            directory = _task_directory(args.task_root, args.task_id)
            metadata = load_card(directory, args.task_id)
            require(metadata['_metadata_kind'] == 'structured',
                    'Legacy task cards do not define a synchronized thread title')
            result = {'ok': True, 'task_id': args.task_id,
                      'title': title_for(metadata)}
        elif args.command == 'set-status':
            result = set_status(args.task_root, args.task_id, args.status,
                                args.completed_at, args.clear_completed_at, reopen_ref=args.reopen_ref, usage=args.usage)
        elif args.command == 'set-title-phrase':
            result = set_title_phrase(args.task_root, args.task_id, args.phrase)
        elif args.command == 'record-approved-revisions':
            result = record_approved_revisions(args.task_root, args.task_id, args.contract_revision,
                                               args.plan_revision, args.approval_ref)
        elif args.command == 'check-title':
            result = check_title(args.task_root, args.task_id, args.observed_title)
        elif args.command == 'bind-thread':
            result = bind_thread(args.task_root, args.task_id, args.thread_id, args.project_id, args.observed_title)
        elif args.command == 'mark-thread-unavailable':
            result = mark_thread_unavailable(args.task_root, args.task_id, args.reason)
        else:
            result = summarize(args.task_root, args.from_date, args.to_date,
                               args.date_field, args.category, args.status, args.type, args.parent_task_id)
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=True))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 3 if result.get('ok') is False else 0


if __name__ == '__main__':
    raise SystemExit(main())
