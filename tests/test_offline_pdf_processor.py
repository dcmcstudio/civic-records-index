"""Tests for the isolated offline PDF processor."""
import json
import tempfile
import unittest
from pathlib import Path

import pymupdf
from tools.offline_pdf_processor import candidates, process


class OfflinePdfTests(unittest.TestCase):
    def test_candidates(self):
        self.assertEqual(candidates("8.1. Playground replacement\n$1200")[0]["item_number"], "8.1")

    def test_synthetic_bundle_and_reviewed_split(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            pdf_path = root / "Agenda.pdf"
            with pymupdf.open() as pdf:
                for line in ["8.1. Playground replacement", "Supporting report"]:
                    page = pdf.new_page()
                    page.insert_text((72, 72), line)
                pdf.save(pdf_path)
            ranges = root / "ranges.json"
            ranges.write_text(json.dumps([{"source": "Agenda.pdf", "label": "item-8.1",
                                           "start_page": 1, "end_page": 2}]))
            result = process([pdf_path], root / "output", ranges)
            self.assertEqual(result["documents"][0]["pages"], 2)
            self.assertEqual(len(result["reviewed_splits"]), 1)
            self.assertTrue((root / "output/reviewed-splits/item-8.1.pdf").exists())

    def test_reject_path_traversal(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            pdf_path = root / "a.pdf"
            with pymupdf.open() as pdf:
                pdf.new_page()
                pdf.save(pdf_path)
            ranges = root / "ranges.json"
            ranges.write_text(json.dumps([{"source": "a.pdf", "label": "../bad",
                                           "start_page": 1, "end_page": 1}]))
            with self.assertRaises(ValueError):
                process([pdf_path], root / "out", ranges)


if __name__ == "__main__":
    unittest.main()
