"""Preview and apply evidence-bound Brain topic membership in a selected vault."""

import argparse
from collections import defaultdict
import difflib
import json
import os
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from brain_health import WIKILINK_RE, mask_code
from brain_wiki import CURRENT, digest, locked, save
from resolve_environment import relative_to, require_write_ready, resolve_environment

REGISTRY = '05 规则/JARVIS/主题注册表/topics.json'
MOC_ROOT = '03 wiki/索引/'
NOTE_ROOTS = {'03 wiki/主题/': 'topic', '03 wiki/综合/': 'synthesis', '03 wiki/参考资料/': 'reference'}
LABELS = {'topic': '知识卡', 'synthesis': '综合结论', 'reference': '参考资料'}
ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
SHA = re.compile(r'[a-f0-9]{64}')
MARKER = '<!-- brain-topics:'
BLOCK = re.compile(r'^<!-- brain-topics:start ([a-f0-9]{64}) -->\n(.*?)^<!-- brain-topics:end -->\n?', re.M | re.S)
COMMENT = re.compile(r'<!--.*?(?:-->|\Z)|%%.*?(?:%%|\Z)', re.S)
LINK_LINE = re.compile(r'^- \[\[([^\]\n]+)\]\]$', re.M)
OUTCOMES = {'reuse', 'supplement', 'new', 'unclassified', 'no_reuse'}


def must(condition, message):
    if not condition:
        raise ValueError(message)


def line(value):
    return (isinstance(value, str) and bool(value.strip()) and
            all(c.isprintable() for c in value) and not any(c in value for c in '<>[]`'))


def unique_json(text):
    def pairs(items):
        obj = dict(items)
        must(len(obj) == len(items), 'Duplicate JSON key')
        return obj

    return json.loads(text, object_pairs_hook=pairs)


def path_at(root, name):
    must(isinstance(name, str) and not any(c in name for c in '\\:[]|#<>?*\r\n\t') and
         all(p and p not in {'.', '..'} and p == p.strip(' .') for p in name.split('/')),
         'Invalid relative path')
    target = relative_to(root, name, 'Brain Topics path')
    must(target == root / name, 'Redirected paths are not accepted')
    return target


def load_registry(vault, draft=None):
    raw = (external(draft, vault) if draft else path_at(vault, REGISTRY)).read_bytes()
    data = unique_json(raw.decode('utf-8-sig'))
    must(type(data['schema_version']) is int and data['schema_version'] == 1 and
         type(data['revision']) is int and data['revision'] > 0 and isinstance(data['topics'], list),
         'Invalid registry version or topics')
    topics, vocabulary, paths = {}, {}, set()
    for item in data['topics']:
        tid = item['id']
        must(ID.fullmatch(tid) and tid not in topics, 'Invalid or duplicate topic id')
        for key in ('aliases', 'include', 'exclude'):
            must(isinstance(item[key], list) and all(line(v) for v in item[key]), f'Invalid {key}')
        must(line(item['name']) and item['include'] and item['exclude'], 'Missing topic definition')
        must(item['scope'] == 'shared' and item['status'] in {'active', 'paused', 'retired'},
             'Unsupported topic scope or status')
        name = item['moc_path']
        must(name.startswith(MOC_ROOT) and name.endswith('.md'), 'MOC must be under the index root')
        key = unicodedata.normalize('NFKC', name).casefold()
        must(key not in paths, 'Duplicate MOC path')
        path_at(vault, name)
        paths.add(key)
        for value in (tid, item['name'], *item['aliases']):
            key = ' '.join(unicodedata.normalize('NFKC', value).casefold().split())
            must(vocabulary.setdefault(key, tid) == tid, 'Ambiguous topic name or alias')
        topics[tid] = item
    return topics, {'revision': data['revision'], 'sha256': digest(raw)}


def normalize(raw):
    text = raw.decode('utf-8')
    nl = '\r\n' if '\r\n' in text else '\n'
    normalized = text.replace('\r\n', '\n')
    must('\r' not in normalized and (nl == '\n' or '\n' not in text.replace('\r\n', '')),
         'Unsupported mixed line endings')
    return normalized, nl


def header(text):
    match = re.match(r'\A\ufeff?---\n(.*?)^---(?:\n|$)', text, re.M | re.S)
    must(match is not None, 'Missing or unsupported Markdown frontmatter')
    return match


def property_line(text, key):
    head = header(text)
    rows = list(re.finditer(rf'^["\']?{key}["\']?[ \t]*:[ \t]*(.*)$', head[1], re.M))
    must(len(rows) <= 1, f'Duplicate Markdown property: {key}')
    if not rows:
        return None, None
    row = rows[0]
    must(row[0].startswith(key + ':'), f'Unsupported property syntax: {key}')
    tail = head[1][row.end():]
    must(not re.match(r'\n[ \t]+\S', tail), f'Unsupported multiline property: {key}')
    return row[1], (head.start(1) + row.start(), head.start(1) + row.end())


def scalar(text, key):
    val, _ = property_line(text, key)
    if not val:
        return None
    match = re.fullmatch(r'(["\']?)([a-z][a-z-]*)\1', val.strip())
    return match[2] if match else None


def membership(text):
    val, span = property_line(text, 'topic_ids')
    ids = unique_json(val) if span else []
    must(isinstance(ids, list) and all(isinstance(i, str) and ID.fullmatch(i) for i in ids) and
         len(set(ids)) == len(ids), 'topic_ids must be a unique inline JSON list')
    return ids, span


def set_membership(text, ids):
    _, span = membership(text)
    field = 'topic_ids: ' + json.dumps(ids)
    if span:
        return text[:span[0]] + field + text[span[1]:]
    end = header(text).end(1)
    return text[:end] + field + '\n' + text[end:]


def read_block(text, initialize):
    masked = mask_code(text)
    matches = list(BLOCK.finditer(text))
    if not matches:
        must(MARKER not in text and initialize, 'Missing or malformed managed block; explicit initialization required')
        return None, ''
    block = matches[0]
    must(len(matches) == 1 and text.count(MARKER) == 2 and masked[block.start():].startswith(MARKER) and
         not any(hit.start() < block.start() < hit.end() for hit in COMMENT.finditer(masked)),
         'Ambiguous managed block')
    must(block[1] == digest(block[2].encode()), 'Managed block edited; reconcile manually')
    return block, block[2]


def link(path):
    return '[[' + path.removesuffix('.md') + ']]'


def project_block(text, block, content):
    updated = f'{MARKER}start {digest(content.encode())} -->\n{content}{MARKER}end -->\n'
    if block:
        result = text[:block.start()] + updated + text[block.end():]
    else:
        sep = '' if text.endswith('\n\n') else '\n' if text.endswith('\n') else '\n\n'
        result = text + sep + updated
    read_block(result, False)
    return result


def without_block(text, block):
    body = text[header(text).end():]
    if block:
        body = text[header(text).end():block.start()] + text[block.end():]
    return mask_code(body)


def manual_links(text):
    return {target.split('|', 1)[0].strip().removesuffix('.md') + '.md'
            for embed, target in WIKILINK_RE.findall(COMMENT.sub('', text)) if not embed}


def vault_scope(env, request):
    require_write_ready(env)
    vault = Path(env['vault_root']).resolve()
    must(request['vault_fingerprint'] == digest(str(vault)), 'Vault fingerprint mismatch')
    must(request['project'] == env['resolved_pointer']['project']['id'] and line(request['task_id']),
         'Request project or task mismatch')
    return vault


def sources_for(env, vault, request):
    pointer = env['resolved_pointer']
    repo = Path(env['project_root']).resolve()
    shared = tuple(root.rstrip('/') + '/' for layer in pointer['research_policy']['shared_layers']
                   for root in pointer['layers'][layer])
    project = pointer['project']['root'].rstrip('/') + '/'
    items, versions = {}, set()
    for item in request['sources']:
        sid, name, root = item['id'], item['path'], item['root']
        must(ID.fullmatch(sid) and sid not in items, 'Invalid or duplicate source ID')
        must(item['kind'] in {'task_summary', 'conversation_summary'} and
             item['scope'] in {'shared', 'project'} and name.endswith('.md'), 'Invalid summary source')
        if root == 'vault':
            must(name.startswith((project, *shared)), 'Source is outside permitted roots')
            file = path_at(vault, name)
        else:
            must(root == 'repo' and re.fullmatch(r'\.local/tasks/[^/]+/closure/[^/]+\.md', name),
                 'Repository source must be a selected task closure summary')
            file = path_at(repo, name)
        raw = file.read_bytes()
        must(digest(raw) == item['sha256'], f'Source changed: {sid}')
        must((root, name) not in versions, 'Repeated source path')
        versions.add((root, name))
        is_shared = (root == 'vault' and name.startswith(shared) and item['scope'] == 'shared'
                     and line(item.get('share_ref')))
        text = raw.decode('utf-8-sig').replace('\r\n', '\n')
        if is_shared:
            is_shared = scalar(text, 'status') in CURRENT
        items[sid] = (item, text, is_shared)
    return items


def preview(env, request, registry_draft=None):
    vault = vault_scope(env, request)
    operation = request['operation']
    must(operation in {'preview', 'stage', 'publish'}, 'Unknown operation')
    must(not registry_draft or operation == 'preview', 'Draft registry is for read-only review only')
    topics, registry = load_registry(vault, registry_draft)
    sources = sources_for(env, vault, request)
    initialize = request.get('initialize', [])
    targets = request['targets']
    must(isinstance(targets, list) and len(set(targets)) == len(targets) and
         isinstance(initialize, list) and set(initialize) <= set(targets), 'Invalid target or initialization allowlist')
    for name in targets:
        path_at(vault, name)
    coverage, observations, changes, assignments = [], {}, {}, defaultdict(set)

    def observe(name):
        file = path_at(vault, name)
        raw = file.read_bytes() if file.exists() else None
        observations[name] = digest(raw) if raw is not None else None
        return raw

    def changed(name, raw, text, nl='\n'):
        output = text.replace('\n', nl).encode()
        if raw != output:
            old_text = raw.decode('utf-8') if raw is not None else ''
            diff = ''.join(difflib.unified_diff(old_text.splitlines(True), output.decode().splitlines(True),
                                                fromfile=name if raw is not None else '/dev/null', tofile=name))
            changes[name] = {'path': name, 'baseline': observations[name], 'output_sha256': digest(output),
                             'text': output.decode(), 'diff': diff}

    seen = set()
    source_paths = {path_at(vault, item['path']) for item, _, _ in sources.values() if item['root'] == 'vault'}
    for candidate in request['candidates']:
        action, reason = candidate['action'], candidate['reason']
        must(action in OUTCOMES and line(reason), 'Missing candidate action or rationale')
        name = candidate.get('target')
        ids = candidate.get('topic_ids', [])
        evidence = candidate.get('evidence', [])
        must(isinstance(ids, list) and len(ids) == len(set(ids)) and
             all(i in topics and topics[i]['status'] == 'active' for i in ids), 'Unknown or inactive topic')
        if len(ids) > 1:
            why = candidate.get('secondary_reasons', {})
            must(set(why) == set(ids[1:]) and all(line(v) for v in why.values()), 'Secondary topics need independent reasons')
        for item in evidence:
            quote = item['quote']
            must(item['source'] in sources and line(quote) and quote in sources[item['source']][1],
                 'Evidence excerpt not found in selected source')
        if action in {'unclassified', 'no_reuse'}:
            must(not ids and name is None, 'Unassigned candidate cannot have write targets')
            coverage.append({**candidate, 'disposition': 'local_only'})
            continue
        note_type = next((kind for root, kind in NOTE_ROOTS.items() if isinstance(name, str) and name.startswith(root)), None)
        key = unicodedata.normalize('NFKC', name).casefold() if note_type else None
        must(note_type and name.endswith('.md') and key not in seen and path_at(vault, name) not in source_paths and ids and evidence,
             'Candidate needs a unique Wiki target, topics and evidence; sources are immutable')
        seen.add(key)
        shared = all(sources[item['source']][2] for item in evidence) and line(candidate.get('share_ref'))
        if operation == 'preview' or not shared or action == 'supplement':
            coverage.append({**candidate, 'disposition': ('private_or_unapproved' if not shared else
                             'separate_content_review' if action == 'supplement' else 'preview_only')})
            continue
        must(name in targets, 'Target not allowlisted')
        raw = observe(name)
        if operation == 'stage':
            must(action == 'new' and note_type == 'topic', 'Stage creates only new review cards; use Brain Wiki for synthesis')
            title, claim, conditions = (candidate[k] for k in ('title', 'claim', 'conditions'))
            must(all(line(val) for val in (title, claim, conditions)) and
                 re.fullmatch(r'\d{4}-\d\d-\d\d', request['date']), 'Invalid card content or date')
            refs = '\n'.join(f'- {link(sources[e["source"]][0]["path"])}: {e["quote"]}' for e in evidence)
            text = (f'---\ntitle: {json.dumps(title, ensure_ascii=False)}\ntype: topic\nstatus: review\n'
                    f'updated: {request["date"]}\ntopic_ids: []\n---\n# {title}\n\n'
                    f'## 结论\n\n{claim}\n\n## 适用条件\n\n{conditions}\n\n## 证据\n\n{refs}\n')
            must(raw is None or raw == text.encode(), 'Existing card differs; no stage overwrite')
            changed(name, raw, text)
        else:
            must(action == 'reuse' and raw is not None, 'Publish only existing, separately reviewed content')
            text, nl = normalize(raw)
            must(scalar(text, 'type') == note_type and scalar(text, 'status') in CURRENT,
                 'Only matching current Wiki notes can join a MOC')
            prior, _ = membership(text)
            must(set(prior) <= set(ids), 'Removing topic membership requires a separate maintenance plan')
            text = set_membership(text, ids) if prior != ids else text
            block, _ = read_block(text, name in initialize)
            manual = manual_links(without_block(text, block))
            links = []
            for tid in ids:
                moc = topics[tid]['moc_path']
                assignments[moc].add(name)
                if moc not in manual:
                    links.append('- ' + link(moc) + '\n')
            changed(name, raw, project_block(text, block, '### 主题归属\n\n' + ''.join(links)), nl)
        coverage.append({**candidate, 'disposition': 'ready_for_diff_review'})

    for moc, entries in sorted(assignments.items()):
        must(moc in targets and path_at(vault, moc) not in source_paths, 'MOC is not an approved writable target')
        raw = observe(moc)
        must(raw is not None, 'Create or adopt the MOC manually before publishing')
        text, nl = normalize(raw)
        must(scalar(text, 'type') == 'index' and scalar(text, 'status') in CURRENT, 'MOC is not a current index')
        block, old = read_block(text, moc in initialize)
        topic = next(item for item in topics.values() if item['moc_path'] == moc)
        manual = manual_links(without_block(text, block))
        entries.update(name + '.md' for name in LINK_LINE.findall(old))
        groups = defaultdict(list)
        for name in sorted(entries):
            kind = next((kind for root, kind in NOTE_ROOTS.items() if name.startswith(root)), None)
            must(kind, 'Existing generated link is outside the Wiki; review manually')
            if name not in changes:
                note = observe(name)
                must(note is not None, 'Existing member missing; review manually')
                card, _ = normalize(note)
                read_block(card, True)
                must(topic['id'] in membership(card)[0] and scalar(card, 'status') in CURRENT and
                     scalar(card, 'type') == kind and moc in manual_links(mask_code(card[header(card).end():])),
                     'Existing member no longer eligible or missing backlink; review manually')
            if name not in manual:
                groups[kind].append('- ' + link(name) + '\n')
        body = f'### {topic["name"]}\n\n' + '\n'.join(
            f'- {label}：' + '；'.join(topic[key]) for label, key in [('包含', 'include'), ('不包含', 'exclude')]) + '\n'
        for kind in LABELS:
            if groups[kind]:
                body += f'\n#### {LABELS[kind]}\n\n' + ''.join(groups[kind])
        changed(moc, raw, project_block(text, block, body), nl)

    used = {item['source'] for row in coverage for item in row.get('evidence', [])}
    result = {'schema_version': 1, 'vault_fingerprint': request['vault_fingerprint'], 'request_sha256': digest(request),
              'registry_draft': bool(registry_draft), 'source_coverage': [
                  {**item, 'referenced': sid in used, 'eligible_for_shared_use': shared}
                  for sid, (item, _, shared) in sources.items()],
              'registry': registry, 'operation': operation, 'coverage': coverage,
              'observations': observations, 'changes': list(changes.values()), 'vault_writes': False}
    return {**result, 'proposal_hash': digest(result)}


def current_hash(path):
    return digest(path.read_bytes()) if path.exists() else None


def external(path, vault):
    path = Path(path).resolve()
    must(not path.is_relative_to(vault), 'Review artifacts must stay outside the vault')
    return path


def proposal_vault(env, request, proposal, approved_hash):
    vault = vault_scope(env, request)
    must(digest(request) == proposal['request_sha256'] and proposal['vault_fingerprint'] == request['vault_fingerprint']
         and SHA.fullmatch(approved_hash) and proposal['proposal_hash'] == approved_hash and
         digest({k: v for k, v in proposal.items() if k != 'proposal_hash'}) == approved_hash,
         'Proposal, request or approved hash mismatch')
    return vault


def verify(env, request, proposal, approved_hash):
    vault = proposal_vault(env, request, proposal, approved_hash)
    changes = {row['path']: row for row in proposal['changes']}
    files = {}
    for name, baseline in proposal['observations'].items():
        observed = current_hash(path_at(vault, name))
        after = changes.get(name, {}).get('output_sha256', baseline)
        files[name] = 'expected' if observed == after else 'baseline' if observed == baseline else 'drift'
    try:
        sources_for(env, vault, request)
        sources_ok = True
    except (OSError, ValueError):
        sources_ok = False
    registry_ok = current_hash(path_at(vault, REGISTRY)) == proposal['registry']['sha256']
    return {'files': files, 'sources_match': sources_ok, 'registry_matches': registry_ok,
            'verified': sources_ok and registry_ok and all(s == 'expected' for s in files.values())}


def write_exact(path, raw, baseline):
    must(current_hash(path) == baseline, 'Target baseline changed')
    if baseline is None:
        with path.open('xb') as stream:
            stream.write(raw)
        return
    temp = path.with_name('.brain-topics-' + uuid4().hex + '.tmp')
    try:
        with temp.open('xb') as stream:
            stream.write(raw)
        must(current_hash(path) == baseline, 'Target baseline changed during write')
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def apply(env, request, proposal, approved_hash, work, approval):
    vault = proposal_vault(env, request, proposal, approved_hash)
    must(line(approval) and proposal['operation'] in {'stage', 'publish'}, 'Exact approval reference required')
    work = external(work, vault)
    with locked(work):
        journal = work / f'apply-{approved_hash}.json'
        must(not journal.exists(), 'Existing attempt: verify before deciding on recovery')
        must(preview(env, request) == proposal, 'Source, registry, target baseline or proposal changed')
        records = []
        for i, row in enumerate(proposal['changes']):
            target = path_at(vault, row['path'])
            must(target.parent.is_dir(), 'Target parent must already exist')
            backup = None if row['baseline'] is None else f'{approved_hash}-{i}.bak'
            if backup:
                raw = target.read_bytes()
                must(digest(raw) == row['baseline'], 'Target changed before backup')
                with (work / backup).open('xb') as stream:
                    stream.write(raw)
            records.append({k: row[k] for k in ('path', 'baseline', 'output_sha256')} |
                           {'backup': backup, 'state': 'pending'})
        entry = {'approval': approval, 'proposal_hash': approved_hash, 'files': records, 'state': 'pending'}
        save(journal, entry, True)
        for row, record in zip(proposal['changes'], records):
            sources_for(env, vault, request)
            must(current_hash(path_at(vault, REGISTRY)) == proposal['registry']['sha256'], 'Registry changed during apply')
            record['state'] = 'writing'
            save(journal, entry)
            target = path_at(vault, row['path'])
            write_exact(target, row['text'].encode(), row['baseline'])
            must(current_hash(target) == row['output_sha256'], 'Target readback failed')
            record['state'] = 'written'
            save(journal, entry)
        result = verify(env, request, proposal, approved_hash)
        must(result['verified'], 'Batch readback failed; inspect the journal and verify')
        entry['state'] = 'verified'
        save(journal, entry)
        return {**result, 'journal': str(journal), 'changed': len(records)}


def restore(env, request, proposal, approved_hash, work, approval):
    vault = proposal_vault(env, request, proposal, approved_hash)
    must(line(approval), 'Explicit restoration approval reference required')
    work = external(work, vault)
    with locked(work):
        journal = path_at(work, f'apply-{approved_hash}.json')
        entry = unique_json(journal.read_text(encoding='utf-8'))
        must(entry['proposal_hash'] == approved_hash and len(entry['files']) == len(proposal['changes']),
             'Journal does not match proposal')
        pending, preserve = [], []
        for i, (row, record) in enumerate(zip(proposal['changes'], entry['files'])):
            must(all(record[k] == row[k] for k in ('path', 'baseline', 'output_sha256')), 'Journal file mismatch')
            name, baseline = row['path'], row['baseline']
            target = path_at(vault, name)
            actual = current_hash(target)
            if actual == baseline:
                continue
            must(actual == row['output_sha256'], f'Target drift; preserve human changes: {name}')
            if baseline is None:
                preserve.append(name)
                continue
            backup = path_at(work, f'{approved_hash}-{i}.bak').read_bytes()
            must(digest(backup) == baseline, 'Backup drift')
            pending.append((target, row, backup, record))
        entry['restore_approval'] = approval
        entry['state'] = 'restoring'
        save(journal, entry)
        for target, row, backup, record in reversed(pending):
            write_exact(target, backup, row['output_sha256'])
            must(current_hash(target) == row['baseline'], 'Restoration readback failed')
            record['state'] = 'restored'
            save(journal, entry)
        entry['state'] = 'restored' if not preserve else 'restored_existing_only'
        save(journal, entry)
        return {'restored': [row['path'] for _, row, _, _ in pending], 'new_files_preserved': preserve}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'preview', 'apply', 'verify', 'restore'])
    for arg in ('request', 'proposal', 'approved-hash', 'approval', 'work', 'output', 'connector-vault', 'registry-draft'):
        parser.add_argument('--' + arg)
    args = parser.parse_args(argv)
    try:
        env = resolve_environment(connector_vault=args.connector_vault)
        require_write_ready(env)
        vault = Path(env['vault_root']).resolve()
        out = external(args.output, vault) if args.output else None
        must(not out or not out.exists(), 'Output file already exists')
        if args.action == 'check':
            topics, registry = load_registry(vault)
            result = {'registry': registry, 'vault_fingerprint': digest(str(vault)),
                      'topics': [{'id': tid, 'status': topic['status'], 'moc_path': topic['moc_path'],
                                  'moc_exists': path_at(vault, topic['moc_path']).is_file()} for tid, topic in topics.items()]}
        else:
            request = unique_json(external(args.request, vault).read_text(encoding='utf-8-sig'))
            if args.action == 'preview':
                result = preview(env, request, args.registry_draft)
            else:
                proposal = unique_json(external(args.proposal, vault).read_text(encoding='utf-8-sig'))
                if args.action in {'apply', 'restore'}:
                    writer = apply if args.action == 'apply' else restore
                    result = writer(env, request, proposal, args.approved_hash, args.work, args.approval)
                else:
                    result = verify(env, request, proposal, args.approved_hash)
        if out:
            save(out, result, True)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get('verified') is False else 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(json.dumps({'error': str(exc), 'no_automatic_retry': True}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
