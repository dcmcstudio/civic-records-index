"""Short-lived PDF worker run as a separate process by the workbench (never inside Flask threads).

    python -m apps.workbench.pdf_worker info   --source P [--sha256 H]
    python -m apps.workbench.pdf_worker render --source P --sha256 H --page N --width W --output OUT.png
    python -m apps.workbench.pdf_worker text   --source P --sha256 H --first A --last B [--output OUT.md]

Every source is opened through tools.pdf_common.load_pdf (same validation as the processor:
header, parse, encryption, repair and size/page limits) from the exact bytes that are hashed; an
expected SHA-256 must match. Rendering draws page content only (annotations and form widgets are
not drawn) into a PNG with bounded dimensions; PDF JavaScript is never executed. Stdout carries
exactly one JSON document; errors are structured. No network, AI or database access.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pymupdf

from tools.pdf_common import (UNTRUSTED_NOTICE, Limits, ProcessingError, error_payload, load_pdf, single_line,
                              stdout_to_stderr, untrusted_text_block)

MIN_WIDTH = 100


class WorkerError(ProcessingError):
    pass


def _open(args):
    limits = Limits(max_file_bytes=args.max_file_mb * 2 ** 20, max_pages=args.max_pages)
    source = load_pdf(args.source, limits, role='preview')
    if args.sha256 and source.sha256 != args.sha256:
        source.close()
        raise WorkerError('source_fingerprint_mismatch', 'Source file does not match its recorded SHA-256',
                          expected=args.sha256, actual=source.sha256)
    return source


def _page_bounds(source, *pages):
    for page in pages:
        if type(page) is not int or not 1 <= page <= source.pages:
            raise WorkerError('page_out_of_range', f'Page {page} is outside 1-{source.pages}', pages=source.pages)


def cmd_info(args):
    source = _open(args)
    try:
        return {'pages': source.pages, 'sha256': source.sha256, 'bytes': source.bytes,
                'active_content_detected': source.active_content, 'load_warnings': source.warnings[:20]}
    finally:
        source.close()


def cmd_render(args):
    if not MIN_WIDTH <= args.width <= args.max_width:
        raise WorkerError('invalid_width', f'Width must be {MIN_WIDTH}-{args.max_width} pixels')
    source = _open(args)
    try:
        _page_bounds(source, args.page)
        page = source.doc[args.page - 1]
        rect = page.rect
        if rect.width <= 0 or rect.height <= 0:
            raise WorkerError('invalid_page_geometry', 'Page has no drawable area')
        zoom = args.width / rect.width
        if rect.width * rect.height * zoom * zoom > args.max_pixels:  # very tall pages: cap total pixels
            zoom = (args.max_pixels / (rect.width * rect.height)) ** 0.5
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, annots=False)
        output = Path(args.output)
        tmp = output.with_name(output.name + f'.{os.getpid()}.tmp')
        pixmap.save(tmp, output='png')
        os.replace(tmp, output)
        return {'page': args.page, 'pages': source.pages, 'width': pixmap.width, 'height': pixmap.height,
                'sha256': source.sha256}
    finally:
        source.close()


def cmd_text(args):
    source = _open(args)
    try:
        _page_bounds(source, args.first, args.last)
        if args.last < args.first:
            raise WorkerError('invalid_page_range', 'Last page precedes first page')
        if args.last - args.first + 1 > args.max_text_pages:
            raise WorkerError('too_many_pages', f'At most {args.max_text_pages} pages of text per request')
        pages = [{'page': n, 'text': source.doc[n - 1].get_text('text', sort=True)}
                 for n in range(args.first, args.last + 1)]
        if args.output:
            name = single_line(source.filename).replace('`', "'")
            with Path(args.output).open('x', encoding='utf-8', newline='\n') as out:
                out.write(f'# Extracted text: `{name}` physical pages {args.first}-{args.last}\n\n'
                          f'> {UNTRUSTED_NOTICE}\n>\n> Source SHA-256: {source.sha256}\n')
                for page in pages:
                    out.write(f'\n## Original PDF page {page["page"]}\n\n{untrusted_text_block(page["text"])}')
            return {'pages': source.pages, 'first': args.first, 'last': args.last, 'output': str(args.output),
                    'sha256': source.sha256}
        return {'pages': source.pages, 'first': args.first, 'last': args.last, 'sha256': source.sha256,
                'text_trust': 'untrusted_source_text', 'page_text': pages}
    finally:
        source.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Workbench PDF worker (local subprocess)')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('info', 'render', 'text'):
        p = sub.add_parser(name)
        p.add_argument('--source', type=Path, required=True)
        p.add_argument('--sha256')
        p.add_argument('--max-file-mb', type=int, default=200)
        p.add_argument('--max-pages', type=int, default=3000)
    render = sub.choices['render']
    render.add_argument('--page', type=int, required=True)
    render.add_argument('--width', type=int, required=True)
    render.add_argument('--max-width', type=int, default=1600)
    render.add_argument('--max-pixels', type=int, default=6_000_000)
    render.add_argument('--output', type=Path, required=True)
    text = sub.choices['text']
    text.add_argument('--first', type=int, required=True)
    text.add_argument('--last', type=int, required=True)
    text.add_argument('--max-text-pages', type=int, default=600)
    text.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    try:
        with stdout_to_stderr():
            result = {'info': cmd_info, 'render': cmd_render, 'text': cmd_text}[args.command](args)
    except Exception as exc:  # one JSON document on stdout, always
        print(json.dumps({'ok': False, 'error': error_payload(exc)}))
        return 2
    sys.stdout.write(json.dumps({'ok': True, **result}, ensure_ascii=True))
    sys.stdout.flush()
    return 0


if __name__ == '__main__':
    sys.exit(main())
