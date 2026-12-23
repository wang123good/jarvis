"""Read-only MOC checks using the real project Router, never expected paths as queries."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

import brain_health as health
import brain_router as router
from resolve_environment import resolve_environment, require_write_ready
from task_metadata import require, now_text


def audit(config, vault, suite):
    tier = suite.get('tier', 'deep')
    require(tier in ('incremental', 'topic', 'deep'), 'Invalid memory tier')
    moc = suite['moc']
    selected = None
    if tier == 'incremental':
        changed = suite.get('changed')
        require(isinstance(changed, list) and changed and all(isinstance(p, str) and p.endswith('.md')
                for p in changed), 'Specify changed notes')
        selected = {moc, *changed}
    inventory = set()
    notes, gaps = {}, []
    for scope in router.project_scopes(config):
        found, errors = router.read_scope(scope, vault, selected=selected, inventory=inventory)
        gaps.extend(errors)
        notes.update((n.rel_path, n) for n in found)
    current = router.status_filter(config)
    paths, stems = defaultdict(list), defaultdict(list)
    for name in sorted(inventory):
        paths[name[:-3]].append(name)
        stems[Path(name).stem.casefold()].append(name)
    require(moc in notes, 'MOC missing, unreadable or outside project/shared scope')
    targets, broken = set(), []
    for embed, raw in health.WIKILINK_RE.findall(health.mask_code(notes[moc].body)):
        clean = raw.split('|')[0].split('#')[0].strip()
        if embed and Path(clean).suffix.lower() not in ('', '.md'):
            continue
        status, target = health.resolve(moc, raw, paths, stems, {})
        if status == 'resolved-note' and ('/' not in clean or clean.removesuffix('.md').lstrip('/') == target[:-3]
                                          or (Path(moc).parent / clean.removesuffix('.md')).as_posix() == target[:-3]):
            targets.add(target)
        elif status != 'self':
            broken.append(raw)
    cases = [] if selected else suite['cases']
    require(selected or (isinstance(cases, list) and cases), 'Need retrieval cases')
    rows, files, summary, seen = [], {}, {}, set()
    thresholds = {'exact': 100, 'natural': 90, 'cross': 80}
    for case in cases:
        query, group, expected = case['query'].strip(), case['group'], case['expected']
        require(query and query not in seen and group in thresholds and isinstance(expected, list) and expected
                and all(isinstance(p, str) and p.endswith('.md') for p in expected), 'Invalid retrieval case')
        seen.add(query)
        pack = router.build_project_context(config, vault, query, 5)
        require(pack['write_allowed'] is False, 'Expected read-only Router')
        results = [item['path'] for item in pack['results']]
        gaps.extend(pack['evidence_gaps'])
        missing = sorted(set(expected) - set(results))
        rows.append(dict(query=query, group=group, top5=results, missing=missing, hit=not missing,
                         conflicts=pack['conflicts'], exclusions=pack['exclusions']))
    for name in sorted(selected or {moc, *(p for case in cases for p in case['expected'])}):
        note = notes.get(name)
        files[name] = dict(readable=bool(note and note.body.strip()), linked=name == moc or name in targets,
                           status=note.status if note else 'missing_or_out_of_scope',
                           current=bool(note and note.status in current),
                           body_sha256=hashlib.sha256(note.body.encode()).hexdigest() if note else None)
    for group, threshold in thresholds.items():
        sample = [r for r in rows if r['group'] == group]
        hits = sum(r['hit'] for r in sample)
        summary[group] = dict(hits=hits, total=len(sample), target=threshold,
                              passed=100 * hits >= threshold * len(sample) if sample else None)
    return dict(checked_at=now_text(), tier=tier, moc=moc, files=files, direct_note_targets=len(targets),
                unresolved=broken, evidence_gaps=sorted(set(gaps)), tests=rows, metrics=summary,
                M1=all(f['readable'] for f in files.values()),
                M2=bool(targets) and not broken and all(f['linked'] for f in files.values()),
                M3=None if selected else not gaps and all(f['current'] for f in files.values()) and all(s['passed'] for s in summary.values()),
                M4='requires_source_review' if tier == 'deep' else None,
                M5='requires_independent_application' if tier == 'deep' else None, write_allowed=False)


def run_suite(suite):
    env = resolve_environment()
    require_write_ready(env)
    vault = Path(env['vault_root'])
    config = router.load_registry(router.router_config_path(env), vault)
    return audit(config, vault, suite)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suite', type=Path)
    args = parser.parse_args(argv)
    try:
        result = run_suite(json.loads(args.suite.read_text(encoding='utf-8-sig')))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['M1'] and result['M2'] and result['M3'] is not False else 3
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(json.dumps(dict(ok=False, error=str(exc)), ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
