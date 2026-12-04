"""Logical documents, document versions and manual source checks for a meeting.

Every file in the source register (sources.json) is one immutable *document version*, identified by
its content: `dv-<first 16 hex of its SHA-256>`. A *logical document* groups versions; by default each
registered file is its own logical document (`doc-<first 16 hex of the SHA-256 of its first version>`).
Version relationships, research roles, publication dates and manual source checks are operator
statements kept in an append-only log beside the register:

    <meeting>/document-versions.jsonl

Nothing is inferred silently: a shared official URL or file name between two versions is reported as
a *hint* (`release_hints`) and becomes a version relationship only when the operator declares it. A
consolidated agenda does not supersede anything unless the operator says so. Missing publication
dates, discovery times and URLs stay `null` (unknown). sources.json, the source PDFs and processor
runs are never rewritten by this module.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading

from apps.workbench import storage
from apps.workbench.storage import WorkbenchError, new_id, timestamp

LOG_NAME = 'document-versions.jsonl'
RESEARCH_ROLES = ('original_agenda', 'consolidated_agenda', 'revised_agenda', 'staff_report', 'supporting_attachment',
                  'supplementary_correspondence', 'presentation', 'replacement_document', 'meeting_minutes',
                  'official_decision_record', 'recorded_vote')
OUTCOME_ROLES = ('meeting_minutes', 'official_decision_record', 'recorded_vote')
AGENDA_ROLES = ('original_agenda', 'consolidated_agenda', 'revised_agenda')
DEFAULT_ROLE = {'primary_agenda': 'original_agenda', 'consolidated_agenda': 'consolidated_agenda',
                'supporting': 'supporting_attachment'}
RELATIONSHIPS = ('supersedes', 'supplements')
VERIFICATION = ('unverified', 'operator_checked_against_official_source')
CHECK_RESULTS = ('no_new_releases_found', 'new_releases_found', 'check_incomplete')
VERSION_ID = re.compile(r'^dv-[0-9a-f]{16}$')
MAX_NOTE = 2000
_lock = threading.Lock()


def version_id(sha256):
    return f'dv-{sha256[:16]}'


def default_document_id(sha256):
    return f'doc-{sha256[:16]}'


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
                    continue  # a torn final line is ignored, never repaired in place
    return entries


def _append(config, meeting_id, entry):
    with _path(config, meeting_id).open('a', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def _note(value, required=False):
    note = value.strip() if isinstance(value, str) else ''
    if len(note) > MAX_NOTE or any(ord(c) < 32 and c not in '\n\t' for c in note):
        raise WorkbenchError('invalid_note', f'Note must be at most {MAX_NOTE} characters without control characters', 400)
    if required and len(note) < 3:
        raise WorkbenchError('evidence_required', 'A note describing the basis is required', 400)
    return note


def _optional_date(value, field):
    if value in (None, ''):
        return None
    try:
        return dt.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise WorkbenchError('invalid_date', f'{field} must be YYYY-MM-DD or empty (unknown)', 400, field=field) from None


def _optional_datetime(value, field):
    if value in (None, ''):
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        raise WorkbenchError('invalid_date', f'{field} must be an ISO date-time or empty (unknown)', 400,
                             field=field) from None
    if parsed.tzinfo is None:
        raise WorkbenchError('invalid_date', f'{field} needs a time zone (e.g. Z)', 400, field=field)
    return parsed.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _operator(value):
    return (' '.join(value.split())[:80] or None) if isinstance(value, str) else None


# ---------------------------------------------------------------- register (derived, read-only)
def build_register(documents, entries):
    """Pure function: source register + version log -> logical documents and versions."""
    versions = {}
    for doc in documents:
        vid = version_id(doc['sha256'])
        versions[vid] = {
            'document_version_id': vid, 'document_id': default_document_id(doc['sha256']),
            'filename': doc['filename'], 'original_filename': doc['filename'], 'workbench_role': doc['role'],
            'research_role': DEFAULT_ROLE.get(doc['role'], 'supporting_attachment'), 'sha256': doc['sha256'],
            'pages': doc.get('pages'), 'bytes': doc.get('bytes'), 'source_url': doc.get('source_url'),
            'publication_date': None, 'discovered_at': None, 'ingested_at': doc.get('added_at'),
            'version_of': None, 'relationship': None, 'supersession_status': 'current', 'superseded_by': [],
            'supplemented_by': [], 'source_verification_status': 'unverified', 'decisions': []}
    checks = []
    for entry in entries:
        action = entry.get('action')
        if action == 'source_check':
            checks.append(entry)
            continue
        target = versions.get(entry.get('document_version_id'))
        if target is None:
            continue
        target['decisions'].append(entry.get('entry_id'))
        if action == 'set_metadata':
            for key in ('research_role', 'publication_date', 'discovered_at', 'source_verification_status',
                        'original_filename'):
                if key in entry.get('values', {}):
                    target[key] = entry['values'][key]
        elif action == 'declare_version':
            previous = versions.get(entry.get('version_of'))
            if previous is None:
                continue
            target['version_of'] = previous['document_version_id']
            target['relationship'] = entry.get('relationship')
        elif action == 'clear_version':
            target['version_of'] = target['relationship'] = None
    # Resolve logical documents and supersession after all statements are applied (order-independent).
    for vid, version in versions.items():
        seen, root = {vid}, version
        while root['version_of'] and root['version_of'] in versions and root['version_of'] not in seen:
            seen.add(root['version_of'])
            root = versions[root['version_of']]
        version['document_id'] = default_document_id(root['sha256'])
    for vid, version in versions.items():
        previous = versions.get(version['version_of'])
        if previous is None:
            continue
        if version['relationship'] == 'supersedes':
            previous['superseded_by'].append(vid)
            previous['supersession_status'] = 'superseded'
        elif version['relationship'] == 'supplements':
            previous['supplemented_by'].append(vid)
    by_doc = {}
    # ingested_at has one-second resolution; the stable sort keeps source-register (ingestion) order on ties.
    for version in sorted(versions.values(), key=lambda v: v['ingested_at'] or ''):
        by_doc.setdefault(version['document_id'], []).append(version)
    logical = [{'document_id': doc_id, 'research_role': group[-1]['research_role'],
                'current_versions': [v['document_version_id'] for v in group if v['supersession_status'] == 'current'],
                'versions': group} for doc_id, group in by_doc.items()]
    # Latest check date wins; on equal dates the later log entry wins.
    successful = [(c['checked_at'], index, c) for index, c in enumerate(checks) if c.get('result') != 'check_incomplete']
    last = max(successful, key=lambda t: t[:2])[2] if successful else None
    return {'documents': logical, 'versions': versions, 'source_checks': checks,
            'last_successful_source_check': last, 'release_hints': release_hints(list(versions.values()))}


def release_hints(versions):
    """Deterministic hints for versions that may be releases of the same document (shared official URL
    or shared original file name with different content) and are not yet related by the operator."""
    hints = []
    ordered = sorted(versions, key=lambda v: v['ingested_at'] or '')  # stable: register order on ties
    for index, newer in enumerate(ordered):
        for older in ordered[:index]:
            if newer['document_id'] == older['document_id']:
                continue
            reasons = []
            if newer['source_url'] and newer['source_url'] == older['source_url']:
                reasons.append('same_official_url_different_content')
            if newer['original_filename'].lower() == older['original_filename'].lower():
                reasons.append('same_original_filename_different_content')
            if reasons:
                hints.append({'document_version_id': newer['document_version_id'],
                              'possible_version_of': older['document_version_id'], 'reasons': reasons,
                              'status': 'needs_operator_decision'})
    return hints


def classify_release(versions, candidate):
    """Deterministic classification of a newly discovered file against known versions.

    candidate: {sha256, source_url, filename}. Returns one of:
    - identical_content: the same bytes are already registered (no new version);
    - possible_new_version: different bytes at a known official URL or with a known file name
      (a candidate relationship that the operator must confirm);
    - new_document: nothing comparable is registered."""
    for version in versions:
        if version['sha256'] == candidate['sha256']:
            return {'classification': 'identical_content', 'document_version_id': version['document_version_id'],
                    'document_id': version['document_id']}
    matches = []
    for version in versions:
        reasons = []
        if candidate.get('source_url') and candidate['source_url'] == version.get('source_url'):
            reasons.append('same_official_url_different_content')
        if candidate.get('filename') and candidate['filename'].lower() == (version.get('original_filename') or '').lower():
            reasons.append('same_original_filename_different_content')
        if reasons:
            matches.append({'document_version_id': version['document_version_id'], 'reasons': reasons})
    if matches:
        return {'classification': 'possible_new_version', 'candidates': matches,
                'document_version_id': version_id(candidate['sha256'])}
    return {'classification': 'new_document', 'document_version_id': version_id(candidate['sha256'])}


def register(config, meeting_id):
    return build_register(storage.load_sources(config, meeting_id), load_log(config, meeting_id))


# ---------------------------------------------------------------- operator statements
def record(config, meeting_id, payload):
    """Append one operator statement. payload.action: declare_version | clear_version | set_metadata |
    source_check."""
    action = payload.get('action')
    operator = _operator(payload.get('operator'))
    entry = {'schema': 'civic-records-index/workbench-document-version-log', 'schema_version': '1.0',
             'entry_id': new_id('dvlog'), 'recorded_at': timestamp(), 'action': action, 'operator': operator}
    with _lock:
        reg = register(config, meeting_id)
        versions = reg['versions']
        if action == 'source_check':
            entry.update(checked_at=_optional_datetime(payload.get('checked_at'), 'checked_at') or timestamp(),
                         result=payload.get('result'), note=_note(payload.get('note'), required=True),
                         method='manual_operator_check', official_source=_source(payload.get('official_source')))
            if entry['result'] not in CHECK_RESULTS:
                raise WorkbenchError('invalid_result', f'Result must be one of {", ".join(CHECK_RESULTS)}', 400)
            if entry['checked_at'] > timestamp():
                raise WorkbenchError('invalid_date', 'A source check cannot be in the future', 400)
        elif action in ('declare_version', 'clear_version', 'set_metadata'):
            vid = payload.get('document_version_id')
            if not isinstance(vid, str) or vid not in versions:
                raise WorkbenchError('version_not_found', 'Document version not found in this meeting', 404)
            entry['document_version_id'] = vid
            entry['note'] = _note(payload.get('note'), required=action == 'declare_version')
            if action == 'declare_version':
                previous = payload.get('version_of')
                if previous not in versions or previous == vid:
                    raise WorkbenchError('version_not_found', 'Choose a different registered version', 404)
                if payload.get('relationship') not in RELATIONSHIPS:
                    raise WorkbenchError('invalid_relationship', 'Relationship must be supersedes or supplements', 400)
                cursor, seen = versions[previous], {vid}
                while cursor:  # refuse cycles
                    if cursor['document_version_id'] in seen:
                        raise WorkbenchError('version_cycle', 'This would make a version its own predecessor', 409)
                    seen.add(cursor['document_version_id'])
                    cursor = versions.get(cursor['version_of'])
                entry.update(version_of=previous, relationship=payload['relationship'])
            elif action == 'clear_version':
                if not versions[vid]['version_of']:
                    raise WorkbenchError('nothing_to_clear', 'This version has no declared predecessor', 409)
            else:
                values = {}
                fields = payload.get('values') or {}
                if not isinstance(fields, dict) or not fields:
                    raise WorkbenchError('invalid_request', 'values must be a non-empty object', 400)
                for key, value in fields.items():
                    if key == 'research_role':
                        if value not in RESEARCH_ROLES:
                            raise WorkbenchError('invalid_role', 'Unknown research document role', 400)
                        values[key] = value
                    elif key == 'publication_date':
                        values[key] = _optional_date(value, key)
                    elif key == 'discovered_at':
                        values[key] = _optional_datetime(value, key)
                    elif key == 'source_verification_status':
                        if value not in VERIFICATION:
                            raise WorkbenchError('invalid_status', 'Unknown source verification status', 400)
                        if value != 'unverified' and len(entry['note']) < 3:
                            raise WorkbenchError('evidence_required', 'Describe how the source was checked', 400)
                        values[key] = value
                    elif key == 'original_filename':
                        name = ' '.join(str(value or '').split())[:200]
                        values[key] = name or versions[vid]['filename']
                    else:
                        raise WorkbenchError('invalid_field', f'Unknown metadata field {str(key)[:40]!r}', 400)
                entry['values'] = values
        else:
            raise WorkbenchError('invalid_action',
                                 'Action must be declare_version, clear_version, set_metadata or source_check', 400)
        _append(config, meeting_id, entry)
    return entry


def _source(value):
    if value in (None, ''):
        return None
    return storage.validate_url(value)
