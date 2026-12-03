"""Operator review decisions: item <-> supporting-document associations and appendix declarations.

Decisions are appended to <meeting>/reviews.jsonl and never rewrite processor manifests or earlier
decisions. Two kinds of entries share the log (entries written before `kind` existed are
associations):

- `association`: an item and a supporting document (confirm / reject / associate / clear);
- `appendix_declaration`: how an appendix the item's report declares, but which the processor could
  not match, was resolved (resolve_embedded / resolve_supporting / dismiss / clear).

The current state of a pair or declaration is its latest decision. Processor manifests keep their
original findings (`needs_review`, `unreviewed`); the *effective* status shown to the operator is
derived here from those findings plus the log. An operator confirmation is a local research
judgement: it is recorded as `operator_confirmed`, never as verified or publishable information.
"""
from __future__ import annotations

import json
import os
import re
import threading

from apps.workbench import storage, workspace
from apps.workbench.storage import ATTACHMENT_FOLDER, ITEM_NUMBER, WorkbenchError, new_id, timestamp

DECISIONS = {
    'confirm': 'operator_confirmed',
    'reject': 'operator_rejected',
    'associate': 'operator_associated',
    'clear': 'unreviewed',
}
NEEDS_EVIDENCE = ('confirm', 'associate')
ACTIVE_STATES = ('operator_confirmed', 'operator_associated')
# Effective attachment-association status shown everywhere in the interface and in exports.
ASSOCIATION_STATUS = {'unreviewed': 'unresolved', 'operator_confirmed': 'confirmed',
                      'operator_associated': 'manually_associated', 'operator_rejected': 'rejected'}

ASSOCIATION = 'association'
DECLARATION = 'appendix_declaration'
DECLARATION_ACTIONS = {
    'resolve_embedded': 'operator_resolved_embedded',
    'resolve_supporting': 'operator_resolved_supporting',
    'dismiss': 'operator_dismissed',
    'clear': 'unresolved',
}
DECLARATION_STATUS = {'unresolved': 'unresolved', 'operator_resolved_embedded': 'resolved_embedded',
                      'operator_resolved_supporting': 'resolved_supporting', 'operator_dismissed': 'dismissed'}
APPENDIX_LETTER = re.compile(r'^[A-Z]$')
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


def entry_kind(entry):
    return entry.get('kind') or ASSOCIATION


def association_key(item, document_sha256):
    return f'{item}|{document_sha256}'


def declaration_key(item, appendix):
    return f'declaration|{item}|{appendix}'


def current_state(config, meeting_id, decisions=None):
    """Latest association decision per item|document (declaration entries excluded)."""
    state = {}
    for decision in load_decisions(config, meeting_id) if decisions is None else decisions:
        if entry_kind(decision) == ASSOCIATION:
            state[decision['association_key']] = decision
    return state


def declaration_state(config, meeting_id, decisions=None):
    """Latest appendix-declaration decision per item|appendix."""
    state = {}
    for decision in load_decisions(config, meeting_id) if decisions is None else decisions:
        if entry_kind(decision) == DECLARATION:
            state[decision['declaration_key']] = decision
    return state


def association_status(decision):
    """Effective status of an item/document pair: unresolved, confirmed, manually_associated or rejected."""
    return ASSOCIATION_STATUS.get(decision['state'], 'unresolved') if decision else 'unresolved'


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
    if payload.get('kind') == DECLARATION:
        return record_declaration(config, meeting_id, payload)
    if payload.get('kind') not in (None, '', ASSOCIATION):
        raise WorkbenchError('invalid_kind', 'Kind must be association or appendix_declaration', 400)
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
    page = _page(payload.get('source_page'), manifest)
    if action in NEEDS_EVIDENCE and (len(note) < 3 or page is None):
        raise WorkbenchError('evidence_required',
                             'Confirming or associating requires an evidence note and the original agenda page', 400)
    candidates = [c for i in manifest.get('items', []) if i['item'] == item
                  for c in _item_candidates(config, meeting_id, run_id, item) if c['filename'] == filename]
    if action == 'confirm' and not candidates:
        raise WorkbenchError('not_a_candidate', 'Only a processor candidate can be confirmed; use a manual '
                             'association for this item and document', 400)
    appendix, declaration = payload.get('appendix') or None, None
    if appendix is not None:  # also resolve the item's unmatched appendix declaration with this document
        if action not in NEEDS_EVIDENCE:
            raise WorkbenchError('invalid_appendix', 'An appendix can be resolved only by confirming or associating', 400)
        declaration, _ = _declaration(config, meeting_id, run_id, manifest, item, appendix)
    operator = _operator(payload.get('operator'))
    entry = {'schema': 'civic-records-index/workbench-review', 'schema_version': '1.1', 'kind': ASSOCIATION,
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
        entries = [entry]
        if appendix is not None:
            prior = declaration_state(config, meeting_id).get(declaration_key(item, appendix))
            entries.append(_declaration_entry(
                run_id, item, appendix, 'resolve_supporting', note, page, entry['operator'], prior,
                document=entry['document'], association_review_id=entry['review_id'], declaration=declaration))
            entry['resolves_appendix'] = appendix
        _append(config, meeting_id, entries)
    return entry


def _append(config, meeting_id, entries):
    """Append whole lines and fsync. Caller holds _lock."""
    text = ''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in entries)
    with _path(config, meeting_id).open('a', encoding='utf-8', newline='\n') as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())


def _page(value, manifest):
    if value in ('', None):
        return None
    try:
        page = int(value)
    except (TypeError, ValueError):
        raise WorkbenchError('invalid_source_page', 'Source page must be a whole number', 400) from None
    agenda_pages = manifest.get('source', {}).get('pages') or 0
    if not 1 <= page <= agenda_pages:
        raise WorkbenchError('invalid_source_page', f'Source page must be within 1-{agenda_pages} of the agenda', 400)
    return page


def _operator(value):
    return (' '.join(value.split())[:80] or None) if isinstance(value, str) else None


def _declaration(config, meeting_id, run_id, manifest, item, appendix):
    """The processor's unresolved declaration for item/appendix in this run, and the item metadata."""
    if not isinstance(appendix, str) or not APPENDIX_LETTER.fullmatch(appendix):
        raise WorkbenchError('invalid_appendix', 'Appendix must be a single capital letter', 400)
    if not isinstance(item, str) or not ITEM_NUMBER.fullmatch(item):
        raise WorkbenchError('invalid_item', 'Invalid item number', 400)
    if item not in {i['item'] for i in manifest.get('items', [])}:
        raise WorkbenchError('item_not_found', 'Item has no exported package in this run', 404)
    meta = workspace.item_detail(config, meeting_id, run_id, item)['metadata']
    declaration = next((d for d in meta.get('unresolved_appendix_declarations', []) if d.get('appendix') == appendix),
                       None)
    if declaration is None:
        raise WorkbenchError('declaration_not_found',
                             f'Item {item} has no unresolved Appendix {appendix} declaration in this run', 404)
    return declaration, meta


def _declaration_entry(run_id, item, appendix, action, note, page, operator, previous, *, document=None,
                       attachment=None, association_review_id=None, declaration=None):
    return {'schema': 'civic-records-index/workbench-review', 'schema_version': '1.1', 'kind': DECLARATION,
            'review_id': new_id('review'), 'recorded_at': timestamp(), 'run_id': run_id,
            'declaration_key': declaration_key(item, appendix), 'item': item, 'appendix': appendix,
            'action': action, 'state': DECLARATION_ACTIONS[action],
            'embedded_attachment': attachment, 'document': document,
            'association_review_id': association_review_id,
            'processor_declaration': declaration,
            'evidence_note': note, 'source_page': page, 'page_reference': 'agenda_physical_1_based',
            'operator': operator, 'publication_status': 'not_verified_not_for_publication',
            'supersedes_review_id': previous['review_id'] if previous else None}


def record_declaration(config, meeting_id, payload):
    """Resolve (or dismiss, or clear) an appendix declaration the processor could not match.
    payload: kind=appendix_declaration, action, run_id, item, appendix, attachment (embedded folder,
    for resolve_embedded), document (supporting filename, for resolve_supporting), evidence_note,
    source_page, operator."""
    action = payload.get('action')
    if action not in DECLARATION_ACTIONS:
        raise WorkbenchError('invalid_action',
                             'Action must be resolve_embedded, resolve_supporting, dismiss or clear', 400)
    run_id = payload.get('run_id')
    manifest = workspace.load_manifest(config, meeting_id, run_id)
    item, appendix = payload.get('item'), payload.get('appendix')
    declaration, meta = _declaration(config, meeting_id, run_id, manifest, item, appendix)
    note = _note(payload.get('evidence_note'))
    page = _page(payload.get('source_page'), manifest)
    if action in ('resolve_embedded', 'resolve_supporting') and (len(note) < 3 or page is None):
        raise WorkbenchError('evidence_required',
                             'Resolving a declaration requires an evidence note and the original agenda page', 400)
    if action == 'dismiss' and len(note) < 3:
        raise WorkbenchError('evidence_required', 'Dismissing a declaration requires an evidence note', 400)
    attachment = document = None
    if action == 'resolve_embedded':
        folder = payload.get('attachment')
        record_ = next((a for a in meta.get('embedded_attachments', []) if a.get('folder') == folder), None)
        if not isinstance(folder, str) or not ATTACHMENT_FOLDER.fullmatch(folder) or record_ is None:
            raise WorkbenchError('attachment_not_found', f'Item {item} has no such embedded attachment', 404)
        attachment = {'folder': folder, 'title': record_.get('title'), 'start_page': record_.get('start_page'),
                      'end_page': record_.get('end_page'), 'pdf_sha256': record_.get('pdf_sha256')}
    if action == 'resolve_supporting':
        filename = payload.get('document')
        storage.validate_source_filename(filename)
        doc = next((d for d in storage.load_sources(config, meeting_id) if d['filename'] == filename), None)
        if doc is None:
            raise WorkbenchError('document_not_found', 'Document not found in this meeting', 404)
        if doc['role'] != 'supporting':
            raise WorkbenchError('invalid_document_role', 'Only supporting documents can resolve a declaration', 400)
        document = {'filename': filename, 'sha256': doc['sha256'], 'source_url': doc.get('source_url')}
    with _lock:
        decisions = load_decisions(config, meeting_id)
        previous = declaration_state(config, meeting_id, decisions).get(declaration_key(item, appendix))
        if action == 'clear' and (previous is None or previous['state'] == 'unresolved'):
            raise WorkbenchError('nothing_to_clear', 'This declaration has no decision to clear', 409)
        association_id = None
        if document is not None:
            association = current_state(config, meeting_id, decisions).get(association_key(item, document['sha256']))
            if association is None or association['state'] not in ACTIVE_STATES:
                raise WorkbenchError('association_required',
                                     'Confirm or associate this document with the item first (or resolve the '
                                     'declaration from the association dialog)', 409)
            association_id = association['review_id']
        entry = _declaration_entry(run_id, item, appendix, action, note, page, _operator(payload.get('operator')),
                                   previous, document=document, attachment=attachment,
                                   association_review_id=association_id, declaration=declaration)
        _append(config, meeting_id, [entry])
    return entry


def _item_candidates(config, meeting_id, run_id, item):
    try:
        return workspace.item_detail(config, meeting_id, run_id, item)['metadata'].get('external_candidates', [])
    except WorkbenchError:
        return []


_DECLARATION_PREFIX = re.compile(r'^\s*Appendix\s+[A-Z]\s*[-\u2013\u2014:]\s*', re.I)
_STOP_WORDS = frozenset('a an and as at by for from in of on or the to with'.split())


def _words(text):
    return re.findall(r'[a-z0-9]+', str(text or '').lower())


def suggest_embedded(declaration, attachments):
    """Deterministic hints: embedded attachments of the same item whose outline title appears in the
    declaration text (e.g. a bookmark titled without its "Appendix B" prefix). Hints only; never
    applied without an operator decision. Titles and declarations are untrusted text."""
    body = _words(_DECLARATION_PREFIX.sub('', declaration.get('declaration') or ''))
    padded = f" {' '.join(body)} "
    body_words = set(body) - _STOP_WORDS
    hints = []
    for att in attachments:
        words = _words(att.get('title'))
        significant = set(words) - _STOP_WORDS
        if len(significant) < 2:
            continue
        if f" {' '.join(words)} " in padded:
            basis, score = 'attachment_title_in_declaration', 1.0
        else:
            score = round(len(significant & body_words) / len(significant), 2)
            if score < 0.75:
                continue
            basis = 'attachment_title_word_overlap'
        hints.append({'folder': att.get('folder'), 'title': att.get('title'), 'start_page': att.get('start_page'),
                      'end_page': att.get('end_page'), 'basis': basis, 'score': score})
    return sorted(hints, key=lambda h: (-h['score'], h['start_page'] or 0))


def declaration_status(decision, associations):
    """Effective declaration status. A resolution by a supporting document lapses (back to
    unresolved) when that item/document association is no longer confirmed or associated."""
    if decision is None:
        return 'unresolved', None
    status = DECLARATION_STATUS.get(decision['state'], 'unresolved')
    if status == 'resolved_supporting':
        doc = decision.get('document') or {}
        association = associations.get(association_key(decision['item'], doc.get('sha256')))
        if association is None or association['state'] not in ACTIVE_STATES:
            return 'unresolved', 'supporting_association_no_longer_active'
    return status, None


def _research_items(config, meeting_id):
    from apps.workbench import exports  # local import: exports imports this module
    seen = {}
    for export in exports.list_exports(config, meeting_id):
        for item in export.get('items', []):
            seen.setdefault(item, []).append(export['export_id'])
    return seen


def overview(config, meeting_id, run_id):
    """Processor findings joined with operator decisions into effective review statuses.

    Processor findings are passed through unchanged (`processor_status`); every status the interface
    shows comes from the effective fields (`attachment_status`, `declaration_status`, `items`)."""
    manifest = workspace.load_manifest(config, meeting_id, run_id)
    decisions = load_decisions(config, meeting_id)
    state = current_state(config, meeting_id, decisions)
    dstate = declaration_state(config, meeting_id, decisions)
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
                               'processor_status': candidate.get('status'),
                               'decision': decision, 'state': decision['state'] if decision else 'unreviewed',
                               'attachment_status': association_status(decision)})
    candidate_keys = {association_key(c['item'], c['sha256']) for c in candidates}
    manual = [{**d, 'attachment_status': association_status(d)} for key, d in state.items()
              if key not in candidate_keys and d['state'] != 'unreviewed']
    associated_docs = {d['document']['sha256'] for d in state.values() if d['state'] in ACTIVE_STATES}
    unassociated = [{'filename': d['filename'], 'sha256': d['sha256'], 'pages': d.get('pages'),
                     'source_url': d.get('source_url')} for d in documents.values() if d['sha256'] not in associated_docs]
    exported = {i['item']: i for i in manifest.get('items', [])}
    declarations = []
    for entry in manifest.get('unresolved_appendix_declarations', []):
        number, letter = entry.get('item'), entry.get('appendix')
        decision = dstate.get(declaration_key(number, letter))
        status, lapsed = declaration_status(decision, state)
        attachments = []
        if number in exported:
            try:
                attachments = workspace.item_detail(config, meeting_id, run_id, number)['metadata'].get(
                    'embedded_attachments', [])
            except WorkbenchError:
                attachments = []
        declarations.append({**entry, 'processor_status': entry.get('status'), 'declaration_status': status,
                             'lapsed_reason': lapsed, 'decision': decision,
                             'suggestions': suggest_embedded(entry, attachments) if status == 'unresolved' else []})
    unresolved = [c for c in candidates if c['attachment_status'] == 'unresolved']
    unresolved_declarations = [d for d in declarations if d['declaration_status'] == 'unresolved']

    research = _research_items(config, meeting_id)
    items = {}
    for number, item in exported.items():
        mine = [c for c in candidates if c['item'] == number]
        pairs = [d for d in state.values() if d['item'] == number and d['state'] != 'unreviewed']
        decls = [d for d in declarations if d['item'] == number]
        open_candidates = sum(c['attachment_status'] == 'unresolved' for c in mine)
        open_declarations = sum(d['declaration_status'] == 'unresolved' for d in decls)
        reviewable = len(mine) + len(decls)
        items[number] = {
            'attachment_review': ('not_applicable' if not reviewable and not pairs
                                  else 'unresolved' if open_candidates + open_declarations else 'reviewed'),
            'unresolved': open_candidates + open_declarations,
            'candidates': len(mine), 'unresolved_candidates': open_candidates,
            'confirmed': sum(d['state'] == 'operator_confirmed' for d in pairs),
            'manually_associated': sum(d['state'] == 'operator_associated' for d in pairs),
            'rejected': sum(d['state'] == 'operator_rejected' for d in pairs),
            'declarations': len(decls), 'unresolved_declarations': open_declarations,
            'resolved_declarations': sum(d['declaration_status'].startswith('resolved') for d in decls),
            'dismissed_declarations': sum(d['declaration_status'] == 'dismissed' for d in decls),
            # Boundaries/extraction: no operator review exists yet; the processor value is shown as is.
            'extraction_review': item.get('review_status') or 'unreviewed',
            'research_review': 'exported_unverified' if number in research else 'not_exported',
            'research_exports': research.get(number, [])[:20]}
    return {'candidates': candidates, 'manual_associations': manual, 'unassociated_documents': unassociated,
            'decisions': {key: d for key, d in state.items() if d['state'] != 'unreviewed'},
            'unresolved_candidates': unresolved,
            'appendix_declarations': declarations,
            'unresolved_appendix_declarations': unresolved_declarations,
            'items': items,
            'counts': {'candidates': len(candidates), 'unresolved_candidates': len(unresolved),
                       'confirmed': sum(d['state'] == 'operator_confirmed' for d in state.values()),
                       'rejected': sum(d['state'] == 'operator_rejected' for d in state.values()),
                       'manual': sum(d['state'] == 'operator_associated' for d in state.values()),
                       'unassociated_documents': len(unassociated),
                       'declarations': len(declarations),
                       'unresolved_declarations': len(unresolved_declarations),
                       'outstanding': len(unresolved) + len(unresolved_declarations) + len(unassociated)}}


def item_history(config, meeting_id, item):
    """Every log entry (both kinds) for one item, oldest first: the append-only audit trail."""
    return [d for d in load_decisions(config, meeting_id) if d.get('item') == item]


def confirmed_for_items(config, meeting_id, items):
    """Latest confirmed or manually associated decisions for the given item numbers."""
    wanted = set(items)
    return [d for d in current_state(config, meeting_id).values()
            if d['item'] in wanted and d['state'] in ACTIVE_STATES]
