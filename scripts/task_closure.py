"""Read-only validation of task-local closure evidence and separate review states."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from resolve_environment import relative_to
import task_metadata


ROOT = Path(__file__).resolve().parents[1]
LAYERS = ('summary', 'wiki', 'archive')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked_file(directory, entry, *, closure_only=False, archived_copy=None):
    require(isinstance(entry, dict), 'File reference must be an object')
    name, digest = entry.get('file'), entry.get('sha256')
    require(isinstance(name, str) and name, 'Missing evidence file')
    path = relative_to(directory, name, 'closure evidence')
    if closure_only:
        require(path.is_relative_to((directory / 'closure').resolve()), 'Candidate must stay in closure/')
    require(path.is_file() and path.stat().st_size > 0, f'Missing or empty evidence: {name}')
    require(isinstance(digest, str) and re.fullmatch(r'[a-f0-9]{64}', digest), 'Invalid SHA-256')
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        require(archived_copy is not None, f'Evidence changed: {name}')
        archived_copy = Path(archived_copy)
        require(archived_copy.is_file() and not archived_copy.is_symlink(),
                f'Missing archived delivery evidence: {name}')
        require(hashlib.sha256(archived_copy.read_bytes()).hexdigest() == digest,
                f'Archived delivery evidence changed: {name}')
    return path


def _allowed_contract_update(archived, current):
    old = archived.decode('utf-8')
    new = current.decode('utf-8')
    old_match = task_metadata.METADATA_PATTERN.search(old)
    new_match = task_metadata.METADATA_PATTERN.search(new)
    require(old_match is not None and new_match is not None,
            'Delivery contract metadata is missing')
    old_meta = json.loads(old_match.group('body'))
    new_meta = json.loads(new_match.group('body'))
    for metadata in (old_meta, new_meta):
        for key in ('status', 'completed_at', 'conclusion'):
            metadata.pop(key, None)
        metadata['thread']['title_sync'] = None
    require(old_meta == new_meta, 'Delivery contract scope changed')
    def stable_body(value, match):
        value = value[:match.start()] + '<task-metadata>' + value[match.end():]
        value = value.replace('\r\n', '\n')
        return re.sub(r'(?m)^- 状态：[^\r\n]*$', '- 状态：<review-state>', value)
    old_body = stable_body(old, old_match)
    new_body = stable_body(new, new_match)
    require(new_body == old_body or new_body.startswith(
        old_body.rstrip('\r\n') + '\n\n## 人工复核与清理续作'),
        'Delivery contract body changed outside review closeout')


def _allowed_review_update(archived, current):
    old = json.loads(archived.decode('utf-8'))
    new = json.loads(current.decode('utf-8'))
    require(isinstance(old.get('events'), list) and isinstance(new.get('events'), list),
            'Review event list is invalid')
    old_events = old.pop('events')
    new_events = new.pop('events')
    require(old == new and new_events[:len(old_events)] == old_events,
            'Review definition or previous events changed')


def validate(directory, manifest, *, archived_root=None):
    require(isinstance(manifest, dict) and type(manifest.get('schema_version')) is int
            and manifest['schema_version'] == 1, 'Unsupported closure manifest')
    require(manifest.get('template_only', False) is False, 'Instantiate the manifest before validation')
    require(manifest.get('task_id') == directory.name, 'Task ID mismatch')
    require(isinstance(manifest.get('contract'), dict)
            and manifest['contract'].get('file') == 'contract.md', 'Pin the current contract.md')
    archived_root = Path(archived_root) if archived_root is not None else None
    checked_file(directory, manifest.get('contract'), archived_copy=(
        archived_root / 'task/contract.md' if archived_root is not None else None
    ))
    if archived_root is not None:
        archived = archived_root / 'task/contract.md'
        current = directory / 'contract.md'
        if archived.is_file() and current.read_bytes() != archived.read_bytes():
            _allowed_contract_update(archived.read_bytes(), current.read_bytes())
    closeout = manifest.get('closeout')
    closeout_verified = []
    if closeout is not None:
        require(isinstance(closeout, dict)
                and set(closeout) == {'review', 'materials', 'receipt'},
                'closeout must reference review, materials and receipt')
        for label in ('review', 'materials', 'receipt'):
            path = checked_file(directory, closeout[label], archived_copy=(
                archived_root / 'task/review.json'
                if archived_root is not None and label == 'review' else None
            ))
            if archived_root is not None and label == 'review':
                archived = archived_root / 'task/review.json'
                if archived.is_file() and path.read_bytes() != archived.read_bytes():
                    _allowed_review_update(archived.read_bytes(), path.read_bytes())
            closeout_verified.append(path.relative_to(directory).as_posix())
    business = manifest.get('business', {})
    notes = manifest.get('notes', {})
    require(isinstance(business, dict) and isinstance(notes, dict), 'Reviews must be objects')
    acceptance = business.get('status')
    require(acceptance in ('pending', 'accepted', 'not_required', 'returned'), 'Invalid business status')
    review = notes.get('status')
    require(review in ('pending', 'approved', 'skipped', 'returned'), 'Invalid note status')
    # Review evidence records a human decision; hashes alone cannot authenticate that decision.
    for label, record, pending in [('business', business, ('pending',)),
                                   ('notes', notes, ('pending',))]:
        if record['status'] not in pending:
            checked_file(directory, record.get('decision'))
            require(isinstance(record.get('basis'), str) and record['basis'].strip(),
                    f'{label} decision needs a specific approval or exception basis')
    if review != 'skipped':
        sources = manifest.get('sources')
        require(isinstance(sources, list) and sources, 'Record source evidence and coverage')
        for source in sources:
            checked_file(directory, source)
        coverage = manifest.get('coverage')
        require(isinstance(coverage, str) and coverage.strip(), 'Record source coverage and omissions')
        layers = manifest.get('layers')
        require(isinstance(layers, dict) and set(layers) == set(LAYERS), 'All three layers need a disposition')
        candidates = set()
        for layer in LAYERS:
            entry = layers[layer]
            require(isinstance(entry, dict), f'Invalid {layer} disposition')
            disposition = entry.get('disposition')
            if disposition == 'candidate':
                path = checked_file(directory, entry, closure_only=True)
                require(path not in candidates, 'Each layer needs its own candidate or an explicit omission')
                candidates.add(path)
            elif disposition == 'no_candidate' and layer == 'wiki':
                require(isinstance(entry.get('reason'), str) and entry['reason'].strip(),
                        'Explain why wiki has no new knowledge')
            elif disposition == 'excluded':
                require(isinstance(entry.get('reason'), str) and entry['reason'].strip(),
                        'Explain the layer exclusion')
                checked_file(directory, entry.get('decision'))
            else:
                raise ValueError(f'Invalid {layer} disposition')
        checked_file(directory, manifest.get('risk_review'), closure_only=True)
    if acceptance == 'returned' or review == 'returned':
        status = '执行中'
    elif acceptance == 'pending':
        status = '已交付待验收'
    elif review == 'pending':
        status = '已交付待笔记复核'
    elif acceptance == 'accepted':
        status = '已验收'
    else:
        status = '已交付无需验收'
    return {'ok': True, 'task_id': directory.name, 'status': status,
            'business_status': acceptance, 'note_status': review,
            'closeout_verified': closeout_verified,
            'vault_write_authorized': False, 'semantic_review_verified': False,
            'limitations': ['Hashes check file integrity, not truth or human approval authenticity.',
                            'No vault write, chat deletion, or business acceptance is performed.']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task_id')
    args = parser.parse_args(argv)
    try:
        require(re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,79}', args.task_id), 'Invalid task ID')
        task_root = ROOT / '.local/tasks'
        require(task_root.resolve() == task_root, 'Task root must not be redirected')
        directory = relative_to(task_root, args.task_id, 'task ID')
        require(directory == task_root / args.task_id and directory.is_dir(), 'Use an existing task directory')
        path = relative_to(directory, 'closure/manifest.json', 'closure manifest')
        manifest = json.loads(path.read_text(encoding='utf-8'))
        result = validate(directory, manifest)
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=True))
        return 2
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
