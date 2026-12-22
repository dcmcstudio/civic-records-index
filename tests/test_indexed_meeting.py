import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

from tools.indexed_meeting import build_index, check_quote, export_range
from tools.pdf_common import InputValidationError, Limits, SourceIntegrityError, sha256_file


class IndexedMeetingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.agenda = self.root / 'agenda.pdf'
        self.appendix = self.root / 'appendix.pdf'
        self.make_pdf(self.agenda, ['Front matter', 'Unique quote on two', 'Third page', ''], True)
        self.make_pdf(self.appendix, ['Supporting document'])
        self.sha = sha256_file(self.agenda)

    @staticmethod
    def make_pdf(path, texts, outline=False):
        with pymupdf.open() as pdf:
            for text in texts:
                page = pdf.new_page()
                if text:
                    page.insert_text((72, 72), text)
            if outline:
                pdf.set_toc([[1, 'Agenda', 1], [2, 'Item 8.1 First', 2], [3, 'Report', 2],
                             [4, 'Appendix A', 3], [2, 'Item 8.2 Second', 4]])
            pdf.save(path)

    def test_index_keeps_original_and_one_text_per_page(self):
        out = self.root / 'index'
        m = build_index(self.agenda, [self.appendix], out, meeting_id='synthetic',
                        source_url='https://example.invalid/agenda.pdf',
                        supporting_urls={'appendix.pdf': 'https://example.invalid/appendix.pdf'})
        self.assertEqual(m, json.loads((out / 'manifest.json').read_text()))
        self.assertFalse(m['default_split'])
        self.assertEqual(m['status'], 'unverified_candidate')
        self.assertFalse(list(out.rglob('*.pdf')))
        self.assertEqual(len(list(out.rglob('*.txt'))), 5)
        a, b = m['documents']
        self.assertEqual(a['sha256'], self.sha)
        self.assertEqual(a['source_url'], 'https://example.invalid/agenda.pdf')
        self.assertEqual(b['source_url'], 'https://example.invalid/appendix.pdf')
        self.assertEqual([p['physical_page'] for p in a['page_records']], [1, 2, 3, 4])
        for p in a['page_records']:
            self.assertEqual(p['text_sha256'], sha256_file(out / p['text_file']))
        self.assertTrue(a['page_records'][3]['needs_ocr_review'])
        self.assertEqual(m['structure_sha256'], sha256_file(out / 'structure.json'))
        structure = json.loads((out / 'structure.json').read_text())
        self.assertEqual(structure['items'][0]['start_page'], 2)
        self.assertEqual(sha256_file(self.agenda), self.sha)
        with self.assertRaises(FileExistsError):
            build_index(self.agenda, [], out)

    def test_exact_page_quote_not_file_wide_or_cached(self):
        out = self.root / 'index'
        m = build_index(self.agenda, [], out)
        cache = out / m['documents'][0]['page_records'][0]['text_file']
        cache.write_text('Unique quote on two')
        self.assertFalse(check_quote(self.agenda, self.sha, 1, 'Unique quote on two')['text_match'])
        self.assertTrue(check_quote(self.agenda, self.sha, 2, 'Unique  quote\non two')['text_match'])
        self.assertEqual(check_quote(self.agenda, self.sha, 2, 'Unique quote')['status'], 'unverified_candidate')
        for page in (0, 999999, True, '2'):
            with self.subTest(page=page), self.assertRaises(InputValidationError):
                check_quote(self.agenda, self.sha, page, 'Unique quote')
        with self.assertRaises(InputValidationError):
            check_quote(self.agenda, self.sha, 2, '  ')

    def test_export_selected_version_pages(self):
        out = self.root / 'selected'
        m = export_range(self.agenda, self.sha, 2, 3, out)
        self.assertEqual(m['pdf_sha256'], sha256_file(out / 'pages.pdf'))
        self.assertEqual(m['source_sha256'], self.sha)
        with pymupdf.open(out / 'pages.pdf') as part:
            self.assertEqual(len(part), 2)
            self.assertIn('Unique quote on two', part[0].get_text())
            self.assertIn('Third page', part[1].get_text())
        with self.assertRaises(FileExistsError):
            export_range(self.agenda, self.sha, 2, 3, out)
        self.assertEqual(sha256_file(self.agenda), self.sha)

    def test_changed_version_rejected(self):
        out = self.root / 'wrong'
        with self.assertRaises(SourceIntegrityError):
            export_range(self.appendix, self.sha, 1, 1, out)
        with self.assertRaises(SourceIntegrityError):
            check_quote(self.appendix, self.sha, 1, 'Supporting document')
        self.assertFalse(out.exists())

    def test_invalid_range_fails_without_output(self):
        for start, end in [(0, 2), (3, 2), (1, 5), (True, 2)]:
            out = self.root / 'wrong'
            with self.subTest(start=start, end=end), self.assertRaises(InputValidationError):
                export_range(self.agenda, self.sha, start, end, out)
            self.assertFalse(out.exists())

    def test_limits_and_url_validation(self):
        out = self.root / 'invalid'
        with self.assertRaises(InputValidationError):
            build_index(self.agenda, [self.appendix], out, limits=Limits(max_total_pages=4))
        with self.assertRaises(InputValidationError):
            build_index(self.agenda, [], out, supporting_urls={'unknown.pdf':'https://example.invalid'})
        with self.assertRaises(InputValidationError):
            build_index(self.agenda, [], out, source_url='file:///private')
        self.assertFalse(out.exists())

    def test_duplicate_names_rejected(self):
        other = self.root / 'other'
        other.mkdir()
        dupe = other / 'AGENDA.pdf'
        self.make_pdf(dupe, ['Duplicate name'])
        with self.assertRaises(InputValidationError):
            build_index(self.agenda, [dupe], self.root / 'index')


if __name__ == '__main__':
    unittest.main()
