"""Replay a bound L chat's local learning evidence. No reminders or vault writes."""
import argparse
from collections import Counter
from datetime import date, timedelta
import json
import os
from pathlib import Path
from uuid import uuid4

from task_metadata import (TASK_ROOT, CLOSED, _task_directory, load_structured_metadata,
                           now_text, require, require_unique_thread, serialized_mutation)

FILE = 'learning-journal.json'
LEVELS = ('K1', 'K2', 'K3', 'K4', 'K5')
INTERVALS = (1, 3, 7, 14, 30, 90)
ACTIVITIES = ('forming', 'planning', 'studying', 'assessment', 'consolidating', 'practice',
              'review', 'continuing', 'dormant')


def text(obj, key):
    value = obj.get(key)
    require(isinstance(value, str) and value.strip(), f'Missing {key}')
    return value.strip()


def choice(obj, key, values):
    value = text(obj, key)
    require(value in values, f'Invalid {key}')
    return value


def grade(skill, question, answer, day, threshold):
    score = answer.get('score')
    require(type(score) is int and 0 <= score <= 4, 'Expected score 0..4')
    mode = choice(answer, 'mode', ('independent', 'hinted', 'demonstrated'))
    require(type(answer.get('critical')) is bool, 'Mark critical misconceptions explicitly')
    passed = mode == 'independent' and score >= 3 and not answer['critical']
    level = question['level']
    if not passed:
        skill.update(state='待巩固', streak=0, error=text(answer, 'error'), remedy=text(answer, 'remedy'),
                     needs_variant=question['prompt'], first_pass=None, transfer=False)
    elif level >= skill['target']:
        require(question['prompt'] != skill.get('needs_variant'), 'Use a variant for corrective testing')
        first = skill.get('first_pass') or day.isoformat()
        delayed = ((day - date.fromisoformat(first)).days >= threshold
                   and question['prompt'] not in skill.get('previous_prompts', []))
        transfer = skill.get('transfer', False) or (question['transfer'] and level >= 'K3')
        streak = skill['streak'] + int(skill.get('last_pass') != day.isoformat() or not skill['streak'])
        stable = skill['state'] == '稳定掌握' or (delayed and transfer and streak >= 2)
        state = '稳定掌握' if stable else ('熟练应用' if transfer else '独立掌握')
        skill.setdefault('previous_prompts', []).append(question['prompt'])
        skill.update(state=state, streak=streak, first_pass=first, last_pass=day.isoformat(),
                     transfer=transfer, error=None, remedy=None, needs_variant=None)
    elif skill['state'] in ('未学习', '已接触', '初步理解'):
        skill['state'] = '初步理解' if level >= 'K2' else '已接触'
    if not passed or level >= skill['target'] or not skill.get('due'):
        index = min(max(skill['streak'] - 1, 0), len(INTERVALS) - 1)
        base = date.fromisoformat(skill['first_pass']) if skill.get('first_pass') else day
        next_day = base + timedelta(days=INTERVALS[index])
        if next_day <= day:
            next_day = day + timedelta(days=INTERVALS[index])
        skill['due'] = next_day.isoformat()
    skill.update(last_score=score, last_mode=mode, last_level=level, last_ref=text(answer, 'ref'))
    return dict(score=score, independent=mode == 'independent', passed=passed,
                critical=answer['critical'], feedback=text(answer, 'feedback'), ref=skill['last_ref'])


def finish(state, quiz, day):
    unit = state['units'][quiz['unit']]
    skills = unit['skills']
    pairs = list(zip(quiz['questions'], quiz['answers']))
    points = sum(a['score'] for _, a in pairs if a['independent'])
    demonstrated = {q['skill'] for q, a in pairs if a['passed'] and q['level'] >= skills[q['skill']]['target']}
    missing = sorted(k for k, s in skills.items() if s['core'] and k not in demonstrated)
    application = any(q['level'] >= 'K3' and a['passed'] for q, a in pairs)
    percent = 100 * points / (4 * len(pairs))
    passed = (percent >= state['charter']['pass_percent'] and not missing
              and all(not a['critical'] and (not skills[q['skill']]['core'] or a['passed']) for q, a in pairs)
              and (application or not any(s['target'] >= 'K3' for s in skills.values())))
    result = dict(id=quiz['id'], unit=quiz['unit'], kind=quiz['type'], date=day.isoformat(),
                  percent=round(percent, 2), missing_core=missing, passed=passed)
    state['results'].append(result)
    if quiz['type'] in ('stage', 'weekly', 'practice') or (quiz['type'] == 'delayed' and not missing):
        unit['assessment'] = 'passed' if passed else 'needs_review'
    if any(s['core'] and s['state'] == '待巩固' for s in skills.values()):
        unit['assessment'] = 'needs_review'
    del state['quizzes'][quiz['unit']]


def apply(state, event):
    kind, ref = text(event, 'kind'), text(event, 'ref')
    day = date.fromisoformat(text(event, 'date'))
    require(day.isoformat() >= state['last_date'], 'Events must follow Beijing date order')
    state['last_date'] = day.isoformat()
    if kind == 'charter':
        previous = state['charter']
        require(ref != previous.get('ref'), 'Use a new charter reference')
        theme = text(event, 'theme')
        base = previous if theme == previous.get('theme') else {}
        charter = dict(base, theme=theme, ref=ref)
        for key in ('scope', 'goal', 'baseline', 'moc'):
            if key in event:
                charter[key] = text(event, key)
        charter.setdefault('scope', charter['theme'])
        for key, default in [('pass_percent', 80), ('delay_days', 7)]:
            value = event.get(key, base.get(key, default))
            require(type(value) is int and 1 <= value <= 100, f'Invalid {key}')
            charter[key] = value
        affected = event.get('affected', list(state['units']))
        require(isinstance(affected, list) and set(affected) <= state['units'].keys(), 'Invalid affected units')
        if 'affected' in event:
            require(previous and all(previous.get(k) == charter.get(k) for k in
                    ('theme', 'pass_percent', 'delay_days')) and
                    (not previous.get('moc') or previous['moc'] == charter.get('moc')),
                    'Global changes require full recheck')
        else:
            state.update(activity='planning', direction='clear', routes={})
        state['charter'] = charter
        for key in affected:
            unit = state['units'][key]
            quiz = state['quizzes'].pop(key, None)
            if quiz:
                state['results'].append(dict(unit=key, id=quiz['id'], date=day.isoformat(), superseded=True))
            unit.update(active=False, assessment='recheck', memory={})
        return
    require(state['charter'], 'Confirm the learning charter first')
    if kind == 'direction':
        decision = choice(event, 'decision', ('review', 'refocus', 'clear', 'split', 'temporary'))
        target = state['units'][text(event, 'unit')] if 'unit' in event else state
        if target.get('direction') == 'review':
            require(decision != 'clear', 'Resolve drift explicitly')
            if target is not state and decision != 'review':
                require(ref != target['direction_ref'], 'Need a separate decision reference')
        target['direction'] = decision
        target['direction_ref'] = ref
        return
    if kind == 'activity':
        activity = choice(event, 'state', ACTIVITIES)
        require(activity == 'dormant' or state['direction'] != 'review', 'Resolve drift first')
        state['activity'] = activity
        return
    if kind == 'route':
        issue = text(event, 'issue')
        require(issue not in state['routes'] and issue.isascii() and issue.isalnum(), 'Invalid or duplicate issue ID')
        level = choice(event, 'level', ('A', 'B', 'C', 'D'))
        require(set(event) == {'kind', 'ref', 'issue', 'date', 'level'}, 'Only store routing pointers')
        state['routes'][issue] = 'admit' if level in ('A', 'B') else 'pending'
        return
    if kind == 'decide':
        issue = text(event, 'issue')
        require(set(event) == {'kind', 'ref', 'issue', 'date', 'decision'}, 'Only store decision pointers')
        require(state['routes'].get(issue) == 'pending', 'Not pending')
        state['routes'][issue] = choice(event, 'decision', ('admit', 'temporary', 'other', 'mistaken'))
        return
    require(state['direction'] != 'review' and state['activity'] != 'dormant', 'Review direction before continuing')
    key = text(event, 'unit')
    if kind == 'unit':
        issue = text(event, 'issue')
        if event.get('level') in ('A', 'B') and issue not in state['routes']:
            require(issue.isascii() and issue.isalnum(), 'Invalid issue ID')
            state['routes'][issue] = 'admit'
        require(key not in state['units'] and state['routes'].get(issue) == 'admit',
                'Need new unit and admitted issue')
        skills = {}
        for item in event['skills']:
            name = text(item, 'name')
            require(name not in skills and type(item['core']) is bool, 'Invalid or duplicate skill')
            skills[name] = dict(core=item['core'], target=choice(item, 'target', LEVELS), state='未学习', streak=0)
        require(any(s['core'] for s in skills.values()), 'Need a core skill')
        state['units'][key] = dict(title=text(event, 'title'), source=text(event, 'source'), skills=skills,
                                   active=True, assessment='untested', memory={}, next_step=text(event, 'next_step'))
        return
    unit = state['units'][key]
    require(unit.get('direction', 'clear') in ('clear', 'refocus'), 'Resolve unit direction first')
    quiz = state['quizzes'].get(key)
    if kind == 'plan':
        require(type(event['active']) is bool, 'Invalid plan change')
        unit.update(active=event['active'], next_step=text(event, 'next_step'))
        return
    require(unit['active'], 'Recheck the learning unit first')
    if kind == 'read':
        for skill in unit['skills'].values():
            if skill['state'] == '未学习':
                skill.update(state='已接触', due=day.isoformat())
    elif kind == 'quiz':
        quiz_id = text(event, 'id')
        require(not quiz and quiz_id not in state['ids'], 'Quiz active or ID reused')
        questions = event['questions']
        require(isinstance(questions, list) and questions, 'No questions')
        for q in questions:
            require(text(q, 'skill') in unit['skills'] and type(q['transfer']) is bool, 'Invalid question')
            choice(q, 'level', LEVELS)
            for field in ('prompt', 'rubric', 'source'):
                text(q, field)
            skill = unit['skills'][q['skill']]
            require(q['prompt'] != skill.get('needs_variant'), 'Use a variant for corrective testing')
            require(not q['transfer'] or q['prompt'] not in skill.get('previous_prompts', []),
                    'Transfer needs a new problem')
        require(len({q['prompt'] for q in questions}) == len(questions), 'Duplicate prompt')
        state['ids'].append(quiz_id)
        state['quizzes'][key] = dict(id=quiz_id, unit=key, questions=questions, answers=[],
                             type=choice(event, 'type', ('baseline', 'quick', 'stage', 'weekly', 'delayed', 'practice')))
    elif kind in ('answer', 'skip', 'defer'):
        require(quiz and quiz['unit'] == key and quiz['id'] == event['id'], 'Wrong quiz')
        if kind == 'skip':
            del state['quizzes'][key]
            state['results'].append(dict(unit=key, id=quiz['id'], date=day.isoformat(), skipped=True))
        elif kind == 'defer':
            due = date.fromisoformat(text(event, 'until'))
            require(due > day, 'Choose a future date')
            quiz['until'] = due.isoformat()
        else:
            index = len(quiz['answers'])
            require(type(event['index']) is int and event['index'] == index + 1, 'Unexpected question number')
            q = quiz['questions'][index]
            quiz.pop('until', None)
            answer = grade(unit['skills'][q['skill']], q, event, day, state['charter']['delay_days'])
            quiz['answers'].append(answer)
            if unit['skills'][q['skill']]['core'] and not answer['passed']:
                unit['assessment'] = 'needs_review'
            if len(quiz['answers']) == len(quiz['questions']):
                finish(state, quiz, day)
    elif kind == 'memory':
        require(text(event, 'moc') == state['charter'].get('moc'), 'Wrong MOC for this charter')
        tier = event.get('tier', 'deep')
        unit['memory'] = dict(report=text(event, 'report'), ref=ref, date=day.isoformat(),
                              status=choice(event, 'status', ('gaps', 'linked', 'searched', 'retrievable', 'applied')),
                              tier=tier, checks=event['checks'],
                              metrics=event['metrics'], moc=event['moc'])
        if event['status'] != 'gaps':
            required = ('M1', 'M2') if event['status'] == 'linked' else ('M1', 'M2', 'M3')
            require(all(event['checks'].get(k) is True for k in required), 'Missing MOC checks')
        if event['status'] in ('retrievable', 'applied'):
            require(tier == 'deep', 'Requires deep review')
            unit['memory']['source_review'] = text(event, 'source_review')
        if event['status'] == 'applied':
            unit['memory']['application'] = text(event, 'application')
            unit['memory']['other_thread'] = text(event, 'other_thread')
    else:
        raise ValueError('Unknown learning event')


def replay(events):
    state = dict(charter={}, units={}, results=[], quizzes={}, ids=[], routes={}, last_date='')
    for event in events:
        require(isinstance(event, dict), 'Expected learning event')
        apply(state, event)
    return state


def report(state, today, recover=False):
    active = {k: u for k, u in state['units'].items() if u['active']
              and u.get('direction', 'clear') in ('clear', 'refocus')}
    units = active if recover else state['units']
    due, counts = [], Counter()
    for key, unit in units.items():
        for name, skill in unit['skills'].items():
            counts[skill['state']] += 1
            if key in active and skill.get('due', '9999-12-31') <= today:
                due.append([key, name, skill['due']])
    out = dict(charter=state['charter'], activity=state.get('activity', 'no_learning_journal'), direction=state.get('direction'),
               units=units, counts=dict(counts), due=due, results=[r for r in state['results'] if r['unit'] in units])
    if not recover:
        out['routes'] = state['routes']
    pending = [q for k, q in state['quizzes'].items() if k in active]
    out['pending_quizzes'] = [dict(unit=q['unit'], id=q['id'], until=q.get('until')) for q in pending]
    if pending:
        quiz = min(pending, key=lambda q: q.get('until', '') > today)
        n = len(quiz['answers'])
        out['quiz'] = dict(id=quiz['id'], unit=quiz['unit'], index=n + 1, total=len(quiz['questions']), until=quiz.get('until'))
        if quiz.get('until', '') <= today and out['direction'] != 'review' and out['activity'] != 'dormant':
            out['quiz']['prompt'] = quiz['questions'][n]['prompt']
    return out


def read(root, task_id):
    directory = _task_directory(root, task_id)
    card_path, path = directory / 'contract.md', directory / FILE
    require(card_path.resolve() == card_path and path.resolve() == path, 'Redirected learning file')
    card = load_structured_metadata(card_path, task_id)
    require(card.get('task_type') == 'learning', 'Expected L card')
    original = path.read_bytes() if path.exists() else None
    data = json.loads(original) if original is not None else dict(schema_version=1, task_id=task_id, events=[])
    require(data['schema_version'] == 1 and data['task_id'] == task_id and isinstance(data['events'], list),
            'Invalid learning journal')
    return card, path, original, data


@serialized_mutation
def record(root, task_id, thread_id, revision, event):
    card, path, original, data = read(root, task_id)
    require(thread_id and thread_id == card['thread']['task_thread_id'] and card['status'] not in CLOSED,
            'Use the bound open learning chat')
    require_unique_thread(root, task_id, card['thread']['project_id'], thread_id)
    require(revision == len(data['events']), 'Stale revision')
    require(isinstance(event, dict) and text(event, 'date') <= now_text()[:10], 'No future evidence')
    require(event.get('other_thread', '').strip() != thread_id, 'Independent evidence needs another chat')
    if not data['events'] and card.get('parent_mode') and event['kind'] != 'charter':
        data['events'].append(dict(kind='charter', date=event['date'], theme=card['task_name'], ref=card['type_source']))
    if event['kind'] == 'direction' and event.get('decision') == 'review':
        text(event, 'unit')
    if event['kind'] == 'memory':
        from learning_memory import run_suite
        audit = run_suite(event['suite'])
        event = dict(event, tier=audit.get('tier', 'deep'), moc=audit['moc'], metrics=audit['metrics'],
                     checks={key: audit[key] for key in ('M1', 'M2', 'M3')},
                     evidence=audit['files'], checked_at=audit['checked_at'])
    data['events'].append(event)
    replay(data['events'])
    tmp = path.with_name(f'.{FILE}.{uuid4().hex}.tmp')
    try:
        with tmp.open('x', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        require((path.read_bytes() if path.exists() else None) == original, 'Learning journal changed')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task-root', type=Path, default=TASK_ROOT)
    parser.add_argument('task_id')
    commands = parser.add_subparsers(dest='action', required=True)
    for name in ('status', 'recover', 'weekly'):
        commands.add_parser(name)
    write = commands.add_parser('record')
    write.add_argument('--input', required=True, type=Path)
    write.add_argument('--thread-id', required=True)
    write.add_argument('--revision', required=True, type=int)
    args = parser.parse_args(argv)
    try:
        if args.action == 'record':
            data = record(args.task_root, args.task_id, args.thread_id, args.revision,
                          json.loads(args.input.read_text(encoding='utf-8-sig')))
        else:
            data = read(args.task_root, args.task_id)[-1]
        today = now_text()[:10]
        out = report(replay(data['events']), today, args.action != 'status')
        if args.action == 'weekly':
            since = (date.fromisoformat(today) - timedelta(days=6)).isoformat()
            out['period'] = [since, today]
            out['results'] = [r for r in out['results'] if r['date'] >= since]
            out['changes'] = dict(Counter(e['kind'] for e in data['events'] if e['date'] >= since and e.get('unit') in out['units']))
        print(json.dumps(dict(task_id=args.task_id, revision=len(data['events']), **out), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(json.dumps(dict(ok=False, error=str(exc)), ensure_ascii=False))
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
