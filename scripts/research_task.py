"""Maintain an S-only research journal and derive its recoverable research context."""

import argparse
import json
import os
from pathlib import Path
from uuid import uuid4

from task_metadata import (CLOSED, TASK_ROOT, TASK_ID_PATTERN, _task_directory,
                           load_structured_metadata, require, serialized_mutation)


FILE = 'research-journal.json'
KNOWLEDGE = ('verified', 'limited', 'hypothesis', 'disputed', 'refuted', 'unexplored', 'recheck')
DRIFT_TRIGGERS = ('adjacent', 'dispatch', 'review', 'resume', 'agenda_shift')
FIELDS = {
    'charter': 'theme scope vision adjacent excluded methods moc constraints affected',
    'route': 'issue level reason title',
    'decide': 'issue decision title reason',
    'agenda': 'issue state next_step relation',
    'drift': 'trigger decision reason issue',
    'activity': 'state',
    'experiment': 'issue child phase',
    'knowledge': 'issue claim_id state claim evidence conditions strength checked_on moc',
    'review': 'issue learned corrected evidence_limits alignment reuse next_step',
}


def text(data, key):
    value = data.get(key)
    require(isinstance(value, str) and value.strip(), f'Missing {key}')
    return value.strip()


def journal_path(root, task_id):
    path = _task_directory(root, task_id) / FILE
    require(path.resolve() == path, 'Redirected research journal')
    return path


def project(journal, task_id):
    require(TASK_ID_PATTERN.fullmatch(task_id) and task_id.startswith('S-'), 'Expected an S task ID')
    require(isinstance(journal, dict) and type(journal.get('schema_version')) is int
            and journal['schema_version'] == 1 and journal.get('task_id') == task_id
            and isinstance(journal.get('events'), list), 'Invalid research journal identity')
    state = dict(task_id=task_id, revision=0, charter=None, charter_revision=0, agenda={},
                 routing={}, drift=None, issue_drift={}, activity='forming', experiments={}, knowledge={}, reviews=[])
    for event in journal['events']:
        apply_event(state, event)
        state['revision'] += 1
    return state


def direction_ready(state, issue):
    # Unscoped checkpoints are historical. Only an unresolved review is pending.
    global_check = state['drift']
    local = state['issue_drift'].get(issue)
    return ((not global_check or global_check['decision'] != 'review')
            and (not local or local['decision'] in ('clear', 'refocus')))


def admitted(state, event):
    issue = text(event, 'issue')
    require(issue in state['agenda'], 'Issue is not admitted to the research agenda')
    require(direction_ready(state, issue), 'Resolve direction check for this issue')
    require(state['agenda'][issue]['charter_revision'] == state['charter_revision'],
            'Recheck issue against the current charter')
    return issue


def apply_event(state, event):
    require(isinstance(event, dict), 'Invalid research event')
    kind, ref = text(event, 'kind'), text(event, 'ref')
    require(kind in FIELDS and set(event) <= {'kind', 'ref', *FIELDS[kind].split()}, 'Invalid research event fields')
    if kind == 'charter':
        require(not state['charter'] or state['charter']['approval_ref'] != ref,
                'A new charter needs a new approval reference')
        charter = {'theme': text(event, 'theme')}
        charter['scope'] = text(event, 'scope') if 'scope' in event else charter['theme']
        for key in ('vision', 'adjacent', 'excluded', 'methods', 'moc', 'constraints'):
            if key in event:
                charter[key] = text(event, key)
        if 'affected' in event:
            affected = event['affected']
            require(state['charter'] and charter['theme'] == state['charter']['theme']
                    and isinstance(affected, list) and set(affected) <= state['agenda'].keys(), 'Invalid affected issues')
            charter = {**state['charter'], **charter}
            if 'scope' not in event:
                charter['scope'] = state['charter']['scope']
            for key, item in state['agenda'].items():
                if key not in affected and item['charter_revision'] == state['charter_revision']:
                    item['charter_revision'] += 1
            for item in state['experiments'].values():
                if item['issue'] not in affected and item['charter_revision'] == state['charter_revision']:
                    item['charter_revision'] += 1
        else:
            state['drift'] = None
        state['charter'] = dict(charter, approval_ref=ref)
        state['charter_revision'] += 1
    elif kind == 'route':
        issue, level, reason = (text(event, key) for key in ('issue', 'level', 'reason'))
        require(level in ('A', 'B', 'C', 'D'), 'Use routing level A-D')
        require(issue not in state['routing'], 'Issue already routed')
        require(level in ('C', 'D') or state['charter'], 'Confirm the charter before admitting issues')
        direct = level in ('A', 'B')
        if not direct:
            require(reason in ('unclear_link', 'independent_goal', 'outside_scope') and 'title' not in event,
                    'Unconfirmed routes keep only a reason code and pointers')
        state['routing'][issue] = dict(level=level, decision='admit' if direct else 'pending', ref=ref)
        if direct:
            state['agenda'][issue] = dict(title=text(event, 'title'), relation=reason, state='open', ref=ref,
                                          charter_revision=state['charter_revision'])
    elif kind == 'decide':
        issue, decision = text(event, 'issue'), text(event, 'decision')
        route = state['routing'].get(issue)
        require(route and route['decision'] == 'pending', 'No pending issue to resolve')
        require(decision in ('admit', 'temporary', 'other', 'mistaken'), 'Unknown routing decision')
        if decision == 'admit':
            require(state['charter'], 'Confirm the charter before admitting issues')
            state['agenda'][issue] = dict(title=text(event, 'title'), relation=text(event, 'reason'),
                                          state='open', ref=ref, charter_revision=state['charter_revision'])
        else:
            require(not {'title', 'reason'} & event.keys(), 'Do not record the non-research question body')
        route.update(decision=decision, decision_ref=ref)
    elif kind == 'agenda':
        issue = text(event, 'issue')
        require(issue in state['agenda'], 'Issue is not admitted to the research agenda')
        require(issue not in state['issue_drift'] or direction_ready(state, issue),
                'Resolve direction check for this issue')
        item = state['agenda'][issue]
        status = text(event, 'state')
        require(status in ('open', 'prioritized', 'parked', 'resolved'), 'Unknown agenda state')
        if 'relation' in event or (status in ('open', 'prioritized') and
                                    item['charter_revision'] != state['charter_revision']):
            item.update(relation=text(event, 'relation'), charter_revision=state['charter_revision'])
        item.update(state=status, next_step=text(event, 'next_step'), update_ref=ref)
    elif kind == 'drift':
        trigger, decision = text(event, 'trigger'), text(event, 'decision')
        require(state['charter'] and trigger in DRIFT_TRIGGERS, 'Invalid drift checkpoint')
        require(decision in ('clear', 'review', 'refocus', 'temporary', 'split'), 'Unknown drift decision')
        issue = text(event, 'issue') if 'issue' in event else None
        require(issue is None or issue in state['agenda'], 'Unknown drift issue')
        previous = state['issue_drift'].get(issue) if issue else state['drift']
        if previous and previous['decision'] == 'review':
            require(decision != 'clear' and (decision == 'review' or ref != previous['ref']),
                    'Pending drift needs a separate human disposition or an approved new charter')
        check = dict(trigger=trigger, decision=decision, rationale=text(event, 'reason'), ref=ref)
        if issue:
            state['issue_drift'][issue] = check
        else:
            state['drift'] = check
    elif kind == 'activity':
        activity = text(event, 'state')
        require(activity in ('forming', 'exploring', 'review', 'tracking', 'dormant'), 'Unknown research activity')
        state['activity'] = activity
    elif kind == 'experiment':
        issue = admitted(state, event)
        require(state['agenda'][issue]['state'] in ('open', 'prioritized'), 'Issue is not active')
        require(state['activity'] != 'dormant', 'Research is dormant')
        child = text(event, 'child')
        require(TASK_ID_PATTERN.fullmatch(child) and child.startswith('T-'), 'Invalid experiment task ID')
        state['experiments'][child] = dict(issue=issue, phase=text(event, 'phase'), ref=ref,
                                           charter_revision=state['charter_revision'])
    elif kind == 'knowledge':
        issue = admitted(state, event)
        key, status = text(event, 'claim_id'), text(event, 'state')
        require(status in KNOWLEDGE, 'Unknown knowledge state')
        require(key not in state['knowledge'] or state['knowledge'][key]['issue'] == issue,
                'Claim is already assigned to a different issue')
        state['knowledge'][key] = dict(issue=issue, state=status, claim=text(event, 'claim'),
                                      evidence=text(event, 'evidence'), conditions=text(event, 'conditions'),
                                      strength=text(event, 'strength'), checked_on=text(event, 'checked_on'),
                                      moc=text(event, 'moc'), ref=ref, publication='candidate_only')
    elif kind == 'review':
        issue = admitted(state, event)
        keys = ('learned', 'corrected', 'evidence_limits', 'alignment', 'reuse', 'next_step')
        state['reviews'].append(dict({key: text(event, key) for key in keys}, issue=issue, ref=ref))
    else:
        raise ValueError(f'Unknown research event: {kind}')


def load(root, task_id):
    path = journal_path(root, task_id)
    journal = json.loads(path.read_text(encoding='utf-8'))
    return project(journal, task_id)


def recovery(state):
    revision = state['charter_revision']
    current = {key: item for key, item in state['agenda'].items()
               if item['charter_revision'] == revision and direction_ready(state, key)}
    return dict(task_id=state['task_id'], revision=state['revision'], activity=state['activity'],
                charter=state['charter'], charter_revision=revision, drift=state['drift'], agenda=current,
                recheck_issues=sorted(state['agenda'].keys() - current.keys()),
                experiment_refs={key: item for key, item in state['experiments'].items()
                                 if item['issue'] in current and item['charter_revision'] == revision})


def check_parent(root, parent):
    task_id = parent['task_id']
    if not task_id.startswith('S-'):
        return None
    path = journal_path(root, task_id)
    allocation = path.with_name('type-source.json')
    require(allocation.resolve() == allocation, 'Redirected research allocation')
    data = json.loads(allocation.read_text(encoding='utf-8')) if allocation.exists() else {}
    require(isinstance(data, dict), 'Invalid research allocation')
    if 'research_policy' in data:
        policy = data['research_policy']
        require(type(policy) is int and policy == 1, 'Unknown research policy')
        require(path.is_file(), 'Initialize the research journal before proceeding')
    return load(root, task_id) if path.exists() else None


def check_dispatch(root, parent, child):
    state = check_parent(root, parent)
    if state is None:
        return  # Legacy S and all L cards keep their existing phase workflow.
    experiment = state['experiments'].get(child['task_id'])
    require(state['activity'] != 'dormant' and (not experiment or direction_ready(state, experiment['issue'])),
            'Research is dormant or needs a direction check')
    require(experiment and experiment['phase'] == child['phase_id'] and experiment['ref'] == child['dispatch_ref']
            and experiment['charter_revision'] == state['charter_revision']
            and state['agenda'][experiment['issue']]['state'] in ('open', 'prioritized'),
            'Research experiment needs a current admitted issue and matching dispatch approval')


@serialized_mutation
def record(root, task_id, thread_id, revision, event):
    path = journal_path(root, task_id)
    contract = path.parent / 'contract.md'
    require(contract.resolve() == contract, 'Redirected research card')
    card = load_structured_metadata(contract, task_id)
    require(card['task_type'] == 'research' and card['status'] not in CLOSED, 'Use an open S task')
    thread = card['thread']
    require(thread_id and thread_id == (thread['task_thread_id'] or thread['source_thread_id']),
            'Use the bound S chat, or its originating chat before binding')
    original = path.read_bytes() if path.exists() else None
    journal = json.loads(original) if original is not None else dict(schema_version=1, task_id=task_id, events=[])
    state = project(journal, task_id)
    require(revision == state['revision'], 'Research revision changed; re-read before recording')
    if event == {'kind': 'init'}:
        require(original is None, 'Research journal already exists')
        if card.get('parent_mode'):
            journal['events'].append(dict(kind='charter', theme=card['task_name'], ref=card['type_source']))
            state = project(journal, task_id)
    else:
        require(original is not None and thread['task_thread_id'], 'Init and bind the S chat before recording')
        if event.get('kind') == 'drift' and event.get('decision') == 'review':
            text(event, 'issue')
        if event.get('kind') == 'agenda':
            require(direction_ready(state, text(event, 'issue')), 'Resolve direction check for this issue')
        # Only persist a routing pointer while ownership is uncertain, never the question body.
        if event.get('kind') == 'route' and event.get('level') in ('C', 'D'):
            event = {key: event[key] for key in ('kind', 'ref', 'issue', 'level', 'reason') if key in event}
            require(event.get('reason') in ('unclear_link', 'independent_goal', 'outside_scope'),
                    'Use a reason code for an unconfirmed issue')
        apply_event(state, event)
        journal['events'].append(event)
        state['revision'] += 1
    temporary = path.with_name(f'.{path.name}.{uuid4().hex}.tmp')
    try:
        with temporary.open('x', encoding='utf-8', newline='\n') as stream:
            json.dump(journal, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        require((path.read_bytes() if path.exists() else None) == original, 'Research journal changed')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task-root', type=Path, default=TASK_ROOT)
    parser.add_argument('task_id')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('status')
    commands.add_parser('recover')
    writer = commands.add_parser('record')
    writer.add_argument('--thread-id', required=True)
    writer.add_argument('--revision', type=int, required=True)
    writer.add_argument('--input', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'record':
            event = json.loads(args.input.read_text(encoding='utf-8-sig'))
            require(isinstance(event, dict), 'Expected one research event object')
            value = record(args.task_root, args.task_id, args.thread_id, args.revision, event)
        else:
            value = load(args.task_root, args.task_id)
            if args.command == 'recover':
                value = recovery(value)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps(dict(ok=False, error=str(exc)), ensure_ascii=False))
        return 2
    print(json.dumps(dict(ok=True, research=value), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
