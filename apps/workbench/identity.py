"""Stable agenda-item identities across agenda versions.

Identities are independent of displayed item numbers, physical pages, file names and processor
runs:

- An *item version* is an item as it appears in one agenda document version:
  `iv-<first 16 hex of the agenda SHA-256>-<displayed number>`.
- An *item key* (`aik-<16 hex>`) is the stable internal identity. Items of the meeting's baseline
  agenda version (the agenda of the oldest finalized run) get
  `aik-` + SHA-256(`<meeting>|<agenda sha256>|<number>`)[:16]. The formula is only a seed: a key is
  never recomputed from a number in another agenda version.
- Every later agenda version is mapped to the previous one by deterministic comparison
  (`map_versions`): content fingerprints that ignore pagination, normalized titles and the hierarchy.
  Mappings are `unchanged`, `modified`, `renumbered`, `reorganized`, `added`, `removed` or
  `ambiguous`. Identical numbers are never taken as proof of identical content; an ambiguous item
  keeps no key until an operator resolves it.

Everything is derived at read time from immutable runs plus the append-only operator log
`<meeting>/item-identities.jsonl`, so existing meeting workspaces need no migration.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import unicodedata

from apps.workbench import storage, workspace
from apps.workbench.storage import ITEM_NUMBER, WorkbenchError, new_id, number_key, timestamp

LOG_NAME = 'item-identities.jsonl'
ITEM_KEY = re.compile(r'^aik-[0-9a-f]{16}$')
_lock = threading.Lock()
_fingerprints = {}  # (meeting, run) -> {number: fingerprint}; runs are immutable
_fingerprint_lock = threading.Lock()


def item_version_id(agenda_sha256, number):
    return f'iv-{agenda_sha256[:16]}-{number}'


def item_key(meeting_id, agenda_sha256, number):
    return 'aik-' + hashlib.sha256(f'{meeting_id}|{agenda_sha256}|{number}'.encode()).hexdigest()[:16]


def normalize_title(title):
    """Comparable form of an untrusted outline title: drop a leading "Item 11.3" style prefix, accents,
    case and punctuation."""
    text = unicodedata.normalize('NFKD', str(title or '')).encode('ascii', 'ignore').decode()
    text = re.sub(r'^\s*(item\s+)?\d{1,3}(\.\d{1,3}){0,4}\s*[-–—:.]?\s*', '', text, flags=re.I)
    return ' '.join(re.findall(r'[a-z0-9]+', text.lower()))


def content_fingerprint(pages):
    """Fingerprint of an item's extracted text that ignores pagination: page breaks, page headers and
    whitespace do not change it. pages: [{'page': n, 'text': ...}]."""
    words = []
    for page in pages:
        words.extend(page.get('text', '').split())
    if not words:
        return None
    return hashlib.sha256(' '.join(words).encode('utf-8')).hexdigest()


# ---------------------------------------------------------------- per-run items
def run_items(config, meeting_id, run_id, *, fingerprints=True):
    """Items of one run (exported, skipped and failed) with titles, parents, pages and fingerprints."""
    manifest = workspace.load_manifest(config, meeting_id, run_id)
    titles = workspace.structure_titles(config, meeting_id, run_id)
    prints = _run_fingerprints(config, meeting_id, run_id, manifest) if fingerprints else {}
    items = []
    for status, entries in (('exported', manifest.get('items', [])),
                            ('skipped', workspace.with_titles(manifest.get('skipped', []), titles)),
                            ('failed', workspace.with_titles(manifest.get('failed', []), titles))):
        for entry in entries:
            number = entry.get('item')
            if not isinstance(number, str) or not ITEM_NUMBER.fullmatch(number):
                continue
            items.append({'number': number, 'title': entry.get('title'), 'parent_item': entry.get('parent_item'),
                          'start_page': entry.get('start_page'), 'end_page': entry.get('end_page'),
                          'status': status, 'fingerprint': prints.get(number)})
    items.sort(key=lambda i: number_key(i['number']))
    return manifest, items


def _run_fingerprints(config, meeting_id, run_id, manifest):
    key = (str(config.meetings_root), meeting_id, run_id)
    with _fingerprint_lock:
        if key in _fingerprints:
            return _fingerprints[key]
    prints = {}
    for item in manifest.get('items', []):
        try:
            text = workspace.item_text(config, meeting_id, run_id, item['item'])
        except WorkbenchError:
            continue
        prints[item['item']] = content_fingerprint(text['pages'])
    with _fingerprint_lock:
        _fingerprints[key] = prints
    return prints


def agenda_versions(config, meeting_id):
    """Distinct processed agenda versions, oldest first: [{agenda_sha256, filename, pages, run_ids,
    latest_run_id}]. A run whose manifest cannot be read is skipped."""
    runs = []
    for run in storage.list_runs(config, meeting_id):
        try:
            source = workspace.load_manifest(config, meeting_id, run['run_id']).get('source') or {}
        except (OSError, ValueError, WorkbenchError):
            continue
        sha = source.get('sha256')
        if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha):
            continue
        runs.append((run['run_id'], sha, source))
    # Run ids are run-<second-resolution time>-<random suffix>. Runs started in the same second are ordered
    # by the position of their agenda in the append-only source register (ingestion order), never by the
    # random suffix.
    position = {d.get('sha256'): i for i, d in enumerate(storage.load_sources(config, meeting_id))}
    runs.sort(key=lambda r: (r[0][:len('run-YYYYMMDDTHHMMSSZ')], position.get(r[1], len(position)), r[0]))
    versions = {}
    for run_id, sha, source in runs:
        entry = versions.setdefault(sha, {'agenda_sha256': sha, 'filename': source.get('filename'),
                                          'pages': source.get('pages'), 'run_ids': []})
        entry['run_ids'].append(run_id)
    out = list(versions.values())
    for entry in out:
        entry['latest_run_id'] = entry['run_ids'][-1]
        entry['document_version_id'] = f'dv-{entry["agenda_sha256"][:16]}'
    return out


# ---------------------------------------------------------------- deterministic mapping
def _parent(number):
    parts = number.split('.')
    return '.'.join(parts[:-1]) if len(parts) > 2 else parts[0]


def map_versions(previous, current):
    """Pure deterministic comparison of two agenda versions.

    previous: [{key, number, title, parent_item, fingerprint}] (keys already established);
    current:  [{number, title, parent_item, fingerprint}].
    Returns {'mappings': [...one per current item...], 'removed': [...previous items not matched...]}.
    A mapping has number, status, key (None when ambiguous or added), previous_number, candidates, basis."""
    prev_by_key = {p['key']: p for p in previous}
    taken, results = set(), {}

    def status_for(new, old, content_same):
        moved = _parent(new['number']) != _parent(old['number'])
        if not content_same:
            return 'modified'
        if new['number'] == old['number']:
            return 'unchanged' if normalize_title(new['title']) == normalize_title(old['title']) else 'modified'
        return 'reorganized' if moved else 'renumbered'

    # 1. Identical content fingerprints, one-to-one.
    by_print = {}
    for p in previous:
        if p.get('fingerprint'):
            by_print.setdefault(p['fingerprint'], []).append(p)
    new_by_print = {}
    for c in current:
        if c.get('fingerprint'):
            new_by_print.setdefault(c['fingerprint'], []).append(c)
    for c in current:
        olds = by_print.get(c.get('fingerprint'), []) if c.get('fingerprint') else []
        if len(olds) == 1 and len(new_by_print[c['fingerprint']]) == 1:
            old = olds[0]
            results[c['number']] = {'number': c['number'], 'key': old['key'], 'previous_number': old['number'],
                                    'status': status_for(c, old, True), 'basis': 'identical_content_fingerprint',
                                    'candidates': []}
            taken.add(old['key'])
        elif len(olds) > 1 or (olds and len(new_by_print[c['fingerprint']]) > 1):
            results[c['number']] = {'number': c['number'], 'key': None, 'previous_number': None, 'status': 'ambiguous',
                                    'basis': 'duplicate_content_fingerprint',
                                    'candidates': sorted(o['key'] for o in olds)}
    # 2. Same normalized title (content changed or unknown).
    remaining_prev = [p for p in previous if p['key'] not in taken]
    for c in current:
        if c['number'] in results:
            continue
        title = normalize_title(c['title'])
        olds = [p for p in remaining_prev if title and normalize_title(p['title']) == title]
        rivals = [x for x in current if x['number'] not in results and title
                  and normalize_title(x['title']) == title]
        if len(olds) == 1 and len(rivals) == 1:
            old = olds[0]
            same_number = old['number'] == c['number']
            content_known = bool(c.get('fingerprint') and old.get('fingerprint'))
            if same_number and content_known:  # fingerprints differ (equal ones matched in step 1)
                results[c['number']] = {'number': c['number'], 'key': old['key'], 'previous_number': old['number'],
                                        'status': 'modified', 'basis': 'same_title_same_number_content_changed',
                                        'candidates': []}
                taken.add(old['key'])
            elif same_number:  # no extracted text to compare (e.g. a skipped item): not assumed unchanged
                results[c['number']] = {'number': c['number'], 'key': None, 'previous_number': None,
                                        'status': 'ambiguous', 'basis': 'same_title_same_number_content_unknown',
                                        'candidates': [old['key']]}
            else:  # same title but renumbered and changed: plausible, never assumed
                results[c['number']] = {'number': c['number'], 'key': None, 'previous_number': None,
                                        'status': 'ambiguous', 'basis': 'same_title_different_number_and_content',
                                        'candidates': [old['key']]}
        elif olds:
            results[c['number']] = {'number': c['number'], 'key': None, 'previous_number': None, 'status': 'ambiguous',
                                    'basis': 'several_items_share_this_title',
                                    'candidates': sorted(o['key'] for o in olds)}
    # 3. Same number, different title and content: never assumed to be the same item.
    remaining_prev = [p for p in previous if p['key'] not in taken]
    for c in current:
        if c['number'] in results:
            continue
        olds = [p for p in remaining_prev if p['number'] == c['number']]
        if olds:
            results[c['number']] = {'number': c['number'], 'key': None, 'previous_number': None, 'status': 'ambiguous',
                                    'basis': 'same_number_different_title_and_content',
                                    'candidates': [o['key'] for o in olds]}
        else:
            results[c['number']] = {'number': c['number'], 'key': None, 'previous_number': None, 'status': 'added',
                                    'basis': 'no_comparable_item', 'candidates': []}
    candidate_keys = {k for r in results.values() if r['status'] == 'ambiguous' for k in r['candidates']}
    removed = [{'key': p['key'], 'number': p['number'], 'title': p['title'],
                'status': 'ambiguous' if p['key'] in candidate_keys else 'removed'}
               for p in previous if p['key'] not in taken]
    mappings = [results[c['number']] for c in current]
    return {'mappings': mappings, 'removed': removed, 'previous': {k: v['number'] for k, v in prev_by_key.items()}}


# ---------------------------------------------------------------- operator resolutions
def _path(config, meeting_id):
    return storage.meeting_dir(config, meeting_id) / LOG_NAME


def load_log(config, meeting_id):
    path = _path(config, meeting_id)
    if not path.is_file():
        return []
    entries = []
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return entries


def _resolutions(entries):
    state = {}
    for entry in entries:
        key = (entry.get('agenda_sha256'), entry.get('displayed_number'))
        if entry.get('action') == 'clear':
            state.pop(key, None)
        elif entry.get('action') in ('match', 'new_item'):
            state[key] = entry
    return state


def resolve(config, meeting_id):
    """Identities for every processed agenda version, oldest first.

    Returns {'versions': [{agenda_sha256, document_version_id, filename, latest_run_id, baseline,
    items: [{number, item_version_id, item_key, mapping_status, basis, previous_number, candidates,
    title, start_page, end_page, status}], removed: [...]}], 'by_version': {sha: {number: item}},
    'keys': {item_key: {...latest appearance...}}}"""
    versions = agenda_versions(config, meeting_id)
    resolutions = _resolutions(load_log(config, meeting_id))
    out, by_version, keys = [], {}, {}
    previous = None
    for index, version in enumerate(versions):
        multi = len(versions) > 1
        _, items = run_items(config, meeting_id, version['latest_run_id'], fingerprints=multi)
        sha = version['agenda_sha256']
        resolved = []
        if previous is None:
            for item in items:
                resolved.append({**item, 'item_key': item_key(meeting_id, sha, item['number']),
                                 'mapping_status': 'baseline', 'basis': 'baseline_agenda_version',
                                 'previous_number': None, 'candidates': []})
            removed = []
        else:
            prev_items = [{'key': i['item_key'], 'number': i['number'], 'title': i['title'],
                           'parent_item': i['parent_item'], 'fingerprint': i['fingerprint']}
                          for i in previous['items'] if i['item_key']]
            mapped = map_versions(prev_items, items)
            removed = mapped['removed']
            for item, mapping in zip(items, mapped['mappings']):
                key, status = mapping['key'], mapping['status']
                operator = resolutions.get((sha, item['number']))
                if operator and status in ('ambiguous', 'added'):
                    if operator['action'] == 'match' and operator.get('item_key') in {p['key'] for p in prev_items}:
                        key, status = operator['item_key'], 'operator_matched'
                    elif operator['action'] == 'new_item':
                        key, status = item_key(meeting_id, sha, item['number']), 'operator_new_item'
                elif status == 'added':
                    key = item_key(meeting_id, sha, item['number'])
                resolved.append({**item, 'item_key': key, 'mapping_status': status, 'basis': mapping['basis'],
                                 'previous_number': mapping['previous_number'], 'candidates': mapping['candidates'],
                                 'operator_resolution': operator['entry_id'] if operator else None})
            used = {i['item_key'] for i in resolved if i['item_key']}
            pending = {k for i in resolved if i['mapping_status'] == 'ambiguous' for k in i['candidates']}
            removed = [{**r, 'status': 'ambiguous' if r['key'] in pending else 'removed'}
                       for r in removed if r['key'] not in used]
        for item in resolved:
            item['item_version_id'] = item_version_id(sha, item['number'])
            if item['item_key']:
                keys[item['item_key']] = {'item_key': item['item_key'], 'displayed_number': item['number'],
                                          'title': item['title'], 'agenda_sha256': sha,
                                          'item_version_id': item['item_version_id']}
        entry = {**version, 'baseline': index == 0, 'items': resolved, 'removed': removed}
        out.append(entry)
        by_version[sha] = {i['number']: i for i in resolved}
        previous = entry
    return {'versions': out, 'by_version': by_version, 'keys': keys}


def record(config, meeting_id, payload):
    """Operator resolution of an ambiguous (or added) mapping in a later agenda version.
    payload: action match|new_item|clear, agenda_sha256, displayed_number, item_key (for match), note."""
    action = payload.get('action')
    if action not in ('match', 'new_item', 'clear'):
        raise WorkbenchError('invalid_action', 'Action must be match, new_item or clear', 400)
    note = payload.get('note') if isinstance(payload.get('note'), str) else ''
    note = note.strip()
    if len(note) > 2000 or any(ord(c) < 32 and c not in '\n\t' for c in note):
        raise WorkbenchError('invalid_note', 'Note must be at most 2000 characters without control characters', 400)
    if action != 'clear' and len(note) < 3:
        raise WorkbenchError('evidence_required', 'Describe the evidence for this identity decision', 400)
    with _lock:
        state = resolve(config, meeting_id)
        sha, number = payload.get('agenda_sha256'), payload.get('displayed_number')
        version = next((v for v in state['versions'] if v['agenda_sha256'] == sha), None)
        if version is None or version['baseline']:
            raise WorkbenchError('version_not_found', 'Choose a later processed agenda version', 404)
        item = next((i for i in version['items'] if i['number'] == number), None)
        if item is None:
            raise WorkbenchError('item_not_found', 'Item not found in this agenda version', 404)
        if action == 'clear':
            if not item.get('operator_resolution'):
                raise WorkbenchError('nothing_to_clear', 'This item has no identity decision to clear', 409)
        elif item['mapping_status'] not in ('ambiguous', 'added', 'operator_matched', 'operator_new_item'):
            raise WorkbenchError('not_ambiguous', 'Only ambiguous or added items need an identity decision', 409)
        if action == 'match':
            index = state['versions'].index(version)
            previous_keys = {i['item_key'] for i in state['versions'][index - 1]['items'] if i['item_key']}
            if payload.get('item_key') not in previous_keys:
                raise WorkbenchError('item_not_found', 'Choose an item of the previous agenda version', 404)
            used = {i['item_key'] for i in version['items'] if i['item_key'] and i['number'] != number}
            if payload['item_key'] in used:
                raise WorkbenchError('identity_in_use', 'That identity is already mapped to another item', 409)
        entry = {'schema': 'civic-records-index/workbench-item-identity', 'schema_version': '1.0',
                 'entry_id': new_id('identity'), 'recorded_at': timestamp(), 'action': action,
                 'agenda_sha256': sha, 'displayed_number': number,
                 'item_key': payload.get('item_key') if action == 'match' else None, 'note': note,
                 'operator': (' '.join(payload['operator'].split())[:80] or None)
                 if isinstance(payload.get('operator'), str) else None}
        with _path(config, meeting_id).open('a', encoding='utf-8', newline='\n') as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
    return entry
