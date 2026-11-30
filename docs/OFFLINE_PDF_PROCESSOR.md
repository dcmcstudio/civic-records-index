# Offline PDF meeting-package processor — MVP

This tool does not call AI, websites, databases, Cloudflare, or external services. It never modifies source PDFs.

## Prerequisites

Python 3.11+ and PyMuPDF:

```powershell
py -m pip install "PyMuPDF>=1.24,<2"
```

Run from the repository root:

```powershell
py -m tools.offline_pdf_processor --output .\out .\Agenda.pdf .\AppendixC.pdf
```

Output:
- `out/manifest.json`: SHA-256 fingerprints, source PDF names, original page numbers, page counts, candidate agenda references and extraction warnings.
- `out/text/<source>-<sha-prefix>/page-NNNN.txt`: individually extracted pages, for later deterministic linking or AI analysis in small batches.

To split a reviewed item into a real PDF, create `ranges.json`:

```json
[
  {"source":"Agenda.pdf","label":"item-8.1","start_page":100,"end_page":105}
]
```

Run with `--ranges .\ranges.json`. The processor writes `out/reviewed-splits/item-8.1.pdf`.
Page indices are **1-based physical pages** in the original PDF, not printed appendix numbering.

## Trust and limits

Candidate regex matches are **not** verified agenda item boundaries; appendices contain incidental item numbers. No automatic source-to-item relationship assertions are made. Human-reviewed ranges are deliberately required for splitting, to prevent false attribution. Image-only pages are flagged for separate OCR; no automatic OCR is performed. Attachments can be supplied as additional PDF inputs, but item-to-attachment matching is future work.

Do not commit real downloaded PDF documents or extracted copyrighted data. Preserve source URLs, document version and permissions outside this local tool. No AI summaries or publishing are performed.

## Tests

```powershell
py -m unittest discover -s tests -p "test_offline_pdf_processor.py" -v
```

Benchmark tested manually with the public December 7, 2026 Windsor agenda: 532 pages extracted locally. Secondary Appendix C association is not yet verified.
