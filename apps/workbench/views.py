"""HTTP routes. HTML pages are thin shells; data is served as JSON and inserted by static/app.js
as text (never as HTML). Uploaded and extracted content is always treated as untrusted."""
from __future__ import annotations

import logging
import os

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, send_file, url_for

from apps.workbench import exports, identity, research, research_outputs, reviews, storage, versions, workspace
from apps.workbench.storage import ROLE_LABELS, WorkbenchError, resolve_within
from apps.workbench.subprocesses import run_worker

bp = Blueprint('workbench', __name__)
log = logging.getLogger('workbench')


def cfg():
    return current_app.config['WORKBENCH']


def jobs():
    return current_app.extensions['workbench_jobs']


def ok(**data):
    return jsonify(ok=True, **data)


@bp.app_errorhandler(Exception)
def unexpected(exc):
    if isinstance(exc, WorkbenchError):
        return jsonify(ok=False, error=exc.to_dict()), exc.status
    from werkzeug.exceptions import HTTPException
    if isinstance(exc, HTTPException):
        if request.path.startswith('/api/') or request.method != 'GET':
            return jsonify(ok=False, error={'code': exc.name.lower().replace(' ', '_'),
                                            'message': exc.description or exc.name}), exc.code
        return exc
    log.exception('Unexpected workbench error')
    return jsonify(ok=False, error={'code': 'internal_error',
                                    'message': f'Unexpected error ({type(exc).__name__}); see the workbench console'}), 500


# ---------------------------------------------------------------- pages
@bp.get('/')
def library():
    return render_template('library.html', meetings=storage.list_meetings(cfg()), config=cfg(), active=jobs().active())


@bp.post('/meetings')
def create_meeting():
    try:
        meeting = storage.create_meeting(cfg(), request.form)
    except WorkbenchError as exc:
        return render_template('library.html', meetings=storage.list_meetings(cfg()), config=cfg(),
                               active=jobs().active(), error=exc.message, form=request.form), exc.status
    return redirect(url_for('workbench.meeting_page', meeting_id=meeting['meeting_id']), code=303)


@bp.get('/meetings/<meeting_id>')
def meeting_page(meeting_id):
    meeting = storage.load_meeting(cfg(), meeting_id)
    return render_template('meeting.html', meeting=meeting, meetings=storage.list_meetings(cfg()), config=cfg(),
                           roles=ROLE_LABELS)


# ---------------------------------------------------------------- meetings and documents
@bp.get('/api/meetings')
def api_meetings():
    return ok(meetings=storage.list_meetings(cfg()))


@bp.get('/api/meetings/<meeting_id>')
def api_meeting(meeting_id):
    config = cfg()
    meeting = storage.load_meeting(config, meeting_id)
    runs = storage.list_runs(config, meeting_id)
    run_id = request.args.get('run') or (runs[0]['run_id'] if runs else None)
    data = {'meeting': meeting, 'documents': storage.load_sources(config, meeting_id), 'runs': runs,
            'jobs': jobs().list(meeting_id)[:20], 'active_job': jobs().active(), 'run_id': run_id,
            'roles': ROLE_LABELS, 'exports': exports.list_exports(config, meeting_id),
            'limits': {k: getattr(config, k) for k in ('max_file_mb', 'max_total_mb', 'max_files',
                                                       'max_pages_per_file', 'max_total_pages',
                                                       'processing_timeout_seconds')}}
    if run_id:
        manifest = workspace.load_manifest(config, meeting_id, run_id)
        titles = workspace.structure_titles(config, meeting_id, run_id)
        data['run'] = workspace.run_summary(manifest, titles)
        data['tree'] = workspace.agenda_tree(manifest, titles)
        data['review'] = reviews.overview(config, meeting_id, run_id)
    return ok(**data)


def _inspect(path, doc):
    """Validate an uploaded PDF in a worker subprocess (never in this process)."""
    return run_worker(cfg(), 'info', path, doc['sha256'])


@bp.post('/api/meetings/<meeting_id>/documents')
def api_upload(meeting_id):
    storage.meeting_dir(cfg(), meeting_id)
    files = request.files.getlist('files')
    roles = request.form.getlist('roles')
    urls = request.form.getlist('source_urls')
    if len(roles) != len(files) or (urls and len(urls) != len(files)):
        raise WorkbenchError('invalid_upload', 'Each file needs a role (and an optional URL)', 400)
    uploads = [{'filename': f.filename, 'stream': f.stream, 'role': role, 'source_url': urls[n] if urls else None}
               for n, (f, role) in enumerate(zip(files, roles))]
    added = storage.ingest_documents(cfg(), meeting_id, uploads, inspect=_inspect)
    return ok(added=added, documents=storage.load_sources(cfg(), meeting_id))


@bp.post('/api/meetings/<meeting_id>/documents/<filename>')
def api_update_document(meeting_id, filename):
    body = request.get_json(silent=True) or {}
    doc = storage.update_document(cfg(), meeting_id, filename, role=body.get('role'), source_url=body.get('source_url'))
    return ok(document=doc)


# ---------------------------------------------------------------- processing
@bp.post('/api/meetings/<meeting_id>/process')
def api_process(meeting_id):
    body = request.get_json(silent=True) if request.is_json else None
    agenda = body.get('agenda') if isinstance(body, dict) else None
    return ok(job=jobs().start(meeting_id, agenda=agenda)), 202


@bp.get('/api/meetings/<meeting_id>/jobs/<job_id>')
def api_job(meeting_id, job_id):
    return ok(job=jobs().get(meeting_id, job_id))


@bp.get('/api/jobs/active')
def api_active_job():
    return ok(job=jobs().active())


# ---------------------------------------------------------------- items and previews
@bp.get('/api/meetings/<meeting_id>/runs/<run_id>/items/<item>')
def api_item(meeting_id, run_id, item):
    detail = workspace.item_detail(cfg(), meeting_id, run_id, item)
    state = reviews.current_state(cfg(), meeting_id)
    detail['reviews'] = [{**d, 'attachment_status': reviews.association_status(d)}
                         for d in state.values() if d['item'] == item]
    overview = reviews.overview(cfg(), meeting_id, run_id)
    detail['review_summary'] = overview['items'].get(item)
    detail['declarations'] = [d for d in overview['appendix_declarations'] if d['item'] == item]
    detail['history'] = reviews.item_history(cfg(), meeting_id, item)[-200:]
    return ok(**detail)


@bp.get('/api/meetings/<meeting_id>/runs/<run_id>/items/<item>/text')
def api_item_text(meeting_id, run_id, item):
    return ok(**workspace.item_text(cfg(), meeting_id, run_id, item, request.args.get('attachment')))


def _int_arg(name, default=None, low=1, high=100000):
    value = request.args.get(name, default)
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise WorkbenchError('invalid_parameter', f'{name} must be a whole number', 400) from None
    if not low <= value <= high:
        raise WorkbenchError('invalid_parameter', f'{name} must be within {low}-{high}', 400)
    return value


def _document(meeting_id, filename):
    path = storage.source_path(cfg(), meeting_id, filename)
    doc = next(d for d in storage.load_sources(cfg(), meeting_id) if d['filename'] == filename)
    return path, doc


@bp.get('/api/meetings/<meeting_id>/documents/<filename>/text')
def api_document_text(meeting_id, filename):
    path, doc = _document(meeting_id, filename)
    first = _int_arg('first', 1)
    last = _int_arg('last', first)
    if last - first + 1 > 20:
        raise WorkbenchError('invalid_parameter', 'Preview at most 20 pages of text at a time', 400)
    result = run_worker(cfg(), 'text', path, doc['sha256'], first=first, last=last)
    return ok(text_trust='untrusted_source_text', pages=result['page_text'], page_count=result['pages'])


@bp.get('/preview/<meeting_id>/<filename>/<int:page>.png')
def preview(meeting_id, filename, page):
    config = cfg()
    path, doc = _document(meeting_id, filename)
    width = _int_arg('w', 1000, 100, config.preview_max_width)
    width = max(100, min(config.preview_max_width, width // 100 * 100))  # bucket widths to bound the cache
    if doc.get('pages') and not 1 <= page <= doc['pages']:
        raise WorkbenchError('page_out_of_range', f'Page must be within 1-{doc["pages"]}', 404)
    cache = resolve_within(storage.meeting_dir(config, meeting_id), 'cache')
    folder = cache / 'previews'
    folder.mkdir(parents=True, exist_ok=True)
    target = resolve_within(cache, 'previews', f'{doc["sha256"][:24]}-p{page:05}-w{width}.png')
    if not target.is_file():
        _prune(folder, config.preview_cache_max_files)
        run_worker(config, 'render', path, doc['sha256'], page=page, width=width, output=target,
                   max_width=config.preview_max_width, max_pixels=config.preview_max_pixels)
    response = send_file(target, mimetype='image/png', max_age=0)
    response.headers['Cache-Control'] = 'private, max-age=3600'
    return response


def _prune(folder, limit):
    files = [p for p in folder.glob('*.png') if p.is_file()]
    if len(files) < limit:
        return
    files.sort(key=lambda p: p.stat().st_mtime)
    for old in files[:max(1, len(files) // 10)]:
        try:
            os.remove(old)
        except OSError:
            pass


# ---------------------------------------------------------------- reviews
@bp.get('/api/meetings/<meeting_id>/runs/<run_id>/reviews')
def api_reviews(meeting_id, run_id):
    return ok(review=reviews.overview(cfg(), meeting_id, run_id),
              history=reviews.load_decisions(cfg(), meeting_id)[-200:])


@bp.post('/api/meetings/<meeting_id>/reviews')
def api_record_review(meeting_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise WorkbenchError('invalid_request', 'Expected a JSON object', 400)
    return ok(decision=reviews.record(cfg(), meeting_id, body)), 201


# ---------------------------------------------------------------- exports
@bp.post('/api/meetings/<meeting_id>/exports')
def api_create_export(meeting_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise WorkbenchError('invalid_request', 'Expected a JSON object', 400)
    return ok(export=exports.create_export(cfg(), meeting_id, body.get('run_id'), body)), 201


@bp.get('/api/meetings/<meeting_id>/exports')
def api_exports(meeting_id):
    return ok(exports=exports.list_exports(cfg(), meeting_id))


@bp.get('/api/meetings/<meeting_id>/exports/<export_id>/prompt')
def api_export_prompt(meeting_id, export_id):
    return ok(prompt=exports.export_prompt(cfg(), meeting_id, export_id))


# ---------------------------------------------------------------- document versions and item identities
@bp.get('/api/meetings/<meeting_id>/document-versions')
def api_document_versions(meeting_id):
    reg = versions.register(cfg(), meeting_id)
    return ok(documents=reg['documents'], release_hints=reg['release_hints'], source_checks=reg['source_checks'],
              last_successful_source_check=reg['last_successful_source_check'], roles=versions.RESEARCH_ROLES)


@bp.post('/api/meetings/<meeting_id>/document-versions')
def api_record_document_version(meeting_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise WorkbenchError('invalid_request', 'Expected a JSON object', 400)
    return ok(entry=versions.record(cfg(), meeting_id, body)), 201


@bp.get('/api/meetings/<meeting_id>/identities')
def api_identities(meeting_id):
    state = identity.resolve(cfg(), meeting_id)
    return ok(versions=[{**{k: v for k, v in version.items() if k != 'items'},
                         'items': [research._public_item(i) for i in version['items']]}
                        for version in state['versions']])


@bp.post('/api/meetings/<meeting_id>/identities')
def api_record_identity(meeting_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise WorkbenchError('invalid_request', 'Expected a JSON object', 400)
    return ok(entry=identity.record(cfg(), meeting_id, body)), 201


# ---------------------------------------------------------------- research records
@bp.get('/api/meetings/<meeting_id>/research')
def api_research(meeting_id):
    return ok(research=research.overview(cfg(), meeting_id, request.args.get('run') or None))


@bp.post('/api/meetings/<meeting_id>/research/imports')
def api_research_import(meeting_id):
    upload = request.files.get('file')
    if upload is None:
        raise WorkbenchError('no_file', 'Choose a research record JSON file', 400)
    limit = cfg().research_import_max_kb * 1024
    raw = upload.stream.read(limit + 1)
    revision = research.import_record(cfg(), meeting_id, raw, filename=upload.filename,
                                      acknowledged=request.form.get('acknowledge_no_private_information') == 'yes',
                                      operator=request.form.get('operator'))
    return ok(revision=revision), 201


@bp.get('/api/meetings/<meeting_id>/research/revisions/<import_id>')
def api_research_revision(meeting_id, import_id):
    return ok(**research.detail(cfg(), meeting_id, import_id))


@bp.get('/api/meetings/<meeting_id>/research/revisions/<import_id>/outputs/<kind>')
def api_research_output(meeting_id, import_id, kind):
    return ok(output=research_outputs.render(cfg(), meeting_id, import_id, kind))


@bp.post('/api/meetings/<meeting_id>/research/revisions/<import_id>/approvals')
def api_research_approval(meeting_id, import_id):
    research.load_envelope(cfg(), meeting_id, import_id)
    research.approval_unavailable()


@bp.get('/favicon.ico')
def favicon():
    abort(404)
