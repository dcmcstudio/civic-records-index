"""Operator review decisions about item <-> supporting-document associations.

Decisions are appended to <meeting>/reviews.jsonl and never rewrite processor manifests or earlier
decisions. The current state of an association is its latest decision. An operator confirmation
is a local research judgement: it is recorded as `operator_confirmed`, never as verified or
publishable information.
"""
from __future__ import annotations

import json
import os
import threading

from apps.workbench import storage, workspace
from apps.workbench.storage import ITEM_NUMBER, WorkbenchError, new_id, timestamp

DECISIONS = {
    'confirm': 'operator_confirmed',
    'reject': 'operator_rejected',
    'associate': 'operator_associated',
    'clear': 'unreviewed',
}
NEEDS_EVIDENCE = ('confirm', 'associate')
MAX_NOTE = 2000
_lock = threading.Lock()


def _path(config, meeting_id):
    return storage.meeting_dir(config, meeting_id) / 'reviews.jsonl'


def load_decisions(config, meeting_id):
    path = _path(config, meeting_id)
    if not path.is_file():
        return []
    decisions = []
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            line = line.strip()
            if line:
                try:
                    decisions.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # a torn final line is ignored, never repaired in place
    return decisions


def association_key(item, document_sha256):
    return f'{item}|{document_sha256}'


def current_state(config, meeting_id):
    state = {}
    for decision in load_decisions(config, meeting_id):
        state[decision['association_key']] = decision
    return state


def _note(value):
    note = (value or '').strip() if isinstance(value, str) else ''
    if len(note) > MAX_NOTE:
        raise WorkbenchError('invalid_note', f'Evidence note must be at most {MAX_NOTE} characters', 400)
    if any(ord(c) < 32 and c not in '\n\t' for c in note):
        raise WorkbenchError('invalid_note', 'Evidence note contains control characters', 400)
    return note


def record(config, meeting_id, payload):
    """Validate and append one decision. payload: action, run_id, item, document (filename),
    evidence_note, source_page (original agenda page), operator (optional label)."""
    action = payload.get('action')
    if action not in DECISIONS:
        raise WorkbenchError('invalid_action', 'Action must be confirm, reject, associate or clear', 400)
    run_id = payload.get('run_id')
    manifest = workspace.load_manifest(config, meeting_id, run_id)
    item = payload.get('item')
    if not isinstance(item, str) or not ITEM_NUMBER.fullmatch(item):
        raise WorkbenchError('invalid_item', 'Invalid item number', 400)
    detected = {i['item'] for i in manifest.get('items', [])} | {i['item'] for i in manifest.get('skipped', [])} \
        | {i['item'] for i in manifest.get('failed', [])}
    if item not in detected:
        raise WorkbenchError('item_not_found', 'Item not found in this run', 404)
    filename = payload.get('document')
    storage.validate_source_filename(filename)
    documents = {d['filename']: d for d in storage.load_sources(config, meeting_id)}
    doc = documents.get(filename)
    if doc is None:
        raise WorkbenchError('document_not_found', 'Document not found in this meeting', 404)
    if doc['role'] != 'supporting':
        raise WorkbenchError('invalid_document_role', 'Only supporting documents can be associated with items', 400)
    note = _note(payload.get('evidence_note'))
    page = payload.get('source_page')
    if page in ('', None):
        page = None
    else:
        try:
            page = int(page)
        except (TypeError, ValueError):
            raise WorkbenchError('invalid_source_page', 'Source page must be a whole number', 400) from None
        agenda_pages = manifest.get('source', {}).get('pages') or 0
        if not 1 <= page <= agenda_pages:
            raise WorkbenchError('invalid_source_page', f'Source page must be within 1-{agenda_pages} of the agenda', 400)
    if action in NEEDS_EVIDENCE and (len(note) < 3 or page is None):
        raise WorkbenchError('evidence_required',
                             'Confirming or associating requires an evidence note and the original agenda page', 400)
    candidates = [c for i in manifest.get('items', []) if i['item'] == item
                  for c in _item_candidates(config, meeting_id, run_id, item) if c['filename'] == filename]
    if action == 'confirm' and not candidates:
        raise WorkbenchError('not_a_candidate', 'Only a processor candidate can be confirmed; use a manual '
                             'association for this item and document', 400)
    operator = payload.get('operator')
    operator = ' '.join(operator.split())[:80] if isinstance(operator, str) else None
    entry = {'schema': 'civic-records-index/workbench-review', 'schema_version': '1.0',
             'review_id': new_id('review'), 'recorded_at': timestamp(), 'run_id': run_id,
             'association_key': association_key(item, doc['sha256']), 'item': item,
             'document': {'filename': filename, 'sha256': doc['sha256'], 'source_url': doc.get('source_url')},
             'action': action, 'state': DECISIONS[action],
             'basis': 'processor_candidate' if candidates else 'manual',
             'processor_candidate': candidates[0] if candidates else None,
             'evidence_note': note, 'source_page': page, 'page_reference': 'agenda_physical_1_based',
             'operator': operator or None,
             'publication_status': 'not_verified_not_for_publication'}
    with _lock:  # the latest decision is read and the new one appended under one lock
        previous = current_state(config, meeting_id).get(entry['association_key'])
        if action == 'clear' and (previous is None or previous['state'] == 'unreviewed'):
            raise WorkbenchError('nothing_to_clear', 'This item and document have no decision to clear', 409)
        entry['supersedes_review_id'] = previous['review_id'] if previous else None
        line = json.dumps(entry, ensure_ascii=False) + '\n'
        with _path(config, meeting_id).open('a', encoding='utf-8', newline='\n') as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
    return entry


def _item_candidates(config, meeting_id, run_id, item):
    try:
        return workspace.item_detail(config, meeting_id, run_id, item)['metadata'].get('external_candidates', [])
    except WorkbenchError:
        return []


def overview(config, meeting_id, run_id):
    """Processor candidates and supporting documents joined with operator decisions."""
    manifest = workspace.load_manifest(config, meeting_id, run_id)
    state = current_state(config, meeting_id)
    documents = {d['filename']: d for d in storage.load_sources(config, meeting_id) if d['role'] == 'supporting'}
    candidates = []
    for item in manifest.get('items', []):
        if not item.get('external_candidates'):
            continue
        for candidate in _item_candidates(config, meeting_id, run_id, item['item']):
            doc = documents.get(candidate['filename'])
            sha = doc['sha256'] if doc else candidate.get('sha256')
            decision = state.get(association_key(item['item'], sha))
            candidates.append({'item': item['item'], 'item_title': item.get('title'), **candidate,
                               'decision': decision, 'state': decision['state'] if decision else 'unreviewed'})
    candidate_keys = {association_key(c['item'], c['sha256']) for c in candidates}
    manual = [d for key, d in state.items() if key not in candidate_keys and d['state'] != 'unreviewed']
    associated_docs = {d['document']['sha256'] for d in state.values()
                       if d['state'] in ('operator_confirmed', 'operator_associated')}
    unassociated = [{'filename': d['filename'], 'sha256': d['sha256'], 'pages': d.get('pages'),
                     'source_url': d.get('source_url')} for d in documents.values() if d['sha256'] not in associated_docs]
    unresolved = [c for c in candidates if c['state'] == 'unreviewed']
    return {'candidates': candidates, 'manual_associations': manual, 'unassociated_documents': unassociated,
            'decisions': {key: d for key, d in state.items() if d['state'] != 'unreviewed'},
            'unresolved_candidates': unresolved,
            'unresolved_appendix_declarations': manifest.get('unresolved_appendix_declarations', []),
            'counts': {'candidates': len(candidates), 'unresolved_candidates': len(unresolved),
                       'confirmed': sum(d['state'] == 'operator_confirmed' for d in state.values()),
                       'rejected': sum(d['state'] == 'operator_rejected' for d in state.values()),
                       'manual': sum(d['state'] == 'operator_associated' for d in state.values()),
                       'unassociated_documents': len(unassociated)}}


def confirmed_for_items(config, meeting_id, items):
    """Latest confirmed or manually associated decisions for the given item numbers."""
    wanted = set(items)
    return [d for d in current_state(config, meeting_id).values()
            if d['item'] in wanted and d['state'] in ('operator_confirmed', 'operator_associated')]
