"""Offline index-first meeting candidate; no network, AI or publication."""
import argparse
import json
import re
import sys
from pathlib import Path

import pymupdf

from tools.agenda_structure import analyze
from tools.item_packages import write_json
from tools.pdf_common import (
    InputValidationError, Limits, ResourceLimitError, SourceIntegrityError,
    error_payload, load_all, load_pdf, range_issues, save_neutralized,
    sha256_file, staged_output, stdout_to_stderr, validate_meeting_id,
    validate_source_url, verify_unchanged,
)

SCHEMA = 'civic-records-index/indexed-meeting'
VERSION = '1.0'


def build_index(agenda, supporting, output, *, meeting_id=None, source_url=None,
                supporting_urls=None, limits=None):
    """Store each physical page once; retain candidate outline and source identities."""
    limits = limits or Limits()
    agenda, output = Path(agenda), Path(output)
    supporting = [Path(p) for p in supporting]
    supporting_urls = dict(supporting_urls or {})
    if len(supporting) > limits.max_supporting_files:
        raise ResourceLimitError('too_many_supporting_files', 'Too many supporting PDFs')
    names = [p.name for p in [agenda, *supporting]]
    if len(set(n.casefold() for n in names)) != len(names):
        raise InputValidationError('duplicate_source_filename', 'Duplicate source names')
    if set(supporting_urls) - {p.name for p in supporting}:
        raise InputValidationError('unknown_supporting_url_file', 'URL for unknown supporting PDF')
    validate_meeting_id(meeting_id)
    validate_source_url(source_url)
    for url in supporting_urls.values():
        validate_source_url(url)
    with staged_output(output) as stage:
        sources = load_all([(agenda, 'agenda', source_url),
                            *((p, 'supporting', supporting_urls.get(p.name)) for p in supporting)], limits)
        try:
            structure = analyze(sources[0], sources[1:])
            structure['meeting_id'] = meeting_id
            write_json(stage / 'structure.json', structure)
            docs = []
            for index, source in enumerate(sources, 1):
                directory = Path('pages') / f'document-{index:03d}'
                (stage / directory).mkdir(parents=True)
                pages = []
                for n, page in enumerate(source.doc, 1):
                    relative = directory / f'page-{n:05d}.txt'
                    text = page.get_text('text', sort=True)
                    target = stage / relative
                    target.write_text(text, encoding='utf-8', newline='\n')
                    pages.append({'physical_page': n, 'text_file': relative.as_posix(),
                                  'text_sha256': sha256_file(target),
                                  'needs_ocr_review': not bool(text.strip())})
                docs.append({**source.describe(), 'document_key': f'document-{index:03d}',
                             'page_records': pages, 'page_reference': 'physical_1_based',
                             'text_trust': 'untrusted_source_text'})
            for source in sources:
                verify_unchanged(source)
            manifest = {'schema': SCHEMA, 'schema_version': VERSION,
                        'status': 'unverified_candidate', 'meeting_id': meeting_id,
                        'structure_file': 'structure.json',
                        'structure_sha256': sha256_file(stage / 'structure.json'),
                        'documents': docs, 'default_split': False,
                        'warnings': ['Local operator must confirm source eligibility and URLs.',
                                     'Outline ranges are candidates, not reviewed boundaries.',
                                     'Text is untrusted and may be incomplete; no OCR performed.']}
            write_json(stage / 'manifest.json', manifest)
        finally:
            for source in sources:
                source.close()
    return manifest


def _open_version(path, expected_sha256, start, end, limits):
    if not isinstance(expected_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_sha256):
        raise InputValidationError('invalid_source_hash', 'Expected lowercase SHA-256 is required')
    source = load_pdf(Path(path), limits)
    try:
        if source.sha256 != expected_sha256:
            raise SourceIntegrityError('source_version_mismatch', 'Source PDF does not match indexed version')
        issues = range_issues(start, end, source.pages)
        if issues:
            raise InputValidationError('invalid_page_range', 'Invalid physical page range', issues=issues)
    except BaseException:
        source.close()
        raise
    return source


def check_quote(path, expected_sha256, physical_page, quote, *, limits=None):
    """Check case-sensitive, whitespace-normalized text on ONE exact original page.

    A match is not semantic verification or proof of OCR accuracy. Never trust a
    cached text file for this check; open the versioned PDF itself.
    """
    if not isinstance(quote, str) or not quote.strip():
        raise InputValidationError('empty_quote', 'Nonempty quote required')
    normalize = lambda s: ' '.join(s.split())
    source = _open_version(path, expected_sha256, physical_page, physical_page, limits or Limits())
    try:
        matched = normalize(quote) in normalize(source.doc[physical_page - 1].get_text('text', sort=True))
        verify_unchanged(source)
        return {'source_sha256': source.sha256, 'physical_page': physical_page,
                'text_match': matched, 'status': 'unverified_candidate'}
    finally:
        source.close()


def export_range(path, expected_sha256, start, end, output, *, limits=None):
    """Explicit range export; new directory only, never changes the original PDF."""
    source = _open_version(path, expected_sha256, start, end, limits or Limits())
    try:
        with staged_output(Path(output)) as stage:
            with pymupdf.open() as part:
                part.insert_pdf(source.doc, from_page=start - 1, to_page=end - 1, links=False)
                residual = save_neutralized(part, stage / 'pages.pdf')
            verify_unchanged(source)
            result = {'schema': 'civic-records-index/range-export', 'schema_version': VERSION,
                      'status': 'unverified_candidate', 'source_sha256': source.sha256,
                      'source_filename': source.filename, 'start_page': start, 'end_page': end,
                      'page_reference': 'physical_1_based', 'file': 'pages.pdf',
                      'pdf_sha256': sha256_file(stage / 'pages.pdf'),
                      'active_content_residual': residual}
            write_json(stage / 'manifest.json', result)
        return result
    finally:
        source.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    index = subs.add_parser('index')
    index.add_argument('agenda', type=Path)
    index.add_argument('supporting', nargs='*', type=Path)
    index.add_argument('--output', type=Path, required=True)
    index.add_argument('--meeting-id')
    index.add_argument('--source-url')
    index.add_argument('--supporting-url', action='append', default=[], metavar='FILENAME=URL')
    export = subs.add_parser('export')
    export.add_argument('source', type=Path)
    export.add_argument('--sha256', required=True)
    export.add_argument('--start', type=int, required=True)
    export.add_argument('--end', type=int, required=True)
    export.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        with stdout_to_stderr():
            if args.command == 'index':
                urls = {}
                for entry in args.supporting_url:
                    name, sep, url = entry.partition('=')
                    if not sep or name in urls:
                        raise InputValidationError('invalid_supporting_url', 'Use unique FILENAME=URL entries')
                    urls[name] = url
                result = build_index(args.agenda, args.supporting, args.output,
                                     meeting_id=args.meeting_id, source_url=args.source_url,
                                     supporting_urls=urls)
                summary = {'documents': len(result['documents']),
                           'pages': sum(d['pages'] for d in result['documents'])}
            else:
                result = export_range(args.source, args.sha256, args.start, args.end, args.output)
                summary = {'pages': result['end_page'] - result['start_page'] + 1}
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': error_payload(exc)}))
        return 2
    print(json.dumps({'ok': True, 'status': result['status'], **summary,
                      'manifest': str(args.output / 'manifest.json')}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
