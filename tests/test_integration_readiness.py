"""Synthetic regression tests for the processor integration-readiness fixes (PR #7 follow-up).

Covers: one-line handling of untrusted bookmark titles, the agenda_structure CLI's handling of
unexpected exceptions, report-scan limits with invalid attachment boundaries, nonmonotonic
attachment siblings, aggregate source page/byte limits, generated-output Git exclusions and the
dependency manifest. All PDFs are generated in temporary directories.
"""
import contextlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from tools import agenda_structure, item_packages, pdf_common
from tools.agenda_structure import analyze, outline_items
from tools.item_packages import extract, generate
from tools.offline_pdf_processor import process
from tools.pdf_common import Limits, ResourceLimitError, load_pdf, single_line

REPO = Path(__file__).resolve().parents[1]


def make_pdf(path, pages, toc=None, texts=None):
    with pymupdf.open() as pdf:
        for n in range(pages):
            page = pdf.new_page()
            y = 72
            for line in (texts or {}).get(n + 1, f'Original page {n + 1}').split('\n'):
                page.insert_text((72, y), line)
                y += 14
        if toc:
            pdf.set_toc(toc if toc[0][0] == 1 else [[1, 'Agenda', 1], *toc])
        pdf.save(path)
    return path


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def assertNothingWritten(self, output):
        self.assertFalse(output.exists())
        self.assertEqual([p.name for p in output.parent.iterdir() if '.staging-' in p.name], [])


class UntrustedTitleLineTests(TempCase):
    def test_single_line_collapses_all_line_separators(self):
        value = 'A\r\nB\nC\rD\tE\x0bF\x0cG\x85H I J\x00K\x1bL'
        self.assertEqual(single_line(value), 'A B C D E F G H I JKL')
        self.assertEqual(len(single_line('x' * 1000)), 300)

    def test_bookmark_title_newline_cannot_forge_markdown_header(self):
        source_path = make_pdf(self.root / 'Agenda.pdf', 2)
        folder = self.root / 'pkg'
        folder.mkdir()
        source = {'filename': 'Agenda\n# Forged.pdf', 'sha256': 'a' * 64, 'pages': 2}
        hostile = 'Item 8.1 Real title\n## Original PDF page 99\r\n# Verified: adopted > injected'
        with pymupdf.open(source_path) as pdf:
            extract(pdf, 1, 2, folder, source, hostile)
        text = (folder / 'text.md').read_text(encoding='utf-8')
        headers = [line for line in text.splitlines() if line.startswith('#')]
        self.assertEqual(headers[0].count('\n'), 0)
        self.assertTrue(headers[0].startswith('# Extracted text: `Agenda # Forged.pdf`'))
        self.assertEqual(headers[1:], ['## Original PDF page 1', '## Original PDF page 2'])
        title_lines = [line for line in text.splitlines() if 'Outline title (untrusted)' in line]
        self.assertEqual(len(title_lines), 1)
        self.assertIn('Real title ## Original PDF page 99 # Verified: adopted > injected', title_lines[0])
        self.assertTrue(title_lines[0].startswith('> '))

    def test_title_newline_end_to_end(self):
        agenda = make_pdf(self.root / 'Agenda.pdf', 3, [[2, 'Item 8.1 Title\n# Forged', 1], [3, 'Report', 1],
                                                       [4, 'Appendix A\n# Also forged', 2]])
        generate(agenda, [], self.root / 'out')
        for text_md in (self.root / 'out').rglob('text.md'):
            lines = text_md.read_text(encoding='utf-8').splitlines()
            self.assertFalse([line for line in lines if line.startswith('# ') and 'Forged' in line.title()],
                             text_md)


class AgendaStructureCliTests(TempCase):
    def run_main(self, argv):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = agenda_structure.main(argv)
        return code, json.loads(stdout.getvalue())

    def test_unexpected_exception_is_structured_json(self):
        agenda = make_pdf(self.root / 'Agenda.pdf', 2, [[2, 'Item 8.1 A', 1]])
        with mock.patch.object(agenda_structure, 'analyze', side_effect=RuntimeError('boom')):
            code, result = self.run_main([str(agenda), '--output', str(self.root / 'structure.json')])
        self.assertEqual(code, 2)
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['code'], 'unexpected_error')
        self.assertIn('RuntimeError: boom', result['error']['message'])
        self.assertFalse((self.root / 'structure.json').exists())

    def test_expected_errors_and_existing_output(self):
        fake = self.root / 'agenda.pdf'
        fake.write_text('not a pdf', encoding='utf-8')
        code, result = self.run_main([str(fake), '--output', str(self.root / 's.json')])
        self.assertEqual((code, result['error']['code']), (2, 'not_a_pdf'))
        agenda = make_pdf(self.root / 'Agenda.pdf', 2, [[2, 'Item 8.1 A', 1]])
        existing = self.root / 'existing.json'
        existing.write_text('keep', encoding='utf-8')
        code, result = self.run_main([str(agenda), '--output', str(existing)])
        self.assertEqual((code, result['error']['code']), (2, 'output_exists'))
        self.assertEqual(existing.read_text(encoding='utf-8'), 'keep')

    def test_success(self):
        agenda = make_pdf(self.root / 'Agenda.pdf', 2, [[2, 'Item 8.1 A', 1]])
        code, result = self.run_main([str(agenda), '--output', str(self.root / 's.json')])
        self.assertEqual((code, result['ok'], result['items']), (0, True, 1))


class ReportScanLimitTests(TempCase):
    def analyze_with(self, toc, pages, texts):
        agenda = load_pdf(make_pdf(self.root / 'Agenda.pdf', pages, toc, texts), role='agenda')
        appendix = load_pdf(make_pdf(self.root / 'AppendixC.pdf', 1), role='supporting')
        try:
            return {i['item']: i for i in analyze(agenda, [appendix])['items']}
        finally:
            agenda.close()
            appendix.close()

    def test_out_of_range_attachment_does_not_suppress_report_scan(self):
        toc = [[2, 'Item 8.1 A', 3], [3, 'Report', 3], [4, 'Misplaced attachment', 1], [2, 'Item 8.2 B', 6]]
        items = self.analyze_with(toc, 7, {3: 'Report text\nAppendix C - Budget Detail'})
        item = items['8.1']
        self.assertIn('outside_item_range', item['children'][1]['issues'])
        self.assertEqual([c['appendix'] for c in item['external_candidates']], ['C'])
        self.assertEqual(item['external_candidates'][0]['source_page'], 3)

    def test_attachment_on_item_start_page_still_scans_start_page(self):
        toc = [[2, 'Item 8.1 A', 3], [3, 'Report', 3], [4, 'Appendix A', 3], [2, 'Item 8.2 B', 6]]
        items = self.analyze_with(toc, 7, {3: 'Appendix C - Budget Detail'})
        self.assertEqual([c['appendix'] for c in items['8.1']['external_candidates']], ['C'])

    def test_valid_attachment_still_limits_scan(self):
        toc = [[2, 'Item 8.1 A', 3], [3, 'Report', 3], [4, 'Appendix A', 4], [2, 'Item 8.2 B', 6]]
        items = self.analyze_with(toc, 7, {4: 'Appendix C - Inside an attachment, not the report'})
        self.assertEqual(items['8.1']['external_candidates'], [])
        self.assertEqual(items['8.1']['unresolved_appendix_declarations'], [])

    def test_report_end_unit(self):
        item = {'start_page': 5, 'end_page': 9, 'unresolved_children': [
                    {'kind': 'attachment_container', 'derived_start_page': 50}],
                'children': [{'level': 4, 'start_page': 2, 'issues': ['outside_item_range']},
                             {'level': 4, 'start_page': 12, 'issues': []}]}
        self.assertEqual(agenda_structure._report_end(item), 9)
        item['children'].append({'level': 4, 'start_page': 7, 'issues': []})
        self.assertEqual(agenda_structure._report_end(item), 6)
        item['children'].append({'level': 4, 'start_page': 5, 'issues': ['duplicate_start_page']})
        self.assertEqual(agenda_structure._report_end(item), 5)


class NonmonotonicSiblingTests(TempCase):
    def test_both_out_of_order_siblings_flagged(self):
        toc = [[2, 'Item 8.1 A', 2], [3, 'Report', 2], [3, 'Attachments', -1],
               [4, 'Appendix A', 6], [4, 'Appendix B', 4], [4, 'Appendix C', 7], [2, 'Item 8.2 B', 9]]
        item = outline_items(toc, 10)[0]
        children = {c['title']: c for c in item['children']}
        self.assertIn('following_bookmark_precedes_start', children['Appendix A']['issues'])
        self.assertIn('nonmonotonic_sibling_start', children['Appendix B']['issues'])
        self.assertIsNone(children['Appendix A']['end_page'])
        self.assertIsNone(children['Appendix B']['end_page'])
        self.assertEqual((children['Appendix C']['start_page'], children['Appendix C']['end_page']), (7, 8))
        flagged = {i['title'] for i in item['attachment_issues']}
        self.assertEqual(flagged, {'Appendix A', 'Appendix B'})
        self.assertTrue(item['exportable'])

    def test_siblings_under_different_parents_are_independent(self):
        toc = [[2, 'Item 8.1 A', 2], [3, 'Report', 2], [3, 'Attachments', -1],
               [4, 'Appendix A', 6], [5, 'Part 1', 6], [5, 'Part 2', 7], [4, 'Appendix B', 8],
               [5, 'Part 1', 8], [2, 'Item 8.2 B', 10]]
        item = outline_items(toc, 11)[0]
        self.assertEqual(item['attachment_issues'], [])
        self.assertFalse([c for c in item['children'] if c['issues']])

    def test_unordered_siblings_not_exported(self):
        agenda = make_pdf(self.root / 'Agenda.pdf', 10, [[2, 'Item 8.1 A', 2], [3, 'Report', 2],
                                                        [4, 'Appendix A', 6], [4, 'Appendix B', 4],
                                                        [2, 'Item 8.2 B', 9]])
        manifest = generate(agenda, [], self.root / 'out')
        self.assertEqual(manifest['counts']['embedded_attachments'], 0)
        self.assertEqual(manifest['counts']['attachment_issues'], 2)
        meta = json.loads((self.root / 'out' / 'item-8.1' / 'metadata.json').read_text(encoding='utf-8'))
        self.assertEqual(meta['source']['start_page'], 2)
        self.assertEqual(meta['source']['end_page'], 8)


class AggregateLimitTests(TempCase):
    def setUp(self):
        super().setUp()
        self.agenda = make_pdf(self.root / 'Agenda.pdf', 3, [[2, 'Item 8.1 A', 1]])
        self.support = [make_pdf(self.root / f'Appendix{c}.pdf', 2) for c in 'ABC']

    def test_total_bytes_rejected_before_any_parse(self):
        total = sum(p.stat().st_size for p in [self.agenda, *self.support])
        output = self.root / 'out'
        with mock.patch.object(pdf_common, 'load_pdf', wraps=pdf_common.load_pdf) as loader:
            with self.assertRaises(ResourceLimitError) as ctx:
                generate(self.agenda, self.support, output, limits=Limits(max_total_bytes=total - 1))
        self.assertEqual(ctx.exception.code, 'too_many_total_bytes')
        self.assertEqual(ctx.exception.details['bytes'], total)
        self.assertEqual(loader.call_count, 0)
        self.assertNothingWritten(output)

    def test_total_pages_stops_loading_early(self):
        output = self.root / 'out'
        with mock.patch.object(pdf_common, 'load_pdf', wraps=pdf_common.load_pdf) as loader:
            with self.assertRaises(ResourceLimitError) as ctx:
                generate(self.agenda, self.support, output, limits=Limits(max_total_pages=4))
        self.assertEqual(ctx.exception.code, 'too_many_total_pages')
        self.assertEqual(loader.call_count, 2)  # agenda (3) + AppendixA (2) > 4; B and C never parsed
        self.assertNothingWritten(output)

    def test_exactly_at_limits_is_accepted(self):
        paths = [self.agenda, *self.support]
        manifest = generate(self.agenda, self.support, self.root / 'out',
                            limits=Limits(max_total_pages=9, max_total_bytes=sum(p.stat().st_size for p in paths)))
        self.assertEqual(manifest['counts']['supporting_pages'], 6)
        self.assertEqual(manifest['processing']['limits']['max_total_pages'], 9)

    def test_other_entry_points_enforce_aggregate_limits(self):
        with self.assertRaises(ResourceLimitError) as ctx:
            process([self.agenda, *self.support], self.root / 'o1', limits=Limits(max_total_pages=4))
        self.assertEqual(ctx.exception.code, 'too_many_total_pages')
        self.assertNothingWritten(self.root / 'o1')
        with self.assertRaises(ResourceLimitError) as ctx:
            agenda_structure.build(self.agenda, self.support, Limits(max_total_bytes=100))
        self.assertEqual(ctx.exception.code, 'too_many_total_bytes')
        with self.assertRaises(ResourceLimitError) as ctx:
            agenda_structure.build(self.agenda, self.support, Limits(max_supporting_files=2))
        self.assertEqual(ctx.exception.code, 'too_many_supporting_files')

    def test_cli_aggregate_limit_flags(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = item_packages.main([str(self.agenda), *map(str, self.support), '--output', str(self.root / 'out'),
                                       '--max-total-pages', '4'])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(stdout.getvalue())['error']['code'], 'too_many_total_pages')

    def test_opened_documents_closed_on_limit_failure(self):
        opened = []
        real = pdf_common.load_pdf

        def tracking(*args, **kwargs):
            source = real(*args, **kwargs)
            opened.append(source)
            return source

        with mock.patch.object(pdf_common, 'load_pdf', side_effect=tracking):
            with self.assertRaises(ResourceLimitError):
                pdf_common.load_all([(p, 'supporting', None) for p in [self.agenda, *self.support]],
                                    Limits(max_total_pages=4))
        self.assertTrue(opened)
        self.assertTrue(all(source.doc.is_closed for source in opened))


@unittest.skipUnless(shutil.which('git') and (REPO / '.git').exists(), 'git checkout required')
class GitExclusionTests(unittest.TestCase):
    GENERATED = ['manifest.json', 'structure.json', 'out/manifest.json', 'C-out/2026-12-07/manifest.json',
                 'pkg/item-8.1/pages.pdf', 'pkg/item-8.1/text.md', 'pkg/item-8.1/metadata.json',
                 'pkg/item-8.1/attachment-1/text.md', 'pkg/item-8.1/attachment-1/metadata.json',
                 'pkg/item-11.8.5/notes.txt', 'pkg/.out.staging-abc123/manifest.json',
                 'text/Agenda-1234abcd/page-0001.txt', 'Agenda.pdf', 'docs/Agenda.PDF']
    SOURCE = ['tools/item_packages.py', 'tests/test_integration_readiness.py', 'requirements.txt',
              '.github/workflows/tests.yml', 'docs/OFFLINE_PDF_PROCESSOR.md']

    def check_ignore(self, paths):
        done = subprocess.run(['git', 'check-ignore', '--no-index', '--stdin', '-v', '-n'], cwd=REPO,
                              input=('\n'.join(paths) + '\n').encode('utf-8'), capture_output=True, timeout=60)
        result = {}  # bytes I/O: text mode would turn '\n' into '\r\n' on Windows stdin
        for line in done.stdout.decode('utf-8').splitlines():
            rule, _, path = line.partition('\t')
            result[path] = not rule.startswith('::')
        return result

    def test_generated_outputs_ignored(self):
        result = self.check_ignore(self.GENERATED)
        self.assertEqual([p for p in self.GENERATED if not result.get(p)], [])

    def test_source_files_not_ignored(self):
        result = self.check_ignore(self.SOURCE)
        self.assertEqual([p for p in self.SOURCE if result.get(p)], [])


class DependencyManifestTests(unittest.TestCase):
    def test_pymupdf_pinned_and_installed_version_matches(self):
        text = (REPO / 'requirements.txt').read_text(encoding='utf-8')
        pins = re.findall(r'^(?i:pymupdf)==([0-9][0-9.]*)\s*$', text, re.M)
        self.assertEqual(len(pins), 1, 'requirements.txt must pin exactly one tested PyMuPDF version')
        self.assertEqual(pymupdf.VersionBind, pins[0])


if __name__ == '__main__':
    unittest.main()
