"""Record a linked T task's receipt and parent decisions; never send chat messages."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from task_metadata import TASK_ROOT, _task_directory, linked_parent, load_structured_metadata, now_text, require, safe_relative_path
from task_metadata import REVISION_FIELDS, require_unique_thread, task_mutation_lock


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local(base, name):
    safe_relative_path(name, 'local path')
    path = base.joinpath(*name.replace('\\', '/').split('/'))
    require(path.resolve() == path and path.is_relative_to(base), 'Redirected path is not allowed')
    return path


def pin(directory, ref):
    require(isinstance(ref, dict) and set(ref) == {'file', 'sha256'}, 'Expected file and sha256')
    path = local(directory, ref['file'])
    require(path.is_file() and sha(path) == ref['sha256'], f"Evidence missing or changed: {ref['file']}")


def text(value):
    return isinstance(value, str) and bool(value.strip())


def partial_scope(value):
    try:
        scope = json.loads(value) if text(value) else value
    except ValueError as exc:
        raise ValueError('Partial disposition must be a JSON object') from exc
    require(isinstance(scope, dict) and all(text(scope.get(field)) for field in
            ('accepted', 'remaining', 'owner', 'destination')) and type(scope.get('blocking')) is bool,
            'Partial disposition needs accepted, remaining, owner, destination and blocking')
    return scope


def context(root, task_id):
    child_dir = _task_directory(root, task_id)
    child = load_structured_metadata(local(child_dir, 'contract.md'), task_id)
    require(child.get('parent_task_id'), 'Expected a linked T child task')
    parent = linked_parent(root, child)
    child_thread = child['thread']['task_thread_id']
    require(child_thread is not None, 'Child dedicated thread not bound')
    require_unique_thread(root, task_id, child['thread']['project_id'], child_thread)
    return child_dir, child, parent


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def save(path, data):
    require(not path.exists(), f'Event already exists: {path.name}')
    temp = path.with_name(f'.{uuid4().hex}.tmp')
    try:
        with temp.open('x', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        require(not path.exists(), f'Event already exists: {path.name}')
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def writer(log):
    log.mkdir(exist_ok=True)
    lock = local(log, 'writer.lock')
    with lock.open('x', encoding='utf-8') as stream:
        stream.write(str(os.getpid()))
    try:
        yield
    finally:
        lock.unlink()


def latest(log):
    return max((int(p.stem) for p in log.glob('*.json') if re.fullmatch(r'[1-9]\d*', p.stem)), default=0)


def validate_receipt(child_dir, child, receipt, *, verify_evidence=True):
    require(isinstance(receipt, dict), 'Receipt must be a JSON object')
    require(receipt.get('child_task_id') == child['task_id'] and all(
        receipt.get(key) == child[key] for key in ('parent_task_id', 'parent_thread_id', 'phase_id')),
        'Receipt is for a different parent, child, thread or phase')
    require(receipt.get('child_thread_id') == child['thread']['task_thread_id'], 'Receipt is from a different child thread')
    require(all(type(receipt.get(key)) is int and receipt[key] >= 1
                for key in ('revision', 'contract_revision', 'plan_revision')), 'Positive integer revisions required')
    require(receipt.get('outcome') in ('delivered', 'partial', 'blocked', 'failed'), 'Invalid outcome')
    require(all(text(receipt.get(key)) for key in ('result', 'budget', 'open_items', 'in_flight')),
            'Record result, budget, open items and in-flight work')
    pins = receipt.get('evidence')
    require(isinstance(pins, list) and (pins or receipt['outcome'] in ('blocked', 'failed')), 'Delivered results need evidence')
    summary = receipt.get('summary')
    require(isinstance(summary, dict) and isinstance(summary.get('file'), str) and
            summary['file'].startswith('closure/'), 'Summary must be in the child closure folder')
    if verify_evidence:
        for ref in pins:
            pin(child_dir, ref)
        pin(child_dir, summary)


def revision_status(approved, receipt):
    if approved is None:
        return 'missing_approval'
    if receipt is None:
        return 'no_receipt'
    if (all(type(receipt.get(key)) is int and receipt[key] == approved[key] for key in REVISION_FIELDS)
            and receipt.get('revision_approval_ref') == approved['approval_ref']):
        return 'current'
    return 'stale'


def require_current(status):
    require(status != 'missing_approval', 'Child has no recorded approved contract and plan revisions')
    require(status == 'current', 'Receipt is stale: use the currently approved contract and plan revisions')


def snapshot(child_dir, child, log, revision=None):
    current = latest(log)
    if revision is None:
        revision = current
    else:
        require(revision > 0, 'Use a positive receipt revision')
    approved = child.get('approved_revisions')
    state = {'revision': revision, 'latest_revision': current, 'approved_revisions': approved}
    if not revision:
        return dict(state, delivery='none', revision_status=revision_status(approved, None))
    file = local(log, f'{revision}.json')
    receipt = read(file)
    require(isinstance(receipt, dict), 'Receipt must be a JSON object')
    status = revision_status(approved, receipt)
    if revision != current and status == 'current':
        status = 'superseded'
    verify_evidence = status == 'current'
    validate_receipt(child_dir, child, receipt, verify_evidence=verify_evidence)
    require(receipt['revision'] == revision, 'Receipt revision does not match its filename')
    digest = sha(file)
    events = {}
    for name in ('sent', 'received', 'decide', 'notes'):
        p = local(log, f'{revision}.{name}.json')
        if p.exists():
            event = read(p)
            require(event['receipt_sha256'] == digest, f'{name} event does not match receipt')
            expected = receipt['child_thread_id'] if name == 'sent' else receipt['parent_thread_id']
            require(event.get('thread_id') == expected and text(event.get('ref')), f'Invalid {name} event binding')
            if name == 'decide' and event.get('decision') == 'accepted_partial':
                require(event.get('disposition'), 'Partial acceptance needs a disposition for remaining work')
            events[name] = event
    notes = events.get('notes')
    while notes and notes['decision'] == 'returned':
        number = notes.get('round', 1) + 1
        path = local(log, f'{revision}.notes-{number}.json')
        if not path.exists():
            break
        notes = read(path)
        require(notes.get('round') == number and notes.get('receipt_sha256') == digest and
                notes.get('thread_id') == receipt['parent_thread_id'] and text(notes.get('ref')),
                'Invalid notes revision binding')
        if verify_evidence and notes['decision'] != 'skipped':
            pin(child_dir, notes.get('candidate'))
        events['notes'] = notes
    delivery = 'received' if 'received' in events else 'sent' if 'sent' in events else 'pending'
    return dict(state, file=str(file), sha256=digest, receipt=receipt, delivery=delivery, events=events,
                revision_status=status, evidence_verified=verify_evidence)


def require_parent_acceptance(root, task_id, status):
    child_dir, child, _ = context(root, task_id)
    state = snapshot(child_dir, child, local(child_dir, 'receipts'))
    if state['revision_status'] != 'no_receipt':
        require_current(state['revision_status'])
    events = state.get('events', {})
    require(child.get('reopened_approval') != child.get('approved_revisions'), 'Reopened child needs new approval')
    require('received' in events and events.get('decide', {}).get('decision') in ('accepted', 'accepted_partial'),
            'Latest receipt needs human acceptance in the parent chat')
    require(state['receipt']['in_flight'] == 'none', 'Resolve in-flight work before closing')
    decision = events['decide']
    notes = events.get('notes', {})
    if status == '笔记待修改':
        require(notes.get('decision') == 'returned', 'Parent must return notes first')
    elif status == '已交付待笔记复核':
        require(not notes, 'Use the latest notes decision')
    else:
        require(notes.get('decision') in ('approved', 'skipped'),
                'Latest receipt needs a human notes decision before closing')
    scope = partial_scope(decision['disposition']) if decision['decision'] == 'accepted_partial' else None
    return {'business': decision['decision'], 'business_ref': decision['ref'], 'partial': scope,
            'notes': notes.get('decision', 'pending'), 'notes_ref': notes.get('ref'), 'receipt': state['sha256']}


def run(root, args):
    child_dir, child, parent = context(root, args.child_id)
    log = local(child_dir, 'receipts')
    if args.command == 'status':
        return snapshot(child_dir, child, log, args.revision)
    with task_mutation_lock(root), writer(log):
        child_dir, child, parent = context(root, args.child_id)
        expected_thread = (child['thread']['task_thread_id'] if args.command in ('submit', 'sent')
                           else parent['thread']['task_thread_id'])
        require(args.thread_id == expected_thread, 'Use the bound chat for this operation')
        if args.command == 'submit':
            receipt = read(args.input)
            validate_receipt(child_dir, child, receipt)
            require_current(revision_status(child.get('approved_revisions'), receipt))
            revision = receipt['revision']
            current = latest(log)
            existing = local(log, f'{revision}.json')
            if revision == current and read(existing) == receipt:
                return snapshot(child_dir, child, log)
            require(revision == current + 1, 'Submit the next receipt revision; never overwrite a receipt')
            require(child['status'] not in {'已验收', '已取消', '已交付无需验收'}, 'Child is closed')
            if current:
                prior = snapshot(child_dir, child, log)
                decision = prior['events'].get('decide', {}).get('decision')
                require(prior['revision_status'] == 'stale' or decision in (None, 'returned'),
                        'Accepted receipt cannot be silently superseded')
            save(existing, receipt)
        else:
            state = snapshot(child_dir, child, log)
            require(state.get('sha256') == args.receipt_sha256, 'Receipt is stale or does not exist')
            require_current(state['revision_status'])
            events = state['events']
            require(text(args.ref), 'An explicit message or readback reference is required')
            event = {'receipt_sha256': state['sha256'], 'thread_id': args.thread_id, 'ref': args.ref}
            if args.command == 'sent':
                require(text(args.approval_ref), 'Sending needs human authorization for this parent chat')
                event['approval_ref'] = args.approval_ref
            elif args.command == 'decide':
                require('received' in events, 'Parent must receive this receipt before deciding')
                if args.decision == 'accepted_partial':
                    event['disposition'] = partial_scope(args.disposition)
                else:
                    require(args.disposition is None, 'Disposition is only for partial acceptance')
                if args.decision != 'returned':
                    require(args.decision != 'accepted' or state['receipt']['open_items'] == 'none',
                            'Use partial acceptance for open items')
                    require(args.decision != 'accepted' or state['receipt']['outcome'] == 'delivered',
                            'Use accepted_partial for an incomplete result')
                    require(state['receipt']['in_flight'] == 'none', 'Resolve in-flight work before accepting')
                event['decision'] = args.decision
            elif args.command == 'notes':
                require(events.get('decide', {}).get('decision') in ('accepted', 'accepted_partial'),
                        'Review notes after business acceptance')
                event['decision'] = args.decision
            prior = events.get(args.command)
            suffix = args.command
            if args.command == 'notes' and prior and prior['decision'] == 'returned' and prior['ref'] != args.ref:
                number = prior.get('round', 1) + 1
                event['round'] = number
                suffix = f'notes-{number}'
                if args.decision != 'skipped':
                    require(text(args.candidate) and args.candidate.startswith('closure/'), 'Pin revised notes in closure/')
                    candidate = local(child_dir, args.candidate)
                    require(candidate.is_file() and candidate.stat().st_size, 'Missing revised notes')
                    event['candidate'] = {'file': args.candidate, 'sha256': sha(candidate)}
                    require(event['candidate']['sha256'] != prior.get('candidate', state['receipt']['summary'])['sha256'],
                            'Return a changed note candidate')
                prior = None
            if prior:
                require(all(prior.get(k) == v for k, v in event.items()), 'Conflicting event; preserve the prior decision')
            else:
                save(local(log, f"{state['revision']}.{suffix}.json"), dict(event, recorded_at=now_text()))
        return snapshot(child_dir, child, log)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task-root', type=Path, default=TASK_ROOT)
    parser.add_argument('child_id')
    commands = parser.add_subparsers(dest='command', required=True)
    status = commands.add_parser('status')
    status.add_argument('--revision', type=int, help='Read a specific historical receipt')
    submit = commands.add_parser('submit')
    submit.add_argument('--thread-id', required=True)
    submit.add_argument('--input', type=Path, required=True)
    for name in ('sent', 'receive', 'decide', 'notes'):
        sub = commands.add_parser(name)
        sub.add_argument('--thread-id', required=True)
        sub.add_argument('--receipt-sha256', required=True)
        sub.add_argument('--ref', required=True)
        if name == 'receive':
            sub.set_defaults(command='received')
        elif name == 'sent':
            sub.add_argument('--approval-ref', required=True)
        elif name == 'decide':
            sub.add_argument('--decision', choices=('accepted', 'accepted_partial', 'returned'), required=True)
            sub.add_argument('--disposition', help='Required disposition of remaining work for accepted_partial')
        else:
            sub.add_argument('--decision', choices=('approved', 'skipped', 'returned'), required=True)
            sub.add_argument('--candidate', help='Revised task-relative note file after a return')
    args = parser.parse_args(argv)
    try:
        result = run(args.task_root, args)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({'ok': True, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
