"""Generate local candidate item packages; no AI, network or publication.

Reusable interface (for a future local workbench):
    generate(agenda, supporting, output, *, limits=None, source_url=None, meeting_id=None,
             supporting_urls=None, progress=None, fail_fast=False) -> manifest dict
Raises tools.pdf_common.ProcessingError subclasses with stable codes on fatal errors.
"""
import argparse
import json
import platform
import shutil
import sys
import time
from pathlib import Path

import pymupdf

from tools.agenda_structure import ATTACHMENT_LEVEL, analyze, coverage, parse_outline
from tools.pdf_common import (SCHEMA_VERSION, TOOL_NAME, UNTRUSTED_NOTICE, InputValidationError, Limits,
                              OutputExistsError, ProcessingError, ResourceLimitError, check_collisions, clean_text,
                              emit, error_payload, load_pdf, posix_relpath, safe_component, save_neutralized,
                              sha256_file, staged_output, stdout_to_stderr, untrusted_text_block,
                              validate_meeting_id, validate_source_url, verify_unchanged)

ITEM_WARNINGS = ['Check boundaries against original agenda.',
                 'External candidates are references only, not confirmed attachments.',
                 'Text is untrusted source content; no decisions inferred.']


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def extract(pdf, start, end, folder, source, title=None):
    """Write pages.pdf (links/JavaScript/embedded files removed) and fenced untrusted text.md."""
    with pymupdf.open() as part:
        part.insert_pdf(pdf, from_page=start - 1, to_page=end - 1, links=False)
        residual = save_neutralized(part, folder / 'pages.pdf')
    empty = []
    filename = clean_text(source['filename']).replace('`', "'")
    with (folder / 'text.md').open('w', encoding='utf-8', newline='\n') as out:
        out.write(f'# Extracted text: `{filename}` physical pages {start}-{end}\n\n> {UNTRUSTED_NOTICE}\n>\n'
                  f'> Source SHA-256: {source["sha256"]}\n')
        if title:
            out.write(f'>\n> Outline title (untrusted): {clean_text(title)[:300]}\n')
        for number in range(start, end + 1):
            text = pdf[number - 1].get_text('text', sort=True)
            if not text.strip():
                empty.append(number)
            out.write(f'\n## Original PDF page {number}\n\n{untrusted_text_block(text)}')
    return {'source': {'filename': source['filename'], 'sha256': source['sha256'], 'pages': source['pages'],
                       'source_url': source.get('source_url')},
            'start_page': start, 'end_page': end, 'page_reference': 'physical_1_based',
            'pdf_sha256': sha256_file(folder / 'pages.pdf'), 'text_sha256': sha256_file(folder / 'text.md'),
            'pages_without_text': empty, 'active_content_residual': residual,
            'text_trust': 'untrusted_source_text'}


def _attachments(item, pdf, folder, source):
    exported, skipped = [], list(item['attachment_issues'])
    candidates = [c for c in item['children'] if c['level'] == ATTACHMENT_LEVEL]
    for child in candidates:
        a, b = child['start_page'], child['end_page']
        if child['issues'] or b is None:
            continue  # already listed in attachment_issues
        nested = [{'title': n['title'], 'level': n['level'], 'start_page': n['start_page'], 'end_page': n['end_page'],
                   'issues': n['issues']}
                  for n in item['children'] if n['level'] > ATTACHMENT_LEVEL and a <= n['start_page'] <= b
                  and _owner(item, n) is child]
        sub = folder / ('attachment-' + str(len(exported) + 1))
        sub.mkdir()
        exported.append({'title': child['title'], 'folder': sub.name, 'outline_level': child['level'],
                         'nested_bookmarks': nested, **extract(pdf, a, b, sub, source, child['title'])})
    return exported, skipped


def _owner(item, node):
    """Nearest preceding level-4 attachment in outline order."""
    owner = None
    for child in item['children']:
        if child['outline_index'] >= node['outline_index']:
            break
        if child['level'] == ATTACHMENT_LEVEL:
            owner = child
    return owner


def _count_files(root):
    counts = {'pdf': 0, 'md': 0, 'json': 0}
    for path in root.rglob('*'):
        ext = path.suffix.lower().lstrip('.')
        if path.is_file() and ext in counts:
            counts[ext] += 1
    return counts


def generate(agenda, supporting, output, *, limits=None, source_url=None, meeting_id=None, supporting_urls=None,
             progress=None, fail_fast=False):
    started = time.monotonic()
    limits = limits or Limits()
    agenda, output = Path(agenda), Path(output)
    supporting = [Path(p) for p in supporting]
    supporting_urls = dict(supporting_urls or {})
    if len(supporting) > limits.max_supporting_files:
        raise ResourceLimitError('too_many_supporting_files', 'Too many supporting files',
                                 count=len(supporting), limit=limits.max_supporting_files)
    names = [p.name for p in [agenda, *supporting]]
    if len({n.casefold() for n in names}) != len(names):
        raise InputValidationError('duplicate_source_filename', 'Duplicate source filenames', filenames=names)
    unknown = set(supporting_urls) - {p.name for p in supporting}
    if unknown:
        raise InputValidationError('unknown_supporting_url_file', 'Supporting URL given for unknown file',
                                   filenames=sorted(unknown))
    validate_source_url(source_url)
    for url in supporting_urls.values():
        validate_source_url(url)
    validate_meeting_id(meeting_id)
    if output.exists() or output.is_symlink():
        raise OutputExistsError('output_exists', f'Output path already exists: {output}', output=str(output))

    sources = []
    try:
        emit(progress, 'validate', current=0, total=len(names))
        agenda_src = load_pdf(agenda, limits, role='agenda', source_url=source_url)
        sources.append(agenda_src)
        for i, path in enumerate(supporting, 1):
            emit(progress, 'validate', current=i, total=len(names), filename=path.name)
            sources.append(load_pdf(path, limits, role='supporting', source_url=supporting_urls.get(path.name)))
        total_pages = sum(s.pages for s in sources)
        if total_pages > limits.max_total_pages:
            raise ResourceLimitError('too_many_total_pages', 'Combined pages exceed limit',
                                     pages=total_pages, limit=limits.max_total_pages)
        emit(progress, 'structure')
        structure = analyze(agenda_src, sources[1:])
        structure['meeting_id'] = meeting_id
        items = structure['items']
        folders = ['item-' + item['item'] for item in items if item['exportable']]
        for name in folders:
            safe_component(name, 'item folder')
        check_collisions(folders, 'item folder')
        source = structure['agenda']
        with staged_output(output) as stage:
            write_json(stage / 'structure.json', structure)
            exported, skipped, failed = [], [], []
            for n, item in enumerate(items, 1):
                emit(progress, 'item', current=n, total=len(items), item=item['item'])
                number, start, end = item['item'], item['start_page'], item['end_page']
                if not item['exportable']:
                    skipped.append({'item': number, 'reason': 'ambiguous or invalid boundary',
                                    'issues': item['export_issues'], 'start_page': start, 'end_page': end})
                    continue
                folder = stage / ('item-' + number)
                folder.mkdir()
                try:
                    extracted = extract(agenda_src.doc, start, end, folder, source, item['title'])
                    attachments, attachment_issues = _attachments(item, agenda_src.doc, folder, source)
                    meta = {'schema': 'civic-records-index/item-package', 'schema_version': SCHEMA_VERSION,
                            'meeting_id': meeting_id, 'item': number, 'title': item['title'],
                            'parent_item': item['parent_item'], 'child_items': item['child_items'],
                            'section': item['section'], 'status': 'unverified_candidate',
                            'review_status': 'unreviewed', 'source': extracted,
                            'boundary_evidence': item['start_evidence'], 'end_boundary_evidence': item['end_evidence'],
                            'embedded_attachments': attachments, 'attachment_issues': attachment_issues,
                            'unresolved_outline_entries': item['unresolved_children'],
                            'external_candidates': item['external_candidates'],
                            'unresolved_appendix_declarations': item['unresolved_appendix_declarations'],
                            'warnings': ITEM_WARNINGS}
                    write_json(folder / 'metadata.json', meta)
                except OSError:
                    raise  # disk/permission problems abort the whole export
                except Exception as exc:
                    if fail_fast:
                        raise
                    shutil.rmtree(folder, ignore_errors=True)
                    failed.append({'item': number, 'start_page': start, 'end_page': end, 'error': error_payload(exc)})
                    continue
                exported.append({'item': number, 'title': item['title'], 'folder': posix_relpath(folder, stage),
                                 'start_page': start, 'end_page': end, 'status': meta['status'],
                                 'review_status': 'unreviewed', 'parent_item': item['parent_item'],
                                 'child_items': item['child_items'], 'pages': end - start + 1,
                                 'embedded_attachments': len(attachments),
                                 'attachment_issues': len(attachment_issues),
                                 'external_candidates': len(item['external_candidates']),
                                 'unresolved_appendix_declarations': len(item['unresolved_appendix_declarations']),
                                 'pdf_sha256': extracted['pdf_sha256'], 'text_sha256': extracted['text_sha256'],
                                 'pages_without_text': len(extracted['pages_without_text'])})
            emit(progress, 'verify')
            for src in sources:
                verify_unchanged(src)
            exported_set = {e['item'] for e in exported}
            cover = coverage([dict(i, exportable=i['item'] in exported_set) for i in items], agenda_src.pages,
                             parse_outline(agenda_src.doc.get_toc(simple=True), agenda_src.pages))
            unresolved_decl = [dict(d, item=i['item']) for i in items for d in i['unresolved_appendix_declarations']]
            unmatched = [s['filename'] for s in structure['supporting'] if s['association_status'] == 'unmatched']
            warnings = ['Candidate export only: boundaries and associations are unverified and not publication-ready.',
                        'Extracted text is untrusted source material.',
                        'Active-content removal is best effort; see residual scan results per package.']
            if skipped:
                warnings.append(f'{len(skipped)} item(s) skipped for ambiguous or invalid boundaries.')
            if failed:
                warnings.append(f'{len(failed)} item(s) failed during extraction.')
            if cover['uncovered_pages']:
                warnings.append(f'{cover["uncovered_pages"]} agenda page(s) are not in any exported item.')
            for src in sources:
                warnings.extend(f'{src.filename}: {w}' for w in src.warnings)
            manifest = {
                'schema': 'civic-records-index/meeting-package-manifest', 'schema_version': SCHEMA_VERSION,
                'status': 'candidate_export_complete' if not failed else 'candidate_export_completed_with_errors',
                'review_status': 'unreviewed', 'meeting_id': meeting_id,
                'source': {**{k: source[k] for k in ('filename', 'sha256', 'pages', 'bytes', 'source_url')},
                           'sha256_verified': ['before_processing', 'after_export']},
                'supporting': [{**s, 'sha256_verified': ['before_processing', 'after_export']}
                               for s in structure['supporting']],
                'counts': {
                    'items_detected': len(items), 'items_exported': len(exported), 'items_skipped': len(skipped),
                    'items_failed': len(failed),
                    'embedded_attachments': sum(e['embedded_attachments'] for e in exported),
                    'attachment_issues': sum(e['attachment_issues'] for e in exported),
                    'external_candidates': sum(e['external_candidates'] for e in exported),
                    'unresolved_appendix_declarations': len(unresolved_decl),
                    'unmatched_supporting_documents': len(unmatched),
                    'agenda_pages': agenda_src.pages, 'pages_in_exported_items': cover['covered_pages'],
                    'uncovered_pages': cover['uncovered_pages'],
                    'supporting_pages': sum(s.pages for s in sources[1:])},
                'items': exported, 'skipped': skipped, 'failed': failed,
                'uncovered_page_ranges': cover['uncovered_ranges'],
                'structural_sections': structure['structural_sections'],
                'unresolved_appendix_declarations': unresolved_decl,
                'unmatched_supporting_documents': unmatched,
                'warnings': warnings,
                'processing': {'tool': TOOL_NAME, 'python': platform.python_version(),
                               'pymupdf': pymupdf.VersionBind, 'limits': limits.to_dict(),
                               'elapsed_seconds': None},
            }
            write_json(stage / 'manifest.json', manifest)
            manifest['counts']['files'] = _count_files(stage)
            manifest['processing']['elapsed_seconds'] = round(time.monotonic() - started, 3)
            write_json(stage / 'manifest.json', manifest)
            emit(progress, 'finalize')
        emit(progress, 'done', exported=len(exported), skipped=len(skipped), failed=len(failed))
        return manifest
    finally:
        for src in sources:
            src.close()


def _url_pair(text):
    name, sep, url = text.partition('=')
    if not sep:
        raise argparse.ArgumentTypeError('expected FILENAME=URL')
    return name, url


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('agenda', type=Path)
    parser.add_argument('supporting', nargs='*', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--meeting-id')
    parser.add_argument('--source-url', help='Official URL of the agenda PDF (recorded, never fetched)')
    parser.add_argument('--supporting-url', action='append', type=_url_pair, default=[], metavar='FILENAME=URL')
    parser.add_argument('--max-file-mb', type=int, default=Limits.max_file_bytes // 2 ** 20)
    parser.add_argument('--max-pages', type=int, default=Limits.max_pages)
    parser.add_argument('--progress', action='store_true', help='Write progress events as JSON lines to stderr')
    args = parser.parse_args(argv)
    limits = Limits(max_file_bytes=args.max_file_mb * 2 ** 20, max_pages=args.max_pages)
    progress = (lambda e: print(json.dumps(e), file=sys.stderr, flush=True)) if args.progress else None
    try:
        with stdout_to_stderr():
            index = generate(args.agenda, args.supporting, args.output, limits=limits, source_url=args.source_url,
                             meeting_id=args.meeting_id, supporting_urls=dict(args.supporting_url), progress=progress)
    except Exception as exc:  # every failure still yields one JSON document on stdout
        print(json.dumps({'ok': False, 'error': error_payload(exc)}))
        return 2
    counts = index['counts']
    print(json.dumps({'ok': not index['failed'], 'status': index['status'], 'exported': counts['items_exported'],
                      'skipped': counts['items_skipped'], 'failed': counts['items_failed'],
                      'embedded_attachments': counts['embedded_attachments'],
                      'uncovered_pages': counts['uncovered_pages'], 'output': str(args.output)}))
    return 0 if not index['failed'] else 3


if __name__ == '__main__':
    sys.exit(main())
