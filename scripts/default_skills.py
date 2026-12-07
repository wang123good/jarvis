"""Preview and provision the explicit new-user Skill set; never overwrite a Skill."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import resolve_environment as environment
import setup_environment

NAME = r'[a-z0-9]+(?:-[a-z0-9]+)*'


def load_manifest(root):
    value = environment.read_object(root / 'config/default-skills.json')
    if value.get('version') != 1 or not isinstance(value.get('skills'), list):
        raise ValueError('Invalid default Skill manifest')
    seen = set()
    for row in value['skills']:
        if not isinstance(row, dict) or set(row) != {'name', 'purpose', 'repo', 'path', 'ref'}:
            raise ValueError('Invalid default Skill entry')
        if (not all(isinstance(v, str) and v for v in row.values())
                or not re.fullmatch(NAME, row['name']) or row['name'] in seen
                or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', row['repo'])
                or not re.fullmatch(r'[0-9a-f]{40}', row['ref'])):
            raise ValueError('Invalid or duplicate Skill source')
        path = row['path']
        if (path.startswith('/') or '\\' in path or ':' in path
                or any(part in ('', '.', '..') for part in path.split('/'))
                or path.split('/')[-1] != row['name']):
            raise ValueError('Invalid Skill repository path')
        seen.add(row['name'])
    return value


def settings(root):
    path = root / setup_environment.ENVIRONMENT_REL
    if not path.exists():
        return {}
    return environment.instance_settings(root)


def roots(root):
    configured = settings(root).get('skill_roots', [])
    if not isinstance(configured, list):
        raise ValueError('skill_roots must be a list')
    user = ([environment.absolute_path(p, 'skill_roots') for p in configured] if configured
            else [Path.home() / '.codex/skills', Path.home() / '.agents/skills'])
    if not all(p.is_absolute() for p in user):
        raise ValueError('Skill roots must be absolute')
    return list(dict.fromkeys(user))


def skill_info(directory, expected):
    entry = directory / 'SKILL.md'
    if not entry.is_file():
        raise ValueError(f'Occupied Skill directory without SKILL.md: {directory}')
    text = entry.read_text(encoding='utf-8-sig')
    front = re.match(r'\A---\s*\n(.*?)\n---(?:\s|$)', text, re.S)
    name = re.search(r'^name:\s*[\'"]?(' + NAME + r')[\'"]?\s*$', front[1], re.M) if front else None
    if not name or name[1] != expected:
        raise ValueError(f'Skill entry name mismatch: {entry}')
    return {'path': str(entry.resolve()), 'sha256': hashlib.sha256(entry.read_bytes()).hexdigest()}


def plan(root):
    root = Path(root).resolve()
    manifest = load_manifest(root)
    user_roots = roots(root)
    bundled = {}
    for base in (root / 'skills', root / '.agents/skills', root / '.codex/skills'):
        if base.is_dir():
            for child in sorted(base.iterdir()):
                if child.is_dir() and (child / 'SKILL.md').is_file():
                    bundled[child.name] = skill_info(child, child.name)
    rows = []
    for entry in manifest['skills']:
        row = dict(entry)
        if entry['name'] in bundled:
            row.update(status='bundled', evidence=bundled[entry['name']])
        else:
            candidates = [base / entry['name'] for base in user_roots]
            present = [p for p in candidates if os.path.lexists(p)]
            if present:
                row.update(status='installed', evidence=[skill_info(p, entry['name']) for p in present])
            else:
                row.update(status='missing', destination=str(candidates[0]))
        rows.append(row)
    result = {'manifest_sha256': hashlib.sha256(setup_environment.json_bytes(manifest)).hexdigest(),
              'destination_root': str(user_roots[0]), 'bundled_excluded': bundled, 'skills': rows}
    result['approval_code'] = hashlib.sha256(setup_environment.json_bytes(result)).hexdigest()
    return result


def helper(root):
    for base in roots(root):
        path = base / '.system/skill-installer/scripts/install-skill-from-github.py'
        if path.is_file():
            return path
    # A custom destination need not contain the host's system installer.
    codex = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    path = codex / 'skills/.system/skill-installer/scripts/install-skill-from-github.py'
    if path.is_file():
        return path
    raise ValueError('Codex skill-installer helper unavailable; enable the system Skill and retry')


def provision(root, approved, run=subprocess.run):
    root = Path(root).resolve()
    current = plan(root)
    if current['approval_code'] != approved:
        raise ValueError('Skill plan changed; preview and approve again')
    pending = [row for row in current['skills'] if row['status'] == 'missing']
    installer = helper(root) if pending else None
    receipt = root / '.local/default-skills.json'
    journal = {'status': 'installing', 'approved_plan': current, 'completed': []}
    setup_environment.atomic_write_bytes(receipt, setup_environment.json_bytes(journal))
    for row in pending:
        # Recheck immediately before invoking the non-overwriting installer.
        if os.path.lexists(row['destination']):
            raise ValueError('Skill destination appeared during installation; re-preview')
        journal['active'] = row['name']
        setup_environment.atomic_write_bytes(receipt, setup_environment.json_bytes(journal))
        try:
            destination = Path(current['destination_root'])
            destination.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='.jarvis-skill-', dir=destination) as scratch:
                result = run([sys.executable, str(installer), '--repo', row['repo'], '--path', row['path'],
                              '--ref', row['ref'], '--dest', scratch],
                             capture_output=True, text=True, encoding='utf-8', timeout=300)
                if result.returncode:
                    raise ValueError(f"Skill installation failed ({row['name']}): {result.stderr or result.stdout}")
                staged = Path(scratch) / row['name']
                skill_info(staged, row['name'])
                if os.path.lexists(row['destination']):
                    raise ValueError('Skill destination appeared during installation; re-preview')
                staged.rename(row['destination'])
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            journal.update(status='failed', error=str(exc))
            setup_environment.atomic_write_bytes(receipt, setup_environment.json_bytes(journal))
            raise ValueError(str(exc)) from exc
        journal['completed'].append(row['name'])
        setup_environment.atomic_write_bytes(receipt, setup_environment.json_bytes(journal))
    proof = verify(root)
    journal.update(status='verified', proof=proof)
    journal.pop('active', None)
    setup_environment.atomic_write_bytes(receipt, setup_environment.json_bytes(journal))
    return proof


def verify(root):
    current = plan(root)
    if any(row['status'] == 'missing' for row in current['skills']):
        raise ValueError('Default Skills are incomplete; run skills-plan then skills-prepare')
    return current
