import tempfile
import unittest
from pathlib import Path
import pymupdf
from tools.item_packages import generate


class ItemPackageTests(unittest.TestCase):
    def test_export_and_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agenda = root / 'agenda.pdf'
            with pymupdf.open() as pdf:
                for i in range(5):
                    page = pdf.new_page()
                    page.insert_text((72, 72), f'Original page {i+1}')
                pdf.set_toc([[1, 'Agenda', 1], [2, 'Item 8.1 First', 2],
                             [3, 'Report', 2], [4, 'Appendix A', 3],
                             [2, 'Item 8.2 Second', 4]])
                pdf.save(agenda)
            output = root / 'output'
            result = generate(agenda, [], output)
            self.assertEqual(len(result['items']), 2)
            with pymupdf.open(output / 'item-8.1/pages.pdf') as part:
                self.assertEqual(len(part), 2)
            self.assertIn('Original PDF page 2', (output / 'item-8.1/text.md').read_text())
            self.assertTrue((output / 'item-8.1/attachment-1/pages.pdf').exists())
            with self.assertRaises(FileExistsError):
                generate(agenda, [], output)

    def test_duplicate_starts_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agenda = root / 'agenda.pdf'
            with pymupdf.open() as pdf:
                pdf.new_page()
                pdf.set_toc([[1, 'Agenda', 1], [2, 'Item 8.1 First', 1], [2, 'Item 8.2 Second', 1]])
                pdf.save(agenda)
            result = generate(agenda, [], root / 'out')
            self.assertEqual(len(result['items']), 0)
            self.assertEqual(len(result['skipped']), 2)
            # Skipped items keep their outline title and parent so reviewers can identify them.
            self.assertEqual([(s['item'], s['title'], s['parent_item']) for s in result['skipped']],
                             [('8.1', 'First', None), ('8.2', 'Second', None)])


if __name__ == '__main__':
    unittest.main()
