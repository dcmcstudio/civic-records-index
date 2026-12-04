"""Research records (schema civic-records-index/research-record 1.0): import, storage and freshness.

Imports are bounded UTF-8 JSON files. A record is accepted only when it passes, in order:
encoding and size limits, strict JSON parsing (duplicate keys, NaN/Infinity and excessive nesting
refused), the schema identifier and version, a refusal of any verification/approval/publication
claim, the canonical JSON Schema (standards/research-record/1.0), cross-reference rules, and
provenance checks against this meeting's own registers: research exports, processor run manifests,
the document-version register, stable item identities and the review log. Structurally valid
provenance is never trusted on its own.

Accepted records are stored as immutable revisions outside Git:

    <meeting>/research/revisions/<import-id>.json   write-once envelope (read-only attribute)
    <meeting>/research/research-log.jsonl           append-only audit events

Every accepted import starts as `analyzed_unverified`. Freshness is never stored: it is derived at
read time from the revision, later revisions, the document-version register, agenda identities,
the review log and manual source checks. Approval and publication controls are not implemented in
this version and fail closed: no revision is approved for any downstream use.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path

from apps.workbench import identity, reviews, storage, versions
from apps.workbench.schema_check import Validator
from apps.workbench.storage import EXPORT_ID, RUN_ID, WorkbenchError, new_id, read_json, resolve_within, timestamp

SCHEMA_ID = 'civic-records-index/research-record'
SCHEMA_VERSION = '1.0'
STANDARD_DIR = Path(__file__).resolve().parents[2] / 'standards' / 'research-record' / '1.0'
SCHEMA_PATH = STANDARD_DIR / 'research-record.schema.json'
PROMPT_PATH = STANDARD_DIR / 'canonical-research-prompt.md'
IMPORT_ID = re.compile(r'^research-\d{8}T\d{6}Z-[0-9a-f]{6}$')
ENVELOPE_SCHEMA = 'civic-records-index/workbench-research-revision'
VALIDATOR_VERSION = 'workbench-research-import/1.0'
MAX_DEPTH = 32
MAX_NODES = 250_000
MAX_REVISIONS = 1000
SUPPORTED_PACKAGE_VERSIONS = ('1.1',)
LIFECYCLE = ('not_started', 'exported', 'analyzed_unverified', 'evidence_reviewed', 'approved_for_use', 'released')
FRESHNESS = ('freshness_unknown', 'current_as_of_last_check', 'update_available', 'reconciliation_pending', 'stale',
             'superseded')
FRESHNESS_RANK = {name: rank for rank, name in enumerate(FRESHNESS)}
OUTCOME_CLAIMS = ('adopted_decision', 'amendment', 'recorded_vote')
INTERPRETIVE = ('analytical_interpretation', 'unresolved_claim')
ID_FIELDS = (('evidence', 'evidence_id'), ('claims', 'claim_id'), ('financial_facts', 'fact_id'),
             ('financial_relationships', 'relationship_id'), ('recommendations', 'recommendation_id'),
             ('outcomes', 'outcome_id'), ('relationships', 'relationship_id'), ('dependencies', 'dependency_id'),
             ('summaries', 'summary_id'), ('observations', 'observation_id'), ('issues', 'issue_id'),
             ('questions', 'question_id'))
PRIVACY_PATTERNS = (
    ('email_address', re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')),
    ('phone_number', re.compile(r'(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)')),
    ('private_context_keyword', re.compile(
        r'\b(constituent|case (?:file|number|no\.?)|confidential|in[- ]camera|personal information|'
        r'private note|council office note|health information|social insurance)\b', re.I)),
)
_lock = threading.Lock()
_validator = None
_cache = {}
_cache_lock = threading.Lock()


def validator():
    global _validator
    if _validator is None:
        _validator = Validator.from_file(SCHEMA_PATH)
    return _validator


def canonical_bytes(record):
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def canonical_sha256(record):
    return hashlib.sha256(canonical_bytes(record)).hexdigest()


class ImportRejected(WorkbenchError):
    def __init__(self, errors, warnings=None, status=422, code='research_import_rejected'):
        first = errors[0]['message'] if errors else 'Research record rejected'
        super().__init__(code, f'Research record rejected: {first}' + (f' (+{len(errors) - 1} more)' if len(errors) > 1
                                                                        else ''),
                         status, errors=errors[:100], warnings=(warnings or [])[:100])


def _err(code, path, message):
    return {'code': code, 'path': path, 'message': message}


# ---------------------------------------------------------------- parsing
def _no_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ImportRejected([_err('duplicate_json_key', '/', f'Duplicate JSON key {key[:60]!r}')], status=400)
        seen[key] = value
    return seen


def _refuse_constant(name):
    raise ImportRejected([_err('invalid_json', '/', f'{name} is not valid JSON')], status=400)


def _measure(value, depth=0):
    if depth > MAX_DEPTH:
        raise ImportRejected([_err('json_too_deep', '/', f'Nesting deeper than {MAX_DEPTH} levels')], status=400)
    if isinstance(value, dict):
        return 1 + sum(_measure(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return 1 + sum(_measure(v, depth + 1) for v in value)
    return 1


def parse_bytes(raw: bytes, max_bytes: int):
    """Bounded strict UTF-8 JSON parsing. Returns the parsed object or raises ImportRejected (400/413)."""
    if len(raw) > max_bytes:
        raise ImportRejected([_err('import_too_large', '/', f'File exceeds {max_bytes // 1024} KB')], status=413)
    if not raw.strip():
        raise ImportRejected([_err('empty_file', '/', 'The file is empty')], status=400)
    if raw.startswith(b'\xef\xbb\xbf'):
        raw = raw[3:]
    if b'\x00' in raw:
        raise ImportRejected([_err('invalid_encoding', '/', 'The file contains NUL bytes; expected UTF-8 JSON')],
                             status=400)
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise ImportRejected([_err('invalid_encoding', '/', 'The file is not valid UTF-8')], status=400) from None
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_refuse_constant)
    except RecursionError:
        raise ImportRejected([_err('json_too_deep', '/', 'JSON nesting is too deep')], status=400) from None
    except json.JSONDecodeError as exc:
        raise ImportRejected([_err('invalid_json', '/', f'Invalid JSON at line {exc.lineno}, column {exc.colno}')],
                             status=400) from None
    if _measure(data) > MAX_NODES:
        raise ImportRejected([_err('import_too_complex', '/', 'The JSON document has too many values')], status=413)
    return data


# ---------------------------------------------------------------- local context
def _paths(config, meeting_id):
    folder = storage.meeting_dir(config, meeting_id)
    research = resolve_within(folder, 'research')
    return research, research / 'revisions', research / 'research-log.jsonl'


def _export_index(config, meeting_id, export_id):
    if not isinstance(export_id, str) or not EXPORT_ID.fullmatch(export_id):
        return None
    path = resolve_within(storage.meeting_dir(config, meeting_id), 'exports', export_id, 'research-index.json')
    if not path.is_file():
        return None
    try:
        return read_json(path)
    except (OSError, ValueError, WorkbenchError):
        return None


def _manifest_sha(config, meeting_id, run_id):
    try:
        path = storage.run_dir(config, meeting_id, run_id) / 'manifest.json'
    except WorkbenchError:
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _context(config, meeting_id):
    return {'meeting_id': meeting_id, 'meeting': storage.load_meeting(config, meeting_id),
            'register': versions.register(config, meeting_id), 'identity': identity.resolve(config, meeting_id),
            'associations': reviews.current_state(config, meeting_id), 'exports': {}, 'manifest_sha': {}}


def _ids(items, field):
    return [i.get(field) for i in items or [] if isinstance(i, dict)]


# ---------------------------------------------------------------- validation
def check_status_claims(record):
    """AI-supplied verification, approval, publication or freshness declarations are refused."""
    errors = []
    status = record.get('status')
    if status is None:
        return errors
    if not isinstance(status, dict):
        return [_err('unauthorized_status_claim', '/status', 'status must be omitted or an object')]
    if status.get('lifecycle_stage', 'analyzed_unverified') != 'analyzed_unverified':
        errors.append(_err('unauthorized_status_claim', '/status/lifecycle_stage',
                           'An imported record cannot declare a lifecycle stage beyond analyzed_unverified; '
                           'verification and approval are recorded by people in the Workbench'))
    if status.get('freshness', 'freshness_unknown') != 'freshness_unknown':
        errors.append(_err('unauthorized_status_claim', '/status/freshness',
                           'Freshness is derived by the Workbench; an import cannot declare it'))
    for key in ('verification_events', 'approval_events', 'release_events'):
        if status.get(key):
            errors.append(_err('unauthorized_status_claim', f'/status/{key}',
                               f'{key} cannot be supplied in an import'))
    return errors


def _decimal(value):
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return None


class _Checker:
    """Cross-reference and provenance checks. Collects errors, warnings and analysis flags."""

    def __init__(self, record, ctx, config):
        self.r, self.ctx, self.config = record, ctx, config
        self.errors, self.warnings, self.flags = [], [], []
        self.reg_versions = ctx['register']['versions']
        self.record_versions = {}   # dv/ext id -> (document, version)
        self.item_keys = {}         # resolved item key -> agenda item entry
        self.declared_keys = set()
        self.packages = {}
        self.used_versions = set()
        self.stale_associations = []
        self.resolved_items = []

    def e(self, code, path, message):
        self.errors.append(_err(code, path, message))

    def w(self, code, path, message):
        self.warnings.append(_err(code, path, message))

    def run(self):
        r = self.r
        self.identifiers()
        self.meeting()
        self.packages_check()
        self.documents()
        self.agenda_items()
        self.evidence()
        self.claims()
        self.financial()
        self.recommendations_outcomes()
        self.relationships()
        self.misc_refs()
        self.privacy_scan(r, '')
        return self

    # -------------------------------------------------- identifiers
    def identifiers(self):
        seen = {}
        for collection, field in ID_FIELDS:
            for index, entry in enumerate(self.r.get(collection) or []):
                value = entry.get(field)
                if value in seen:
                    self.e('duplicate_identifier', f'/{collection}/{index}/{field}',
                           f'Identifier {value!r} is already used at {seen[value]}')
                else:
                    seen[value] = f'/{collection}/{index}'
        self.local_ids = seen
        dv_seen = set()
        for d_index, doc in enumerate(self.r.get('source_documents') or []):
            for v_index, version in enumerate(doc.get('versions') or []):
                vid = version.get('document_version_id')
                if vid in dv_seen:
                    self.e('duplicate_identifier', f'/source_documents/{d_index}/versions/{v_index}/document_version_id',
                           f'Document version {vid!r} is listed twice')
                dv_seen.add(vid)
                self.record_versions[vid] = (doc, version)
        keys, numbers_seen = set(), set()
        for index, item in enumerate(self.r.get('agenda_items') or []):
            key = item.get('item_key')
            if key and key in keys:
                self.e('duplicate_identifier', f'/agenda_items/{index}/item_key', f'Item key {key} is listed twice')
            if key:
                keys.add(key)
            for v_index, iv in enumerate(item.get('item_versions') or []):
                if iv.get('item_version_id') in numbers_seen:
                    self.e('duplicate_identifier', f'/agenda_items/{index}/item_versions/{v_index}',
                           f'Item version {iv.get("item_version_id")} is listed twice')
                numbers_seen.add(iv.get('item_version_id'))
        self.declared_keys = keys
        exports = _ids(self.r.get('research_packages'), 'export_id')
        if len(set(exports)) != len(exports):
            self.e('duplicate_identifier', '/research_packages', 'A research package is listed twice')

    # -------------------------------------------------- meeting and packages
    def meeting(self):
        m = self.r.get('meeting') or {}
        if m.get('meeting_id') != self.ctx['meeting_id']:
            self.e('meeting_mismatch', '/meeting/meeting_id',
                   f'Record is for meeting {str(m.get("meeting_id"))[:64]!r}, not {self.ctx["meeting_id"]!r}')
        local = self.ctx['meeting']
        if m.get('meeting_date') and m['meeting_date'] != local.get('meeting_date'):
            self.e('meeting_mismatch', '/meeting/meeting_date',
                   f'Meeting date {m["meeting_date"]} does not match this meeting ({local.get("meeting_date")})')

    def packages_check(self):
        for index, pkg in enumerate(self.r.get('research_packages') or []):
            path = f'/research_packages/{index}'
            export_id = pkg.get('export_id')
            data = _export_index(self.config, self.ctx['meeting_id'], export_id)
            if data is None:
                self.e('unknown_export', f'{path}/export_id', f'Research export {export_id} does not exist in this meeting')
                continue
            self.ctx['exports'][export_id] = data
            if (data.get('meeting') or {}).get('meeting_id') != self.ctx['meeting_id']:
                self.e('meeting_mismatch', f'{path}/export_id', 'The export belongs to another meeting')
            if data.get('schema') != 'civic-records-index/research-package' or \
                    data.get('schema_version') not in SUPPORTED_PACKAGE_VERSIONS:
                self.e('unsupported_package_version', f'{path}/package_schema_version',
                       f'Export uses unsupported package schema {str(data.get("schema_version"))[:10]}')
            elif data.get('schema_version') != pkg.get('package_schema_version'):
                self.e('package_version_mismatch', f'{path}/package_schema_version',
                       f'Export {export_id} uses package schema {data.get("schema_version")}')
            if data.get('run_id') != pkg.get('run_id'):
                self.e('export_run_mismatch', f'{path}/run_id', f'Export {export_id} was built from run {data.get("run_id")}')
                continue
            if data.get('run_manifest_sha256') != pkg.get('run_manifest_sha256'):
                self.e('run_manifest_mismatch', f'{path}/run_manifest_sha256',
                       'run_manifest_sha256 does not match the export index')
            current = _manifest_sha(self.config, self.ctx['meeting_id'], pkg.get('run_id'))
            if current is None:
                self.e('unknown_run', f'{path}/run_id', f'Run {pkg.get("run_id")} does not exist in this meeting')
            elif current != data.get('run_manifest_sha256'):
                self.e('run_manifest_changed', f'{path}/run_id',
                       'The processor run manifest no longer matches the fingerprint recorded at export')
            self.packages[export_id] = data

    # -------------------------------------------------- documents
    def documents(self):
        for d_index, doc in enumerate(self.r.get('source_documents') or []):
            registered = doc.get('registration') == 'registered'
            for v_index, version in enumerate(doc.get('versions') or []):
                path = f'/source_documents/{d_index}/versions/{v_index}'
                vid = version.get('document_version_id', '')
                if registered != vid.startswith('dv-'):
                    self.e('invalid_registration', f'{path}/document_version_id',
                           'Registered versions use dv- identifiers; unregistered external sources use ext-')
                    continue
                if not registered:
                    if any(v['sha256'] == version.get('sha256') for v in self.reg_versions.values()):
                        self.e('invalid_registration', path, 'This source is registered; reference its dv- version')
                    self.w('unregistered_external_source', path,
                           'Unregistered external source: kept as an unresolved reference; not fetched or verified')
                    continue
                local = self.reg_versions.get(vid)
                if local is None:
                    match = next((v for v in self.reg_versions.values() if v['sha256'] == version.get('sha256')), None)
                    if match:
                        self.e('document_version_mismatch', f'{path}/document_version_id',
                               f'SHA-256 belongs to registered version {match["document_version_id"]}')
                    else:
                        self.e('unknown_source_version', path,
                               f'{vid} is not a registered document version of this meeting')
                    continue
                if version.get('sha256') != local['sha256']:
                    self.e('fingerprint_mismatch', f'{path}/sha256',
                           f'SHA-256 does not match registered version {vid} ({local["filename"]})')
                if version.get('filename') and version['filename'] not in (local['filename'], local['original_filename']):
                    self.e('filename_mismatch', f'{path}/filename', f'{vid} is registered as {local["filename"]!r}')
                if version.get('page_count') is not None and version['page_count'] != local.get('pages'):
                    self.e('page_count_mismatch', f'{path}/page_count',
                           f'{vid} has {local.get("pages")} pages, not {version["page_count"]}')
                self._url(version.get('source_url'), local, f'{path}/source_url')
                if doc.get('document_id') and doc['document_id'] != local['document_id']:
                    self.e('document_identity_mismatch', f'/source_documents/{d_index}/document_id',
                           f'{vid} belongs to logical document {local["document_id"]}')
                if doc.get('role') and doc['role'] != local['research_role']:
                    self.w('document_role_differs', f'/source_documents/{d_index}/role',
                           f'Register records {vid} as {local["research_role"]}; the register is used')
                if version.get('publication_date') and version['publication_date'] != local['publication_date']:
                    self.w('unregistered_publication_date', f'{path}/publication_date',
                           'Publication date is not in the register; it is kept as a claim only')

    def _url(self, url, local, path):
        if url is None:
            if not local.get('source_url'):
                self.w('missing_source_url', path,
                       f'No official source URL is registered for {local["document_version_id"]} ({local["filename"]})')
            return
        if not local.get('source_url'):
            self.e('source_url_not_registered', path,
                   'This URL is not registered for the document; record the official URL in the Documents '
                   'dialog first (URLs are never accepted from research records alone)')
        elif url != local['source_url']:
            self.e('source_url_mismatch', path, 'URL differs from the registered official URL')

    # -------------------------------------------------- agenda items
    def agenda_items(self):
        by_version = self.ctx['identity']['by_version']
        for index, item in enumerate(self.r.get('agenda_items') or []):
            path = f'/agenda_items/{index}'
            resolved = set()
            versions_ok = []
            for v_index, iv in enumerate(item.get('item_versions') or []):
                vpath = f'{path}/item_versions/{v_index}'
                dv = iv.get('document_version_id', '')
                local = self.reg_versions.get(dv)
                expected = f'iv-{dv[3:]}-{iv.get("displayed_number")}' if dv.startswith('dv-') else None
                if iv.get('item_version_id') != expected:
                    self.e('item_version_mismatch', f'{vpath}/item_version_id',
                           'item_version_id must be iv-<agenda version hex>-<displayed number>')
                    continue
                if iv.get('displayed_number') != item.get('displayed_number') and len(item['item_versions']) == 1:
                    self.e('item_version_mismatch', f'{vpath}/displayed_number',
                           'displayed_number differs from the agenda item entry')
                if local is None or local['sha256'] not in by_version:
                    self.e('unknown_item_version', vpath, f'{dv} is not a processed agenda version of this meeting')
                    continue
                if dv not in self.record_versions:
                    self.e('broken_reference', f'{vpath}/document_version_id', f'{dv} is not listed in source_documents')
                entry = by_version[local['sha256']].get(iv.get('displayed_number'))
                if entry is None:
                    self.e('unknown_item_version', vpath,
                           f'Item {iv.get("displayed_number")} does not exist in agenda version {dv}')
                    continue
                manifest_sha = _manifest_sha(self.config, self.ctx['meeting_id'], iv.get('run_id'))
                run_agenda = self._run_agenda(iv.get('run_id'))
                if manifest_sha is None or run_agenda != local['sha256']:
                    self.e('run_agenda_mismatch', f'{vpath}/run_id',
                           f'Run {iv.get("run_id")} did not process agenda version {dv}')
                    continue
                for key in ('start_page', 'end_page'):
                    if iv.get(key) is not None and iv[key] != entry.get(key):
                        self.e('item_page_mismatch', f'{vpath}/{key}',
                               f'Item {entry["number"]} spans pp. {entry.get("start_page")}-{entry.get("end_page")} '
                               'in that run')
                if entry['item_key'] is None:
                    self.e('ambiguous_item_identity', vpath,
                           f'Item {entry["number"]} has an unresolved (ambiguous) identity mapping; resolve it first')
                    continue
                resolved.add(entry['item_key'])
                versions_ok.append({'item_version_id': iv['item_version_id'], 'document_version_id': dv,
                                    'agenda_sha256': local['sha256'], 'displayed_number': entry['number'],
                                    'run_id': iv['run_id'], 'mapping_status': entry['mapping_status']})
                self.used_versions.add(dv)
            if len(resolved) > 1:
                self.e('item_identity_mismatch', path, 'The item versions resolve to different stable item identities')
                continue
            if not resolved:
                continue
            key = resolved.pop()
            if item.get('item_key') and item['item_key'] != key:
                self.e('item_identity_mismatch', f'{path}/item_key',
                       f'Item {item.get("displayed_number")} has the stable identity {key} in this meeting')
                continue
            if not item.get('item_key'):
                self.w('item_key_resolved_locally', f'{path}/item_key',
                       f'No item_key supplied; resolved to {key} from the item version')
            if item.get('coverage') in ('full', 'partial'):
                exported = any(v['displayed_number'] in (pkg.get('selection') or {}).get('items', [])
                               and pkg.get('run_id') == v['run_id'] for v in versions_ok for pkg in self.packages.values())
                if not exported:
                    self.e('item_not_in_export', f'{path}/coverage',
                           f'Item {item.get("displayed_number")} is not in any referenced research export '
                           f'(coverage {item["coverage"]} needs exported material)')
            self.item_keys[key] = item
            self.resolved_items.append({'item_key': key, 'displayed_number': item.get('displayed_number'),
                                        'coverage': item.get('coverage'), 'item_versions': versions_ok})

    def _run_agenda(self, run_id):
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            return None
        for version in self.ctx['identity']['versions']:
            if run_id in version['run_ids']:
                return version['agenda_sha256']
        return None

    def known_item(self, key):
        return key in self.item_keys or key in self.declared_keys

    # -------------------------------------------------- evidence
    def evidence(self):
        self.evidence_roles = {}
        for index, ev in enumerate(self.r.get('evidence') or []):
            path = f'/evidence/{index}'
            vid = ev.get('document_version_id')
            if vid not in self.record_versions:
                self.e('broken_reference', f'{path}/document_version_id', f'{vid} is not listed in source_documents')
                continue
            doc, version = self.record_versions[vid]
            if ev.get('item_key') and not self.known_item(ev['item_key']):
                self.e('broken_reference', f'{path}/item_key', f'{ev["item_key"]} is not an agenda item of this record')
            if ev.get('evidence_type') == 'external_unregistered':
                if doc.get('registration') != 'external_unregistered':
                    self.e('invalid_registration', f'{path}/evidence_type', 'External evidence must cite an ext- source')
                self.w('unresolved_external_evidence', path,
                       'External evidence is retained as an unresolved reference; it was not fetched or verified')
                self.evidence_roles[ev.get('evidence_id')] = None
                continue
            if doc.get('registration') != 'registered':
                self.e('invalid_registration', f'{path}/evidence_type',
                       'source_document evidence must cite a registered document version')
                continue
            local = self.reg_versions.get(vid)
            if local is None:
                continue  # already reported under source_documents
            self.used_versions.add(vid)
            self.evidence_roles[ev.get('evidence_id')] = local['research_role']
            if ev.get('sha256') != local['sha256'] or ev.get('sha256') != version.get('sha256'):
                self.e('fingerprint_mismatch', f'{path}/sha256', f'Evidence SHA-256 does not match {vid}')
            start, end, pages = ev.get('start_page'), ev.get('end_page'), local.get('pages') or 0
            if start is None or end is None or start > end or end > pages:
                self.e('invalid_page_reference', path,
                       f'Physical pages must be 1-{pages} with start_page <= end_page')
                continue
            if not ev.get('export_id') or not ev.get('run_id'):
                self.e('missing_provenance', path, 'Registered evidence must name its research export and run')
                continue
            pkg = self.packages.get(ev['export_id'])
            if ev['export_id'] not in _ids(self.r.get('research_packages'), 'export_id'):
                self.e('broken_reference', f'{path}/export_id', f'{ev["export_id"]} is not listed in research_packages')
                continue
            if pkg is None:
                continue  # reported under research_packages
            if pkg.get('run_id') != ev['run_id']:
                self.e('export_run_mismatch', f'{path}/run_id', f'Export {ev["export_id"]} was built from {pkg.get("run_id")}')
                continue
            if ev.get('item_version_id') and not any(
                    ev['item_version_id'] == iv['item_version_id'] for i in self.resolved_items for iv in i['item_versions']):
                self.e('broken_reference', f'{path}/item_version_id', 'item_version_id is not listed under agenda_items')
            if ev.get('source_url'):
                self._url(ev['source_url'], local, f'{path}/source_url')
            self.coverage(ev, pkg, local, path)

    def coverage(self, ev, pkg, local, path):
        start, end = ev['start_page'], ev['end_page']
        agenda = pkg.get('agenda') or {}
        if local['sha256'] == agenda.get('sha256'):
            ranges = [(i['start_page'], i['end_page'], i['item']) for i in pkg.get('items', [])]
            ranges += [(a['start_page'], a['end_page'], a['item']) for a in pkg.get('attachments', [])]
            number = None
            if ev.get('item_version_id'):
                number = ev['item_version_id'].rsplit('-', 1)[-1]
            elif ev.get('item_key') in self.item_keys:
                for item in self.resolved_items:
                    if item['item_key'] == ev['item_key']:
                        number = next((v['displayed_number'] for v in item['item_versions']
                                       if v['run_id'] == ev['run_id']), None)
            inside = [r for r in ranges if r[0] <= start and end <= r[1] and (number is None or r[2] == number)]
            if not inside:
                self.e('out_of_scope_page_reference', path,
                       f'Pages {start}-{end} are outside the exported '
                       + (f'item {number}' if number else 'items and attachments') + f' of {ev["export_id"]}')
            return
        supporting = [s for s in pkg.get('supporting_documents', []) if s.get('sha256') == local['sha256']]
        if not supporting:
            self.e('out_of_scope_evidence', path,
                   f'{local["filename"]} was not part of research export {ev["export_id"]}')
            return
        active = [a for a in supporting[0].get('associations', [])
                  if (self.ctx['associations'].get(reviews.association_key(a['item'], local['sha256'])) or {})
                  .get('state') in reviews.ACTIVE_STATES]
        if not active:
            self.stale_associations.append(local['document_version_id'])
            self.w('stale_supporting_association', path,
                   f'{local["filename"]} was exported as an operator-confirmed supporting document, but that '
                   'association is no longer active; research needs reconciliation')

    # -------------------------------------------------- claims
    def _refs(self, values, path, kind):
        pools = {'evidence': {e.get('evidence_id') for e in self.r.get('evidence') or []},
                 'claim': {c.get('claim_id') for c in self.r.get('claims') or []},
                 'fact': {f.get('fact_id') for f in self.r.get('financial_facts') or []},
                 'local': set(self.local_ids)}
        for n, value in enumerate(values or []):
            if kind == 'item':
                if not self.known_item(value):
                    self.e('broken_reference', f'{path}/{n}', f'{value} is not an agenda item of this record')
            elif value not in pools[kind]:
                self.e('broken_reference', f'{path}/{n}', f'Unknown {kind} identifier {value!r}')

    def _outcome_evidence(self, evidence_ids):
        return any(self.evidence_roles.get(e) in versions.OUTCOME_ROLES for e in evidence_ids or [])

    def claims(self):
        facts = {f.get('fact_id'): f for f in self.r.get('financial_facts') or []}
        for index, claim in enumerate(self.r.get('claims') or []):
            path = f'/claims/{index}'
            self._refs(claim.get('evidence_ids'), f'{path}/evidence_ids', 'evidence')
            self._refs(claim.get('item_keys'), f'{path}/item_keys', 'item')
            self._refs(claim.get('financial_fact_ids'), f'{path}/financial_fact_ids', 'fact')
            classification, basis = claim.get('classification'), claim.get('basis')
            if (basis == 'interpretation' and classification not in INTERPRETIVE) or \
                    (classification == 'analytical_interpretation' and basis != 'interpretation'):
                self.e('classification_basis_conflict', path,
                       'Interpretation must be classified analytical_interpretation (or unresolved_claim), '
                       'and analytical interpretation must have basis interpretation')
            if classification not in INTERPRETIVE:
                supported = bool(claim.get('evidence_ids')) or (
                    basis == 'calculation' and any(facts.get(f, {}).get('evidence_ids') or
                                                   facts.get(f, {}).get('calculation')
                                                   for f in claim.get('financial_fact_ids') or []))
                if not supported:
                    self.e('missing_evidence', f'{path}/evidence_ids', 'A material factual claim needs evidence')
                elif claim.get('evidence_ids') and all(self.evidence_roles.get(e) is None
                                                       for e in claim['evidence_ids']):
                    self.w('claim_relies_on_unregistered_evidence', path,
                           'Claim is supported only by unregistered external evidence')
            if classification in OUTCOME_CLAIMS and not self._outcome_evidence(claim.get('evidence_ids')):
                self.e('outcome_evidence_required', path,
                       f'{classification} needs minutes, an official decision record or a recorded vote as evidence; '
                       'an agenda cannot establish adoption')

    # -------------------------------------------------- financial
    def financial(self):
        facts = {f.get('fact_id'): f for f in self.r.get('financial_facts') or []}
        for index, fact in enumerate(self.r.get('financial_facts') or []):
            path = f'/financial_facts/{index}'
            self._refs(fact.get('evidence_ids'), f'{path}/evidence_ids', 'evidence')
            self._refs(fact.get('item_keys'), f'{path}/item_keys', 'item')
            if _decimal(fact.get('amount')) is None:
                continue  # schema already reported
            calc = fact.get('calculation')
            if fact.get('derivation') == 'reported':
                if not fact.get('evidence_ids'):
                    self.e('missing_evidence', f'{path}/evidence_ids', 'A reported amount needs evidence')
                if calc:
                    self.w('calculation_on_reported_amount', f'{path}/calculation',
                           'Reported amount carries a calculation; it is kept as an explanation only')
            elif not calc:
                self.e('missing_calculation', f'{path}/calculation', 'A derived amount needs its calculation operands')
            else:
                self._calculation(fact, facts, path)
            if (fact.get('approval_status') == 'approved' or fact.get('funding_state') == 'approved_expenditure') \
                    and not self._outcome_evidence(fact.get('evidence_ids')):
                self.e('outcome_evidence_required', path,
                       'An approved amount or approved expenditure needs official outcome evidence '
                       '(minutes, decision record or recorded vote)')
            if fact.get('transfer_state') == 'actual' and not fact.get('evidence_ids') and fact.get('derivation') == 'reported':
                self.e('missing_evidence', path, 'An actual transfer needs evidence')
        rels = self.r.get('financial_relationships') or []
        for index, rel in enumerate(rels):
            path = f'/financial_relationships/{index}'
            for key in ('from_fact_id', 'to_fact_id'):
                if rel.get(key) not in facts:
                    self.e('broken_reference', f'{path}/{key}', f'Unknown financial fact {rel.get(key)!r}')
            if rel.get('from_fact_id') == rel.get('to_fact_id'):
                self.e('broken_reference', path, 'A financial relationship needs two different facts')
            self._refs(rel.get('evidence_ids'), f'{path}/evidence_ids', 'evidence')
            if rel.get('type') == 'requires_reconciliation':
                self.flag('reconciliation_required', [rel.get('from_fact_id'), rel.get('to_fact_id')],
                          rel.get('note') or 'Researcher marked these figures as requiring reconciliation')
        self.double_counting(facts, rels)
        self.reserve_balances(facts, rels)

    def _calculation(self, fact, facts, path):
        calc = fact['calculation']
        operands = calc.get('operands') or []
        values = []
        for n, op in enumerate(operands):
            other = facts.get(op.get('fact_id'))
            if other is None:
                self.e('broken_reference', f'{path}/calculation/operands/{n}', f'Unknown financial fact {op.get("fact_id")!r}')
                return
            if other is fact or self._depends_on(other, fact.get('fact_id'), facts, set()):
                self.e('circular_calculation', f'{path}/calculation', 'A calculation cannot depend on its own result')
                return
            if (other.get('currency'), other.get('unit')) != (fact.get('currency'), fact.get('unit')):
                self.e('calculation_unit_mismatch', f'{path}/calculation/operands/{n}',
                       'Operands must use the same currency and unit as the result')
                return
            values.append((Decimal(op.get('coefficient', '1')), _decimal(other.get('amount'))))
        if any(v is None for _, v in values):
            return
        amount = Decimal(fact['amount'])
        if calc.get('method') == 'sum':
            expected = sum((c * v for c, v in values), Decimal(0))
        elif calc.get('method') == 'difference':
            if len(values) != 2 or any('coefficient' in op for op in operands):
                self.e('invalid_calculation', f'{path}/calculation', 'difference takes exactly two operands without coefficients')
                return
            expected = values[0][1] - values[1][1]
        else:
            self.w('calculation_not_checked', f'{path}/calculation', 'Calculation method "other" is described, not checked')
            return
        if expected != amount:
            self.e('calculation_mismatch', f'{path}/amount',
                   f'Derived amount {fact["amount"]} does not equal its operands ({expected})')

    def _depends_on(self, fact, target, facts, seen):
        calc = fact.get('calculation') or {}
        for op in calc.get('operands') or []:
            fid = op.get('fact_id')
            if fid == target:
                return True
            if fid in seen or fid not in facts:
                continue
            seen.add(fid)
            if self._depends_on(facts[fid], target, facts, seen):
                return True
        return False

    def flag(self, code, ids, message):
        self.flags.append({'code': code, 'ids': [i for i in ids if i], 'message': str(message)[:500]})

    def double_counting(self, facts, rels):
        nested = {(r['from_fact_id'], r['to_fact_id']) for r in rels if r.get('type') in ('included_in', 'overlaps')}
        for fact in facts.values():
            calc = fact.get('calculation') or {}
            if calc.get('method') != 'sum':
                continue
            ids = [op.get('fact_id') for op in calc.get('operands') or []]
            for a in ids:
                for b in ids:
                    if a != b and (a, b) in nested:
                        self.flag('potential_double_counting', [fact.get('fact_id'), a, b],
                                  f'{fact.get("fact_id")} sums {a} and {b}, but {a} is recorded as included in or '
                                  f'overlapping {b}')

    def reserve_balances(self, facts, rels):
        superseded = {(r['from_fact_id'], r['to_fact_id']) for r in rels if r.get('type') == 'supersedes'}
        groups = {}
        for fact in facts.values():
            if fact.get('measure') != 'balance' or not fact.get('fund_or_reserve'):
                continue
            key = (' '.join(fact['fund_or_reserve'].lower().split()), fact.get('fiscal_year'),
                   fact.get('reporting_period'), fact.get('currency'), fact.get('unit'))
            groups.setdefault(key, []).append(fact)
        for key, group in groups.items():
            for i, a in enumerate(group):
                for b in group[i + 1:]:
                    if _decimal(a.get('amount')) != _decimal(b.get('amount')) and \
                            (a['fact_id'], b['fact_id']) not in superseded and (b['fact_id'], a['fact_id']) not in superseded:
                        self.flag('inconsistent_reserve_balance', [a['fact_id'], b['fact_id']],
                                  f'Different balances for {a["fund_or_reserve"]} ({a.get("fiscal_year")}, '
                                  f'{a.get("reporting_period") or "period not stated"}): {a["amount"]} vs {b["amount"]}')

    # -------------------------------------------------- recommendations, outcomes, relationships
    def recommendations_outcomes(self):
        recs = {r.get('recommendation_id') for r in self.r.get('recommendations') or []}
        for index, rec in enumerate(self.r.get('recommendations') or []):
            path = f'/recommendations/{index}'
            self._refs(rec.get('evidence_ids'), f'{path}/evidence_ids', 'evidence')
            self._refs(rec.get('item_keys'), f'{path}/item_keys', 'item')
            self._refs(rec.get('claim_ids'), f'{path}/claim_ids', 'claim')
        for index, out in enumerate(self.r.get('outcomes') or []):
            path = f'/outcomes/{index}'
            self._refs(out.get('evidence_ids'), f'{path}/evidence_ids', 'evidence')
            self._refs(out.get('item_keys'), f'{path}/item_keys', 'item')
            if out.get('recommendation_id') and out['recommendation_id'] not in recs:
                self.e('broken_reference', f'{path}/recommendation_id', 'Unknown recommendation')
            if out.get('classification') != 'not_established' and not self._outcome_evidence(out.get('evidence_ids')):
                self.e('outcome_evidence_required', path,
                       'Outcomes need minutes, an official decision record or a recorded vote as evidence; '
                       'use not_established otherwise')
            if out.get('vote') and out.get('classification') not in ('recorded_vote', 'adopted_decision', 'amendment',
                                                                     'defeated'):
                self.e('invalid_outcome', f'{path}/vote', 'Vote counts belong to a decided outcome')

    def relationships(self):
        pools = {'item': None, 'document_version': set(self.record_versions),
                 'claim': {c.get('claim_id') for c in self.r.get('claims') or []},
                 'financial_fact': {f.get('fact_id') for f in self.r.get('financial_facts') or []},
                 'recommendation': {x.get('recommendation_id') for x in self.r.get('recommendations') or []},
                 'outcome': {x.get('outcome_id') for x in self.r.get('outcomes') or []},
                 'evidence': {x.get('evidence_id') for x in self.r.get('evidence') or []}}
        for index, rel in enumerate(self.r.get('relationships') or []):
            path = f'/relationships/{index}'
            for end in ('from', 'to'):
                node = rel.get(end) or {}
                ok = self.known_item(node.get('id')) if node.get('kind') == 'item' else node.get('id') in pools.get(
                    node.get('kind'), set())
                if not ok:
                    self.e('broken_reference', f'{path}/{end}', f'Unknown {node.get("kind")} {str(node.get("id"))[:80]!r}')
            self._refs(rel.get('evidence_ids'), f'{path}/evidence_ids', 'evidence')
            if rel.get('type') == 'contradicts':
                self.flag('contradictory_evidence', [rel.get('relationship_id'), (rel.get('from') or {}).get('id'),
                                                     (rel.get('to') or {}).get('id')],
                          rel.get('note') or 'Researcher recorded contradictory statements; not resolved')
        for index, dep in enumerate(self.r.get('dependencies') or []):
            path = f'/dependencies/{index}'
            on = dep.get('on') or {}
            if on.get('kind') == 'document_version':
                if on.get('id') not in self.record_versions and on.get('id') not in self.reg_versions:
                    self.e('broken_reference', f'{path}/on', f'Unknown document version {str(on.get("id"))[:80]!r}')
                elif on.get('id') in self.reg_versions:
                    self.used_versions.add(on['id'])
            elif not (self.known_item(on.get('id')) or on.get('id') in self.ctx['identity']['keys']):
                self.e('broken_reference', f'{path}/on', f'Unknown item {str(on.get("id"))[:80]!r}')
            self._refs(dep.get('claim_ids'), f'{path}/claim_ids', 'claim')

    def misc_refs(self):
        for name in ('summaries', 'observations', 'issues', 'questions'):
            for index, entry in enumerate(self.r.get(name) or []):
                path = f'/{name}/{index}'
                self._refs(entry.get('claim_ids'), f'{path}/claim_ids', 'claim')
                self._refs(entry.get('evidence_ids'), f'{path}/evidence_ids', 'evidence')
                self._refs(entry.get('item_keys'), f'{path}/item_keys', 'item')
                self._refs(entry.get('related_ids'), f'{path}/related_ids', 'local')
                if name == 'issues' and entry.get('type') in ('discrepancy', 'potential_double_counting',
                                                              'inconsistent_reserve_balance', 'contradictory_statement'):
                    self.flag(f'researcher_{entry["type"]}', [entry.get('issue_id'), *(entry.get('related_ids') or [])],
                              entry.get('description'))

    def privacy_scan(self, value, path):
        if len(self.warnings) > 200:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                self.privacy_scan(child, f'{path}/{key}')
        elif isinstance(value, list):
            for index, child in enumerate(value):
                self.privacy_scan(child, f'{path}/{index}')
        elif isinstance(value, str) and not path.endswith(('_url', '/sha256', '_id', '/filename')):
            for code, pattern in PRIVACY_PATTERNS:
                if pattern.search(value):
                    self.w(f'possible_private_information:{code}', path,
                           'Text resembles personal or private information; confirm it is public-record content. '
                           'Automated checks cannot detect all confidential or personal information.')


def check_revision(record, existing):
    """Revision relationships against stored revisions of the same meeting. existing: envelopes."""
    errors = []
    digest = canonical_sha256(record)
    rev = record['revision']
    for env in existing:
        if env['record_sha256'] == digest:
            return [_err('duplicate_import', '/', f'This exact record was already imported as {env["import_id"]}')], 409
    same_id = [e for e in existing if e['revision_id'] == rev['revision_id']]
    if same_id:
        return [_err('revision_id_conflict', '/revision/revision_id',
                     f'Revision {rev["revision_id"]} already exists with different content; revisions are immutable')], 409
    chain = sorted((e for e in existing if e['record_id'] == record['record_id']), key=lambda e: e['revision_number'])
    if not chain:
        if rev['supersedes_revision_id'] is not None:
            errors.append(_err('unknown_previous_revision', '/revision/supersedes_revision_id',
                               'No earlier revision of this record exists in this meeting'))
        if rev['revision_number'] != 1:
            errors.append(_err('revision_sequence_error', '/revision/revision_number', 'A new record starts at revision 1'))
        return errors, 422
    latest = chain[-1]
    if rev['supersedes_revision_id'] != latest['revision_id']:
        errors.append(_err('revision_conflict', '/revision/supersedes_revision_id',
                           f'A new revision must supersede the latest revision {latest["revision_id"]}'))
    if rev['revision_number'] != latest['revision_number'] + 1:
        errors.append(_err('revision_sequence_error', '/revision/revision_number',
                           f'Expected revision number {latest["revision_number"] + 1}'))
    return errors, 409 if errors else 422


# ---------------------------------------------------------------- import
def import_record(config, meeting_id, raw: bytes, *, filename=None, acknowledged=False, operator=None):
    """Validate and store one research record. Raises ImportRejected with structured errors."""
    storage.meeting_dir(config, meeting_id)
    record = parse_bytes(raw, config.research_import_max_kb * 1024)
    if not isinstance(record, dict):
        raise ImportRejected([_err('invalid_structure', '/', 'Expected a JSON object')], status=400)
    if record.get('schema') != SCHEMA_ID:
        raise ImportRejected([_err('unsupported_schema', '/schema',
                                   f'Expected schema {SCHEMA_ID!r}; research packages (research-index.json) are '
                                   'not research records')], status=422)
    if record.get('schema_version') != SCHEMA_VERSION:
        raise ImportRejected([_err('unsupported_schema_version', '/schema_version',
                                   f'Supported research record version: {SCHEMA_VERSION}')], status=422)
    if not acknowledged:
        raise ImportRejected([_err('private_information_acknowledgement_required', '/',
                                   'Confirm that the file contains only public-source research and no Council Office, '
                                   'constituent, correspondence or confidential information')], status=400)
    errors = check_status_claims(record)
    errors += validator().errors(record)
    if errors:
        raise ImportRejected(errors)
    ctx = _context(config, meeting_id)
    checker = _Checker(record, ctx, config).run()
    if checker.errors:
        raise ImportRejected(checker.errors, checker.warnings)
    research_dir, revisions_dir, log_path = _paths(config, meeting_id)
    with _lock:
        existing = list_envelopes(config, meeting_id)
        if len(existing) >= MAX_REVISIONS:
            raise ImportRejected([_err('too_many_revisions', '/', f'At most {MAX_REVISIONS} research revisions')], status=409)
        rev_errors, status = check_revision(record, existing)
        if rev_errors:
            raise ImportRejected(rev_errors, checker.warnings, status=status,
                                 code='duplicate_import' if rev_errors[0]['code'] == 'duplicate_import'
                                 else 'research_import_rejected')
        import_id = new_id('research')
        snapshot = max((pkg.get('created_at') or '' for pkg in checker.packages.values()), default=None) or None
        envelope = {
            'schema': ENVELOPE_SCHEMA, 'schema_version': '1.0', 'import_id': import_id, 'imported_at': timestamp(),
            'operator': (' '.join(operator.split())[:80] or None) if isinstance(operator, str) else None,
            'source_file': {'name_untrusted': _display_name(filename), 'bytes': len(raw),
                            'sha256': hashlib.sha256(raw).hexdigest()},
            'record_sha256': canonical_sha256(record), 'record_id': record['record_id'],
            'revision_id': record['revision']['revision_id'], 'revision_number': record['revision']['revision_number'],
            'supersedes_revision_id': record['revision']['supersedes_revision_id'],
            'lifecycle_stage': 'analyzed_unverified', 'verification': 'not_verified',
            'approved_uses': [], 'private_information_acknowledged': True,
            'resolved': {'items': checker.resolved_items, 'used_document_versions': sorted(checker.used_versions),
                         'evidence_snapshot_at': snapshot,
                         'stale_associations_at_import': sorted(set(checker.stale_associations)),
                         'packages': [{'export_id': k, 'run_id': v.get('run_id'), 'created_at': v.get('created_at'),
                                       'run_manifest_sha256': v.get('run_manifest_sha256')}
                                      for k, v in sorted(checker.packages.items())]},
            'validation': {'validator': VALIDATOR_VERSION, 'warnings': checker.warnings, 'flags': checker.flags},
            'record': record}
        revisions_dir.mkdir(parents=True, exist_ok=True)
        final = resolve_within(revisions_dir, import_id + '.json')
        tmp = resolve_within(revisions_dir, f'.{import_id}.{secrets.token_hex(4)}.tmp')
        try:
            with tmp.open('x', encoding='utf-8', newline='\n') as out:
                json.dump(envelope, out, ensure_ascii=False, indent=1)
                out.write('\n')
                out.flush()
                os.fsync(out.fileno())
            if final.exists():
                raise WorkbenchError('output_exists', 'Revision file already exists', 409)
            os.rename(tmp, final)
        finally:
            if tmp.exists():
                os.chmod(tmp, stat.S_IWRITE | stat.S_IREAD)
                os.remove(tmp)
        os.chmod(final, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        event = {'schema': 'civic-records-index/workbench-research-log', 'schema_version': '1.0',
                 'event_id': new_id('event'), 'recorded_at': timestamp(), 'action': 'imported',
                 'import_id': import_id, 'record_id': envelope['record_id'], 'revision_id': envelope['revision_id'],
                 'record_sha256': envelope['record_sha256'], 'operator': envelope['operator'],
                 'warnings': len(checker.warnings)}
        with log_path.open('a', encoding='utf-8', newline='\n') as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
    return summarize(config, meeting_id, envelope)


def _display_name(name):
    if not isinstance(name, str):
        return None
    name = ''.join(c for c in name if c.isprintable())
    return name.replace('\\', '/').rsplit('/', 1)[-1][:120] or None


# ---------------------------------------------------------------- reading
def list_envelopes(config, meeting_id):
    _, revisions_dir, _ = _paths(config, meeting_id)
    if not revisions_dir.is_dir():
        return []
    out = []
    for path in sorted(revisions_dir.glob('research-*.json')):
        if not IMPORT_ID.fullmatch(path.stem) or storage._is_link(path):
            continue
        key = (str(path), path.stat().st_mtime_ns, path.stat().st_size)
        with _cache_lock:
            cached = _cache.get(key)
        if cached is None:
            try:
                cached = read_json(path, max_bytes=64 * 2 ** 20)
            except (OSError, ValueError, WorkbenchError):
                continue
            if cached.get('schema') != ENVELOPE_SCHEMA or cached.get('import_id') != path.stem:
                continue
            with _cache_lock:
                _cache[key] = cached
        out.append(cached)
    # import_id is research-<second-resolution time>-<random suffix>: imports within the same second must be
    # ordered by their enforced revision chain, never by the random suffix.
    return sorted(out, key=lambda e: (e['import_id'][:len('research-YYYYMMDDTHHMMSSZ')], e['revision_number'],
                                      e['import_id']))


def load_envelope(config, meeting_id, import_id):
    if not isinstance(import_id, str) or not IMPORT_ID.fullmatch(import_id):
        raise WorkbenchError('invalid_import_id', 'Invalid research revision identifier', 400)
    for env in list_envelopes(config, meeting_id):
        if env['import_id'] == import_id:
            return env
    raise WorkbenchError('revision_not_found', 'Research revision not found', 404)


# ---------------------------------------------------------------- freshness
def derive_freshness(envelope, envelopes, register, ident, associations, package_shas=None):
    """Freshness of one stored revision against the current local state. Pure function.

    package_shas: SHA-256s of the documents the research packages contained (agenda and supporting files),
    used only to order versions registered in the same second as the snapshot.
    superseded > stale > reconciliation_pending > update_available > current_as_of_last_check >
    freshness_unknown. Returns {status, reasons, last_successful_source_check}."""
    reasons = []
    later = [e for e in envelopes if e['record_id'] == envelope['record_id']
             and e['revision_number'] > envelope['revision_number']]
    if later:
        reasons.append({'status': 'superseded', 'code': 'newer_research_revision',
                        'message': f'Revision {later[-1]["revision_id"]} replaces this research'})
    reg_versions = register['versions']
    used = set(envelope['resolved']['used_document_versions'])
    for vid in sorted(used):
        version = reg_versions.get(vid)
        if version and version['supersession_status'] == 'superseded':
            reasons.append({'status': 'stale', 'code': 'source_version_superseded',
                            'message': f'{version["filename"]} ({vid}) was superseded by '
                                       f'{", ".join(version["superseded_by"])}'})
        if version and version['supplemented_by']:
            reasons.append({'status': 'update_available', 'code': 'supplementary_version_available',
                            'message': f'{version["filename"]} ({vid}) has supplementary version(s) '
                                       f'{", ".join(version["supplemented_by"])}'})
    # Agenda changes for covered items in newer processed agenda versions.
    order = [v['agenda_sha256'] for v in ident['versions']]
    for item in envelope['resolved']['items']:
        if item['coverage'] == 'referenced':
            continue
        used_shas = [v['agenda_sha256'] for v in item['item_versions'] if v['agenda_sha256'] in order]
        if not used_shas:
            continue
        newest_used = max(order.index(s) for s in used_shas)
        for version in ident['versions'][newest_used + 1:]:
            mapped = [i for i in version['items'] if i['item_key'] == item['item_key']]
            ambiguous = [i for i in version['items'] if i['mapping_status'] == 'ambiguous'
                         and item['item_key'] in i['candidates']]
            label = f'item {item["displayed_number"]} in agenda version {version["document_version_id"]}'
            if ambiguous:
                reasons.append({'status': 'reconciliation_pending', 'code': 'ambiguous_item_mapping',
                                'message': f'Identity of {label} is ambiguous and needs operator review'})
            elif not mapped:
                reasons.append({'status': 'stale', 'code': 'item_removed_in_newer_agenda',
                                'message': f'{label}: item no longer present'})
            elif mapped[0]['mapping_status'] in ('modified', 'operator_matched'):
                reasons.append({'status': 'stale', 'code': 'item_changed_in_newer_agenda',
                                'message': f'{label}: content changed (now {mapped[0]["number"]})'})
    # Supporting-document associations the research relied on.
    for vid in sorted(used):
        version = reg_versions.get(vid)
        if not version or version['research_role'] in versions.AGENDA_ROLES:
            continue
        active = [k for k, d in associations.items() if d['document']['sha256'] == version['sha256']
                  and d['state'] in reviews.ACTIVE_STATES]
        if vid in envelope['resolved'].get('stale_associations_at_import', []) or not active:
            reasons.append({'status': 'reconciliation_pending', 'code': 'supporting_association_not_active',
                            'message': f'{version["filename"]} is no longer associated with an item'})
    # New material released after the research snapshot.
    snapshot = envelope['resolved'].get('evidence_snapshot_at') or envelope['imported_at']
    covered_numbers = {v['displayed_number'] for i in envelope['resolved']['items'] for v in i['item_versions']}
    # Timestamps have one-second resolution. A version registered in the same second as the snapshot is
    # known to predate the export only if the append-only source register places it at or before a document
    # the research used or the package contained; otherwise its order is unknown and it is never silently
    # treated as already reflected in the research.
    position = {v['sha256']: i for i, v in enumerate(reg_versions.values())}
    known = {reg_versions[vid]['sha256'] for vid in used if vid in reg_versions} | set(package_shas or ())
    known_before = max((position[s] for s in known if s in position), default=-1)
    for version in sorted(reg_versions.values(), key=lambda v: v['document_version_id']):
        if version['document_version_id'] in used or version['research_role'] in versions.AGENDA_ROLES:
            continue
        ingested = version.get('ingested_at') or ''
        newer = ingested > snapshot
        same_second = (bool(ingested) and ingested == snapshot
                       and position.get(version['sha256'], len(position)) > known_before)
        associated = [d['item'] for d in associations.values() if d['document']['sha256'] == version['sha256']
                      and d['state'] in reviews.ACTIVE_STATES and d['item'] in covered_numbers]
        if version['research_role'] in versions.OUTCOME_ROLES:
            reasons.append({'status': 'update_available', 'code': 'official_outcome_document_available',
                            'message': f'{version["filename"]} ({version["research_role"].replace("_", " ")}) is '
                                       'registered and not yet reflected in this research'})
        elif associated:
            reasons.append({'status': 'update_available', 'code': 'new_supporting_evidence_for_item',
                            'message': f'{version["filename"]} is associated with item(s) {", ".join(sorted(associated))} '
                                       'and is not used by this research'})
        elif newer:
            reasons.append({'status': 'update_available', 'code': 'new_release_not_assessed',
                            'message': f'{version["filename"]} was registered after the research package was '
                                       'exported; relevance not assessed'})
        elif same_second:
            reasons.append({'status': 'update_available', 'code': 'new_release_not_assessed',
                            'message': f'{version["filename"]} was registered in the same second as the research '
                                       'package export, so their order is unknown; relevance not assessed'})
    newest_agenda = ident['versions'][-1]['agenda_sha256'] if ident['versions'] else None
    if newest_agenda and len(ident['versions']) > 1 and envelope['resolved']['items'] and all(newest_agenda not in [v['agenda_sha256'] for v in i['item_versions']]
                             for i in envelope['resolved']['items']) and not any(
            r['status'] == 'stale' for r in reasons):
        reasons.append({'status': 'update_available', 'code': 'newer_agenda_version_processed',
                        'message': 'A newer agenda version was processed; covered items appear unchanged'})
    last = register.get('last_successful_source_check')
    if last and last.get('result') == 'new_releases_found' and last['checked_at'] >= snapshot:
        reasons.append({'status': 'update_available', 'code': 'new_release_reported_by_source_check',
                        'message': f'Manual source check on {last["checked_at"]} found new releases'})
    if reasons:
        status = max((r['status'] for r in reasons), key=lambda s: FRESHNESS_RANK[s])
    elif last and last.get('result') == 'no_new_releases_found' and last['checked_at'] >= snapshot:
        status = 'current_as_of_last_check'
        reasons.append({'status': status, 'code': 'manual_source_check',
                        'message': f'No new releases found by the manual source check on {last["checked_at"]} '
                                   '(not an automated portal check)'})
    else:
        status = 'freshness_unknown'
        reasons.append({'status': status, 'code': 'no_source_check_since_research',
                        'message': 'No manual check of the official source has been recorded since the research '
                                   'package was exported; a successful import does not establish currency'})
    return {'status': status, 'reasons': reasons, 'last_successful_source_check': last}


# ---------------------------------------------------------------- views
def _package_shas(config, meeting_id, export_id):
    """Agenda and supporting-document SHA-256s recorded in an export index; empty if it cannot be read."""
    if not isinstance(export_id, str) or not EXPORT_ID.fullmatch(export_id):
        return set()
    try:
        index = read_json(resolve_within(storage.meeting_dir(config, meeting_id), 'exports', export_id,
                                         'research-index.json'))
    except (OSError, ValueError, WorkbenchError):
        return set()
    docs = [index.get('agenda') or {}] + [d for d in index.get('supporting_documents') or [] if isinstance(d, dict)]
    return {d['sha256'] for d in docs if isinstance(d.get('sha256'), str)}


def _state(config, meeting_id):
    envelopes = list_envelopes(config, meeting_id)
    export_ids = {p.get('export_id') for e in envelopes for p in e['resolved'].get('packages') or []}
    return {'envelopes': envelopes, 'register': versions.register(config, meeting_id),
            'identity': identity.resolve(config, meeting_id), 'associations': reviews.current_state(config, meeting_id),
            'package_shas': {x: _package_shas(config, meeting_id, x) for x in export_ids}}


def _freshness(env, state):
    shas = set().union(*(state['package_shas'].get(p.get('export_id'), set())
                         for p in env['resolved'].get('packages') or []))
    return derive_freshness(env, state['envelopes'], state['register'], state['identity'], state['associations'],
                            shas)


def summarize(config, meeting_id, envelope, state=None):
    state = state or _state(config, meeting_id)
    record = envelope['record']
    fresh = _freshness(envelope, state)
    return {'import_id': envelope['import_id'], 'record_id': envelope['record_id'],
            'revision_id': envelope['revision_id'], 'revision_number': envelope['revision_number'],
            'supersedes_revision_id': envelope['supersedes_revision_id'], 'imported_at': envelope['imported_at'],
            'lifecycle_stage': envelope['lifecycle_stage'], 'verification': envelope['verification'],
            'approved_uses': [], 'freshness': fresh['status'], 'freshness_reasons': fresh['reasons'],
            'items': [{'item_key': i['item_key'], 'displayed_number': i['displayed_number'], 'coverage': i['coverage']}
                      for i in envelope['resolved']['items']],
            'counts': {name: len(record.get(name) or []) for name in
                       ('evidence', 'claims', 'financial_facts', 'recommendations', 'outcomes', 'questions', 'issues')},
            'warnings': len(envelope['validation']['warnings']), 'flags': len(envelope['validation']['flags']),
            'last_successful_source_check': fresh['last_successful_source_check'],
            'producer': {k: record['producer'].get(k) for k in ('kind', 'provider', 'model')}}


def overview(config, meeting_id, run_id=None):
    state = _state(config, meeting_id)
    records = {}
    for env in state['envelopes']:
        records.setdefault(env['record_id'], []).append(summarize(config, meeting_id, env, state))
    inventory = [{'record_id': rid, 'latest': revs[-1], 'revisions': revs} for rid, revs in sorted(records.items())]
    reg = state['register']
    return {'records': inventory, 'items': item_progress(config, meeting_id, run_id, state, inventory),
            'last_successful_source_check': reg['last_successful_source_check'],
            'source_checks': reg['source_checks'][-20:],
            'agenda_versions': [{k: v[k] for k in ('agenda_sha256', 'document_version_id', 'filename', 'baseline',
                                                   'latest_run_id', 'run_ids')}
                                | {'mapping_counts': _mapping_counts(v), 'items': [_public_item(i) for i in v['items']],
                                   'removed': v['removed']}
                                for v in state['identity']['versions']],
            'dimensions': DIMENSIONS, 'approval_controls': 'not_available_fail_closed'}


def _public_item(item):
    return {k: item.get(k) for k in ('number', 'title', 'item_key', 'item_version_id', 'mapping_status', 'basis',
                                     'previous_number', 'candidates', 'status', 'start_page', 'end_page',
                                     'operator_resolution')}


def _mapping_counts(version):
    counts = {}
    for item in version['items']:
        counts[item['mapping_status']] = counts.get(item['mapping_status'], 0) + 1
    removed = len([r for r in version['removed'] if r['status'] == 'removed'])
    if removed:
        counts['removed'] = removed
    return counts


def item_progress(config, meeting_id, run_id, state, inventory):
    """Research progress per item number of the given run (default: newest run)."""
    runs = storage.list_runs(config, meeting_id)
    run_id = run_id or (runs[0]['run_id'] if runs else None)
    if not run_id:
        return {}
    version = next((v for v in state['identity']['versions'] if run_id in v['run_ids']), None)
    if version is None:
        return {}
    exported = reviews._research_items(config, meeting_id)
    progress = {}
    for item in version['items']:
        key = item['item_key']
        covering = []
        for rec in inventory:
            latest = rec['latest']
            for entry in latest['items']:
                if key and entry['item_key'] == key:
                    covering.append({'record_id': rec['record_id'], 'import_id': latest['import_id'],
                                     'revision_id': latest['revision_id'], 'coverage': entry['coverage'],
                                     'freshness': latest['freshness']})
        coverages = {c['coverage'] for c in covering}
        if 'full' in coverages:
            stage = 'analyzed_unverified'
        elif 'partial' in coverages:
            stage = 'partially_analyzed_unverified'
        elif item['number'] in exported:
            stage = 'exported'
        else:
            stage = 'not_started'
        analysed = [c for c in covering if c['coverage'] != 'referenced']
        freshness = max((c['freshness'] for c in analysed), key=lambda s: FRESHNESS_RANK[s], default=None)
        progress[item['number']] = {'item_key': key, 'mapping_status': item['mapping_status'],
                                    'research_progress': stage, 'freshness': freshness, 'records': covering}
    return progress


def detail(config, meeting_id, import_id):
    state = _state(config, meeting_id)
    env = next((e for e in state['envelopes'] if e['import_id'] == import_id), None)
    if env is None:
        load_envelope(config, meeting_id, import_id)  # raises the right error
    summary = summarize(config, meeting_id, env, state)
    reg = state['register']['versions']
    used = []
    for vid in env['resolved']['used_document_versions']:
        version = reg.get(vid)
        used.append({'document_version_id': vid, 'filename': version['filename'] if version else None,
                     'research_role': version['research_role'] if version else None,
                     'sha256': version['sha256'] if version else None,
                     'pages': version['pages'] if version else None,
                     'source_url': version['source_url'] if version else None,
                     'supersession_status': version['supersession_status'] if version else 'not_registered',
                     'superseded_by': version['superseded_by'] if version else []})
    history = [summarize(config, meeting_id, e, state) for e in state['envelopes'] if e['record_id'] == env['record_id']]
    return {'summary': summary, 'record': env['record'], 'source_versions': used,
            'validation': env['validation'], 'resolved': env['resolved'], 'history': history,
            'source_file': env['source_file'], 'operator': env['operator'],
            'text_trust': 'untrusted_research_content'}


DIMENSIONS = {
    'attachment_review': 'Operator decisions on item <-> supporting document associations (review log).',
    'extraction_review': 'Processor boundary/extraction review; no operator boundary review exists yet.',
    'boundary_verification': 'Not performed: item and attachment page ranges are unverified processor output.',
    'research_progress': 'not started -> exported -> analyzed (unverified); derived from exports and imported research.',
    'research_freshness': 'Derived from sources, versions, identities and manual source checks; unknown without a check.',
    'evidence_verification': 'Not available in this version: no evidence has been verified.',
    'downstream_approval': 'Not available in this version (fails closed): no research is approved for any use.',
}


def approval_unavailable():
    raise WorkbenchError('not_available_fail_closed',
                         'Evidence review, approval for downstream use and release are not implemented in this '
                         'version; no research record can be approved or released', 501)


def research_context(config, meeting_id, run_id, items, supporting_shas):
    """Identities a researcher needs to produce a conforming record for an export (sidecar file)."""
    meeting = storage.load_meeting(config, meeting_id)
    reg = versions.register(config, meeting_id)
    ident = identity.resolve(config, meeting_id)
    version = next((v for v in ident['versions'] if run_id in v['run_ids']), None)
    by_number = {i['number']: i for i in version['items']} if version else {}
    agenda_vid = version['document_version_id'] if version else None
    docs = []
    for v in reg['versions'].values():
        if v['document_version_id'] == agenda_vid or v['sha256'] in supporting_shas:
            docs.append({'document_id': v['document_id'], 'role': v['research_role'], 'registration': 'registered',
                         'versions': [{'document_version_id': v['document_version_id'], 'filename': v['filename'],
                                       'sha256': v['sha256'], 'page_count': v['pages'], 'source_url': v['source_url'],
                                       'publication_date': v['publication_date']}]})
    return {'schema': 'civic-records-index/research-context', 'schema_version': '1.0',
            'research_record_schema': {'schema': SCHEMA_ID, 'schema_version': SCHEMA_VERSION,
                                       'file': 'research-record-1.0.schema.json'},
            'prompt': {'prompt_id': 'civic-records-index/research-prompt', 'prompt_version': '1.0'},
            'meeting': {k: meeting.get(k) for k in ('meeting_id', 'municipality', 'meeting_body', 'meeting_date')},
            'run_id': run_id,
            'agenda_items': [{'item_key': by_number.get(n, {}).get('item_key'), 'displayed_number': n,
                              'title_untrusted': by_number.get(n, {}).get('title'),
                              'item_version_id': by_number.get(n, {}).get('item_version_id'),
                              'document_version_id': agenda_vid,
                              'identity_status': by_number.get(n, {}).get('mapping_status'),
                              'start_page': by_number.get(n, {}).get('start_page'),
                              'end_page': by_number.get(n, {}).get('end_page')} for n in items],
            'source_documents': docs,
            'notes': ['Copy these identifiers exactly; never invent identifiers, URLs, dates or pages.',
                      'item_key is null when the item identity is ambiguous: such items cannot be researched until an '
                      'operator resolves the mapping.',
                      'source_url null means unknown; keep it null.']}


def outputs_state(config, meeting_id, import_id):
    data = detail(config, meeting_id, import_id)
    data['meeting'] = storage.load_meeting(config, meeting_id)
    return data
