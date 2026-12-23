"""Check a local parent plan against its child cards under the task writer lock."""
from collections import Counter
import json
from pathlib import Path
import re

from task_metadata import CLOSED, TASK_ID_PATTERN, _task_directory, check_in_flight, linked_parent, load_structured_metadata, require


def amounts(values, label):
    require(isinstance(values, dict) and all(key.strip() and type(value) is int and value >= 0
                                           for key, value in values.items()), f'Invalid or unknown {label}')
    return values


def check_limit(limits, total, label):
    for key, value in total.items():
        require(key in limits and value <= limits[key], f'{label} budget exceeded or undefined: {key}')


def inspect_plan(root, parent, child=None, closing=False, cancelling=False):
    parent_id = parent['task_id']
    path = _task_directory(root, parent_id) / 'phase-plan.json'
    require(path.resolve() == path, 'Redirected phase plan')
    cards = {}
    for folder in Path(root).resolve().glob('T-*'):
        card_path = folder / 'contract.md'
        if not TASK_ID_PATTERN.fullmatch(folder.name) or not card_path.is_file():
            continue
        require(card_path.resolve() == card_path, 'Redirected child card')
        if 'parent_task_id' in card_path.read_text(encoding='utf-8'):
            card = load_structured_metadata(card_path, folder.name)
            if card.get('parent_task_id') == parent_id:
                cards[folder.name] = card
    if child:
        cards[child['task_id']] = child
    # Only a continuous parent with no linked work can dispense with the ledger.
    if parent.get('parent_mode') == 'continuous' and not cards and not path.exists():
        return {}
    require(path.is_file(), f'{parent_id} needs phase-plan.json')
    plan = json.loads(path.read_text(encoding='utf-8'))
    require(isinstance(plan, dict) and plan.get('parent_task_id') == parent_id and plan.get('schema_version') == 1
            and all(type(plan.get(key)) is int and plan[key] > 0 for key in ('contract_revision', 'plan_revision')),
            'Invalid parent phase plan identity or revision')
    phases = plan.get('phases')
    require(isinstance(phases, list) and phases, 'Missing phases')
    complete, seen, assigned = set(), set(), set()
    child_limits = {}
    total = Counter()
    for phase in phases:
        require(isinstance(phase, dict), 'Invalid phase')
        phase_id = phase.get('phase_id')
        require(isinstance(phase_id, str) and re.fullmatch(r'P\d{2,}', phase_id) and phase_id not in seen,
                'Invalid or duplicate phase')
        deps = phase.get('depends_on')
        require(isinstance(deps, list) and all(isinstance(dep, str) and dep in seen for dep in deps),
                f'{phase_id} needs earlier, existing dependencies')
        seen.add(phase_id)
        members = phase.get('children')
        require(isinstance(members, list) and all(isinstance(item, str) and item in cards for item in members),
                f'{phase_id} has a missing or unrelated child')
        budget = phase.get('budget')
        require(isinstance(budget, dict), f'{phase_id} needs a budget')
        limits = amounts(budget.get('limits'), 'limits')
        subtotal = Counter(amounts(budget.get('used'), 'parent usage'))
        require(set(subtotal) == set(limits), f'{phase_id} needs explicit usage per dimension')
        reserved = budget.get('reserved')
        require(isinstance(reserved, dict) and set(reserved) <= set(members), 'Orphan reservation')
        ready = set(deps) <= complete
        done = ready and (phase.get('state') == 'accepted' or
                          (cancelling and phase.get('state') == 'cancelled' and phase.get('decision_ref')))
        for task_id in members:
            card = cards[task_id]
            require(task_id not in assigned and card['phase_id'] == phase_id, f'{task_id} phase mismatch')
            assigned.add(task_id)
            settled = card['status'] in CLOSED
            if not settled:
                done = False
                require(not closing, f'Unfinished child: {task_id}')
            review = card.get('review_result') or {}
            if settled and card['status'] != '已取消' and (closing or done):
                from long_task import require_parent_acceptance
                current = require_parent_acceptance(root, task_id, '已验收')
                require(not review or current == review, f'Changed receipt decision: {task_id}')
                review = current
            partial = review.get('partial')
            if partial and partial['blocking']:
                resolutions = phase.get('resolutions', {})
                resolution = resolutions.get(task_id) if isinstance(resolutions, dict) else None
                if not (isinstance(resolution, dict) and resolution.get('receipt') == review['receipt']
                        and isinstance(resolution.get('ref'), str) and resolution['ref'].strip()):
                    done = False
            allocation = amounts(reserved.get(task_id, {}), f'{task_id} allocation')
            require(set(allocation) == set(limits), f'{task_id} needs a reservation per dimension')
            usage = amounts(card.get('budget_usage', {}), f'{task_id} usage')
            require(not settled or set(usage) == set(limits), f'{task_id} needs settlement')
            check_limit(allocation, usage, task_id)
            subtotal.update(usage if settled else allocation)
            if closing or (child and task_id != child['task_id']):
                check_in_flight(Path(root).resolve() / task_id)
            if child and task_id == child['task_id'] and not settled:
                child_limits = allocation
                require(ready, f'{phase_id} has unmet dependencies')
                require(phase.get('state') in ('ready', 'active'), f'{phase_id} is not open')
            elif child and child['status'] not in CLOSED:
                require(card['status'] != '执行中', f'Another child is running: {task_id}')
        check_limit(limits, subtotal, phase_id)
        total.update(subtotal)
        if done:
            complete.add(phase_id)
    require(assigned == set(cards), f'Unassigned child or missing phase: {sorted(set(cards) - assigned)}')
    if 'limits' in plan:
        check_limit(amounts(plan['limits'], 'parent limits'), total, parent_id)
    if closing:
        require(complete == seen, 'Unaccepted phase or blocking partial work')
    return child_limits


def check_dispatch(root, child):
    parent = linked_parent(root, child)
    require(parent['status'] == '执行中', 'Parent is not executing')
    from research_task import check_dispatch as check_research_dispatch
    check_research_dispatch(root, parent, child)
    return inspect_plan(root, parent, child)


def check_transition(root, card, status, usage):
    if not card.get('parent_task_id'):
        if status == '执行中':
            require(card['thread']['task_thread_id'], 'Bind the parent chat first')
            from research_task import check_parent
            research = check_parent(root, card)
            require(research is None or research['charter'], 'Confirm the research charter first')
        if status in CLOSED:
            inspect_plan(root, card, closing=True, cancelling=status == '已取消')
        return
    if card['status'] in CLOSED and status == '待复核':
        parent = linked_parent(root, card)
        require(parent['status'] not in CLOSED, 'Reopen the parent before its child')
        inspect_plan(root, parent, dict(card, status=status))
    if status == '执行中':
        require(card['thread']['task_thread_id'] and card.get('approved_revisions') and
                card.get('approved_revisions') != card.get('reopened_approval'), 'Bind and approve the child first')
        check_dispatch(root, card)
    elif status in CLOSED:
        parent = linked_parent(root, card)
        previous = card.get('budget_usage', {})
        if usage is None and previous:
            raise ValueError('Fresh settlement is required after reopening')
        if usage is not None:
            amounts(usage, 'child usage')
            require(all(usage.get(key, -1) >= value for key, value in previous.items()), 'Cannot reset usage')
            card['budget_usage'] = usage
        inspect_plan(root, parent, dict(card, status=status))
