"""Meeting workspaces on the local filesystem.

Layout (all outside Git, under <data_root>/Workbench/Meetings/<meeting-id>/):
    meeting.json        meeting details (written once at creation; never rewritten)
    sources.json        document register: filename, role, optional official URL, SHA-256, size, pages
    sources/            source PDFs exactly as received (read-only attribute set; never modified)
    runs/<run-id>/      processor output; created and finalized by tools.item_packages; never modified
    jobs/<job-id>.json  processing job records
    reviews.jsonl       append-only operator review decisions (separate from processor manifests)
    document-versions.jsonl  append-only document-version statements and manual source checks
    item-identities.jsonl    append-only operator resolutions of ambiguous agenda-item identities
    exports/<id>/       research packages
    research/           imported research records (immutable revisions) and research-log.jsonl
    cache/previews/     rasterized page previews (regenerable)

Every path is derived from validated identifiers and re-checked to resolve inside the meeting
workspace; links/junctions inside a workspace are refused.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import threading
from pathlib import Path

from tools.pdf_common import InputValidationError, check_collisions, safe_component, validate_source_url

MEETING_ID = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$')
RUN_ID = re.compile(r'^run-\d{8}T\d{6}Z-[0-9a-f]{6}$')
JOB_ID = re.compile(r'^job-\d{8}T\d{6}Z-[0-9a-f]{6}$')
EXPORT_ID = re.compile(r'^export-\d{8}T\d{6}Z-[0-9a-f]{6}$')
ITEM_NUMBER = re.compile(r'^\d{1,3}(?:\.\d{1,3}){1,4}$')
ATTACHMENT_FOLDER = re.compile(r'^attachment-\d{1,3}$')
# Original filenames are kept (external appendix matching is filename-based), so they are validated
# rather than rewritten: a conservative portable subset, always ending in .pdf.
SOURCE_FILENAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 ._()&,+\'-]{0,115}\.[Pp][Dd][Ff]$')
ROLES = ('primary_agenda', 'consolidated_agenda', 'supporting')
ROLE_LABELS = {'primary_agenda': 'Primary agenda (full package)',
               'consolidated_agenda': 'Consolidated agenda (retained for review; not merged)',
               'supporting': 'Supporting document'}
PDF_HEADER_WINDOW = 1024
COPY_CHUNK = 1024 * 1024

_write_lock = threading.RLock()


class WorkbenchError(Exception):
    """Expected, user-facing failure with a stable code and an HTTP status."""

    def __init__(self, code, message, status=400, **details):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details

    def to_dict(self):
        return {'code': self.code, 'message': self.message, 'details': self.details}


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def timestamp():
    return utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')


def new_id(prefix):
    return f'{prefix}-{utcnow().strftime("%Y%m%dT%H%M%SZ")}-{secrets.token_hex(3)}'


def number_key(number):
    return tuple(int(part) for part in str(number).split('.'))


# ---------------------------------------------------------------- safe paths
def _is_link(path: Path) -> bool:
    is_junction = getattr(path, 'is_junction', None)
    return path.is_symlink() or bool(is_junction and is_junction())


def resolve_within(base: Path, *parts: str) -> Path:
    """Join validated single components to base and prove the result stays inside it.

    Each part must be a portable single path component (no separators, traversal, device
    names or drive prefixes). Existing links/junctions below base are refused, so a planted
    link cannot redirect reads or writes outside the workspace."""
    base = Path(base)
    current = base
    for part in parts:
        try:
            safe_component(part, 'path component')
        except InputValidationError as exc:
            raise WorkbenchError('unsafe_path', 'Path outside the meeting workspace was refused', 400,
                                 component=str(part)[:130]) from exc
        current = current / part
        if _is_link(current):
            raise WorkbenchError('unsafe_path', 'Links inside the workspace are not followed', 400)
    resolved = current.resolve()
    if not resolved.is_relative_to(base.resolve()):
        raise WorkbenchError('unsafe_path', 'Path outside the meeting workspace was refused', 400)
    return resolved


def read_json(path: Path, max_bytes=64 * 2 ** 20):
    if path.stat().st_size > max_bytes:
        raise WorkbenchError('file_too_large', f'{path.name} is too large to load', 500)
    return json.loads(path.read_text(encoding='utf-8'))


def write_json_atomic(path: Path, data):
    tmp = path.with_name(f'.{path.name}.{secrets.token_hex(4)}.tmp')
    with tmp.open('x', encoding='utf-8', newline='\n') as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write('\n')
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def write_json_new(path: Path, data):
    """Create a JSON file that must not already exist."""
    with path.open('x', encoding='utf-8', newline='\n') as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write('\n')


# ---------------------------------------------------------------- meetings
def validate_meeting_id(meeting_id):
    if not isinstance(meeting_id, str) or not MEETING_ID.fullmatch(meeting_id):
        raise WorkbenchError('invalid_meeting_id', 'Meeting ID must be 1-64 lowercase letters, digits or hyphens', 400)
    return meeting_id


def slugify(*parts):
    text = '-'.join(str(p) for p in parts if p)
    text = re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')
    return re.sub(r'-{2,}', '-', text)[:64].strip('-')


def _field(form, name, label, max_len, required=True):
    value = form.get(name, '')
    if not isinstance(value, str):
        raise WorkbenchError('invalid_field', f'{label} must be text', 400, field=name)
    value = ' '.join(value.split())
    if required and not value:
        raise WorkbenchError('missing_field', f'{label} is required', 400, field=name)
    if len(value) > max_len:
        raise WorkbenchError('invalid_field', f'{label} must be at most {max_len} characters', 400, field=name)
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise WorkbenchError('invalid_field', f'{label} contains control characters', 400, field=name)
    return value


def meeting_dir(config, meeting_id) -> Path:
    validate_meeting_id(meeting_id)
    path = resolve_within(config.meetings_root, meeting_id)
    if not (path / 'meeting.json').is_file():
        raise WorkbenchError('meeting_not_found', 'Meeting not found', 404, meeting_id=meeting_id)
    return path


def create_meeting(config, form):
    municipality = _field(form, 'municipality', 'Municipality', 120)
    body = _field(form, 'meeting_body', 'Meeting body', 120)
    date_text = _field(form, 'meeting_date', 'Meeting date', 10)
    try:
        meeting_date = dt.date.fromisoformat(date_text)
    except ValueError:
        raise WorkbenchError('invalid_field', 'Meeting date must be YYYY-MM-DD', 400, field='meeting_date') from None
    title = _field(form, 'title', 'Title', 300)
    meeting_id = _field(form, 'meeting_id', 'Local identifier', 64, required=False) or slugify(
        municipality, body, meeting_date.isoformat())
    validate_meeting_id(meeting_id)
    config.meetings_root.mkdir(parents=True, exist_ok=True)
    path = resolve_within(config.meetings_root, meeting_id)
    with _write_lock:
        try:
            path.mkdir()
        except FileExistsError:
            raise WorkbenchError('meeting_exists', f'A meeting with identifier {meeting_id!r} already exists', 409,
                                 meeting_id=meeting_id) from None
        for sub in ('sources', 'runs', 'jobs', 'exports', 'cache'):
            (path / sub).mkdir()
        meeting = {'schema': 'civic-records-index/workbench-meeting', 'schema_version': '1.0',
                   'meeting_id': meeting_id, 'municipality': municipality, 'meeting_body': body,
                   'meeting_date': meeting_date.isoformat(), 'title': title, 'created_at': timestamp(),
                   'status_note': 'Local research workspace; nothing here is verified or published.'}
        write_json_new(path / 'meeting.json', meeting)
        write_json_new(path / 'sources.json', {'schema': 'civic-records-index/workbench-sources',
                                               'schema_version': '1.0', 'documents': []})
    return meeting


def load_meeting(config, meeting_id):
    return read_json(meeting_dir(config, meeting_id) / 'meeting.json')


def list_meetings(config):
    root = config.meetings_root
    if not root.is_dir():
        return []
    meetings = []
    for path in root.iterdir():
        if not MEETING_ID.fullmatch(path.name) or _is_link(path) or not (path / 'meeting.json').is_file():
            continue
        try:
            meeting = read_json(path / 'meeting.json')
        except (OSError, ValueError, WorkbenchError):
            continue
        runs = list_runs(config, path.name)
        meeting['runs'] = len(runs)
        meeting['latest_run'] = runs[0] if runs else None
        meeting['documents'] = len(load_sources(config, path.name))
        meetings.append(meeting)
    meetings.sort(key=lambda m: (m.get('meeting_date', ''), m['meeting_id']), reverse=True)
    return meetings


# ---------------------------------------------------------------- documents
def load_sources(config, meeting_id):
    return read_json(meeting_dir(config, meeting_id) / 'sources.json')['documents']


def save_sources(config, meeting_id, documents):
    path = meeting_dir(config, meeting_id) / 'sources.json'
    write_json_atomic(path, {'schema': 'civic-records-index/workbench-sources', 'schema_version': '1.0',
                             'documents': documents})


def validate_source_filename(name):
    if not isinstance(name, str) or not SOURCE_FILENAME.fullmatch(name) or '..' in name:
        raise WorkbenchError('invalid_filename',
                             'File names must be plain portable names ending in .pdf (letters, digits, spaces and . _ - ( ) & , + \')',
                             400, filename=str(name)[:130])
    try:
        safe_component(name, 'file name')
    except InputValidationError as exc:
        raise WorkbenchError(exc.code, exc.message, 400, filename=name) from None
    return name


def validate_role(role):
    if role not in ROLES:
        raise WorkbenchError('invalid_role', f'Document role must be one of {", ".join(ROLES)}', 400, role=str(role)[:40])
    return role


def validate_url(url):
    url = (url or '').strip()
    if not url:
        return None
    try:
        return validate_source_url(url)
    except InputValidationError:
        raise WorkbenchError('invalid_source_url', 'Official source URL must be an http(s) URL without spaces', 400) from None


def check_roles(documents):
    for role in ('primary_agenda', 'consolidated_agenda'):
        if sum(d['role'] == role for d in documents) > 1:
            raise WorkbenchError('duplicate_role', f'Only one {ROLE_LABELS[role].lower()} is allowed per meeting', 400)


def source_path(config, meeting_id, filename) -> Path:
    validate_source_filename(filename)
    documents = {d['filename']: d for d in load_sources(config, meeting_id)}
    if filename not in documents:
        raise WorkbenchError('document_not_found', 'Document not found in this meeting', 404)
    return resolve_within(meeting_dir(config, meeting_id), 'sources', filename)


def ingest_documents(config, meeting_id, uploads, inspect=None):
    """Validate and store uploaded PDFs as-is.

    uploads: list of dicts {filename, stream, role, source_url}. Checks run before anything is
    kept: names, roles, URLs, per-file and aggregate sizes, file count and the PDF header. Each
    file is streamed to a private staging folder while hashing; `inspect(path)` (a subprocess
    call) may validate the PDF and return {'pages': n}. All files are accepted or none are."""
    folder = meeting_dir(config, meeting_id)
    existing = load_sources(config, meeting_id)
    if not uploads:
        raise WorkbenchError('no_files', 'Select at least one PDF', 400)
    if len(existing) + len(uploads) > config.max_files:
        raise WorkbenchError('too_many_files', f'A meeting may hold at most {config.max_files} documents', 400)
    names = [validate_source_filename(u['filename']) for u in uploads]
    try:
        check_collisions([d['filename'] for d in existing] + names, 'document file name')
    except InputValidationError:
        raise WorkbenchError('duplicate_filename', 'A document with the same name (ignoring case) already exists', 409,
                             filenames=names) from None
    planned = [dict(filename=name, role=validate_role(u.get('role')), source_url=validate_url(u.get('source_url')))
               for name, u in zip(names, uploads)]
    check_roles(existing + planned)
    budget = config.max_total_bytes - sum(d['bytes'] for d in existing)
    staging = resolve_within(folder, 'sources', f'.incoming-{secrets.token_hex(6)}')
    staging.mkdir()
    try:
        for doc, upload in zip(planned, uploads):
            target = staging / doc['filename']
            digest, size, head = hashlib.sha256(), 0, b''
            with target.open('xb') as out:
                while chunk := upload['stream'].read(COPY_CHUNK):
                    size += len(chunk)
                    if size > config.max_file_bytes:
                        raise WorkbenchError('file_too_large', f'{doc["filename"]} exceeds {config.max_file_mb} MB', 413)
                    if size > budget:
                        raise WorkbenchError('total_size_exceeded',
                                             f'Documents for this meeting would exceed {config.max_total_mb} MB', 413)
                    if len(head) < PDF_HEADER_WINDOW:
                        head += chunk[:PDF_HEADER_WINDOW - len(head)]
                    digest.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise WorkbenchError('empty_file', f'{doc["filename"]} is empty', 400)
            if b'%PDF-' not in head:
                raise WorkbenchError('not_a_pdf', f'{doc["filename"]} is not a PDF (no PDF header)', 400)
            budget -= size
            doc.update(sha256=digest.hexdigest(), bytes=size, added_at=timestamp(), pages=None)
        hashes = [d['sha256'] for d in existing]
        for doc in planned:
            if doc['sha256'] in hashes:
                raise WorkbenchError('duplicate_content', f'{doc["filename"]} has the same content as another document '
                                     '(identical content is the same document version; nothing new was added)',
                                     409, sha256=doc['sha256'], classification='identical_content',
                                     document_version_id=f'dv-{doc["sha256"][:16]}')
            hashes.append(doc['sha256'])
        if inspect is not None:
            page_budget = config.max_total_pages - sum(d.get('pages') or 0 for d in existing)
            for doc in planned:
                info = inspect(staging / doc['filename'], doc)
                pages = info.get('pages')
                if type(pages) is not int or pages < 1:
                    raise WorkbenchError('invalid_pdf', f'{doc["filename"]} reported no pages', 400)
                if info.get('sha256') and info['sha256'] != doc['sha256']:
                    raise WorkbenchError('source_changed', f'{doc["filename"]} changed during validation', 409)
                if pages > config.max_pages_per_file:
                    raise WorkbenchError('too_many_pages', f'{doc["filename"]} has {pages} pages; the limit is '
                                         f'{config.max_pages_per_file} per file', 413)
                page_budget -= pages
                if page_budget < 0:
                    raise WorkbenchError('total_pages_exceeded',
                                         f'Documents for this meeting would exceed {config.max_total_pages} pages', 413)
                doc['pages'] = pages
                doc['active_content_detected'] = _active_summary(info.get('active_content_detected'))
        with _write_lock:
            # Re-check everything against the register as it is now: another upload may have
            # completed while these files were being validated.
            current = load_sources(config, meeting_id)
            _check_against(config, current, planned)
            moved = []
            try:
                for doc in planned:
                    final = resolve_within(folder, 'sources', doc['filename'])
                    if final.exists():
                        raise WorkbenchError('duplicate_filename', f'{doc["filename"]} already exists', 409)
                    os.rename(staging / doc['filename'], final)
                    moved.append(final)
                    os.chmod(final, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
                save_sources(config, meeting_id, current + planned)
            except BaseException:
                for path in moved:  # all or nothing: no unregistered file is left in sources/
                    _remove_readonly(path)
                raise
        return planned
    finally:
        rmtree(staging)


def _active_summary(detected):
    """Compact record of active-content keys found by the validation worker (detection only)."""
    keys = (detected or {}).get('keys', {}) if isinstance(detected, dict) else {}
    return {'keys': {str(k)[:40]: int(v) for k, v in list(keys.items())[:40] if isinstance(v, int)},
            'scanned': isinstance(detected, dict)}


def _check_against(config, current, planned):
    names = [d['filename'] for d in planned]
    try:
        check_collisions([d['filename'] for d in current] + names, 'document file name')
    except InputValidationError:
        raise WorkbenchError('duplicate_filename', 'A document with the same name (ignoring case) already exists', 409,
                             filenames=names) from None
    check_roles(current + planned)
    if len(current) + len(planned) > config.max_files:
        raise WorkbenchError('too_many_files', f'A meeting may hold at most {config.max_files} documents', 400)
    if sum(d['bytes'] for d in current + planned) > config.max_total_bytes:
        raise WorkbenchError('total_size_exceeded', f'Documents for this meeting would exceed {config.max_total_mb} MB', 413)
    if sum(d.get('pages') or 0 for d in current + planned) > config.max_total_pages:
        raise WorkbenchError('total_pages_exceeded',
                             f'Documents for this meeting would exceed {config.max_total_pages} pages', 413)
    hashes = {d['sha256'] for d in current}
    for doc in planned:
        if doc['sha256'] in hashes:
            raise WorkbenchError('duplicate_content', f'{doc["filename"]} has the same content as another document',
                                 409, sha256=doc['sha256'])


def _remove_readonly(path):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        os.remove(path)
    except FileNotFoundError:
        pass


def _force_remove(func, path, _exc_info):
    """shutil.rmtree error hook: clear the Windows read-only attribute and retry once."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


def rmtree(path):
    """Remove a private temporary tree, clearing read-only attributes; never raises."""
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_remove)
    else:  # pragma: no cover - Python 3.11
        shutil.rmtree(path, onerror=_force_remove)


def cleanup_interrupted(config, meeting_folder: Path) -> list[str]:
    """Remove private temporary files a stopped workbench (or a killed worker) may have left in a
    meeting workspace: upload staging folders, export staging folders and partial preview images.
    Registered sources, runs, exports, reviews and job records are never touched."""
    removed = []
    targets = [(meeting_folder / 'sources', '.incoming-*', True),
               (meeting_folder / 'exports', '.export-*.staging', True),
               (meeting_folder / 'cache' / 'previews', '*.tmp', False),
               (meeting_folder / 'jobs', '.job-*.tmp', False),
               (meeting_folder / 'research' / 'revisions', '.research-*.tmp', False),
               (meeting_folder, '.*.tmp', False)]
    for parent, pattern, is_dir in targets:
        if not parent.is_dir() or _is_link(parent):
            continue
        for path in parent.glob(pattern):
            if _is_link(path) or path.is_dir() != is_dir:
                continue
            if is_dir:
                rmtree(path)
            else:
                _remove_readonly(path)
            removed.append(path.relative_to(meeting_folder).as_posix())
    return removed


def update_document(config, meeting_id, filename, role=None, source_url=None):
    """Change a document's recorded role or official URL (metadata only; the file is untouched)."""
    validate_source_filename(filename)
    with _write_lock:
        documents = load_sources(config, meeting_id)
        matches = [d for d in documents if d['filename'] == filename]
        if not matches:
            raise WorkbenchError('document_not_found', 'Document not found in this meeting', 404)
        doc = matches[0]
        if role is not None:
            doc['role'] = validate_role(role)
        if source_url is not None:
            doc['source_url'] = validate_url(source_url)
        check_roles(documents)
        doc['updated_at'] = timestamp()
        save_sources(config, meeting_id, documents)
        return doc


# ---------------------------------------------------------------- runs
def run_dir(config, meeting_id, run_id) -> Path:
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise WorkbenchError('invalid_run_id', 'Invalid run identifier', 400)
    path = resolve_within(meeting_dir(config, meeting_id), 'runs', run_id)
    if not (path / 'manifest.json').is_file():
        raise WorkbenchError('run_not_found', 'Processing run not found', 404)
    return path


def list_runs(config, meeting_id):
    """Finalized processor runs, newest first, joined with their job records when available."""
    folder = meeting_dir(config, meeting_id)
    jobs = {}
    for path in (folder / 'jobs').glob('job-*.json'):
        try:
            job = read_json(path)
        except (OSError, ValueError, WorkbenchError):
            continue
        if job.get('run_id'):
            jobs[job['run_id']] = job
    runs = []
    for path in (folder / 'runs').iterdir() if (folder / 'runs').is_dir() else []:
        if not RUN_ID.fullmatch(path.name) or _is_link(path) or not (path / 'manifest.json').is_file():
            continue
        job = jobs.get(path.name, {})
        runs.append({'run_id': path.name, 'status': job.get('status', 'completed'),
                     'job_id': job.get('job_id'), 'finished_at': job.get('finished_at'),
                     'stats': job.get('stats')})
    runs.sort(key=lambda r: r['run_id'], reverse=True)
    return runs
