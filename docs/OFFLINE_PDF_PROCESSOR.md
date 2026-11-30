# Offline PDF meeting-package processor

These tools do not call AI, websites, databases, Cloudflare, or external services. They never modify source PDFs.
All output is an **unverified candidate**: not reviewed, not publication-ready.

## Prerequisites

Python 3.11+ and PyMuPDF (verified with Python 3.14.7 / PyMuPDF 1.28.2):

```powershell
py -m pip install "PyMuPDF>=1.24,<2"
```

Code imports `pymupdf` (the deprecated `fitz` alias is no longer used). Run from the repository root.

## Tools

| Module | Purpose |
| --- | --- |
| `tools.pdf_common` | Shared validation, limits, structured errors, checksums, staging, name safety, active-content handling |
| `tools.agenda_structure` | Bookmark tree → candidate item ranges, hierarchy, appendix declarations, coverage |
| `tools.item_packages` | Per-item candidate packages (PDF, fenced text, metadata) + meeting manifest |
| `tools.offline_pdf_processor` | Per-page text extraction and operator-reviewed range splits |

### Candidate item packages

```powershell
py -m tools.item_packages Agenda.pdf AppendixC.pdf --output C:\CivicRecords\Output\<meeting> --meeting-id <id> [--source-url https://...] [--supporting-url AppendixC.pdf=https://...] [--progress]
```

Stdout is exactly one JSON document (`{"ok": true, ...}` or `{"ok": false, "error": {"code", "message", "details"}}`).
`--progress` writes JSON-line progress events to stderr. Exit codes: `0` success, `2` fatal error (nothing written),
`3` completed but one or more items failed extraction (recorded in `manifest.json` → `failed`).

Output (must not already exist):
- `manifest.json` — schema version, counts (items, attachments, pages, files, uncovered pages), source and supporting
  SHA-256 verified before and after export, per-item summaries and review status, skipped/failed items with reason
  codes, uncovered page ranges, structural sections, unresolved appendix declarations, unmatched supporting documents,
  warnings, processing limits, versions and elapsed time.
- `structure.json` — the full outline analysis, including unresolved bookmarks and supporting-document outline issues.
- `item-<n>/pages.pdf`, `text.md`, `metadata.json`, and `attachment-<k>/` for each embedded level-4 attachment.

Source URLs and meeting IDs are recorded only if supplied; they are never fetched.

### Per-page extraction and reviewed splits

```powershell
py -m tools.offline_pdf_processor --output .\out .\Agenda.pdf .\AppendixC.pdf [--ranges .\ranges.json]
```

`ranges.json`: `[{"source":"Agenda.pdf","label":"item-8.1","start_page":100,"end_page":105}]`.
Pages are **1-based physical pages** in the original PDF, not printed numbering. All ranges are validated before
any output is created. Labels must be portable file names (no Windows reserved names such as `CON`, no
case-insensitive duplicates).

### Python interface (for a future local workbench)

```python
from tools.item_packages import generate
from tools.pdf_common import Limits, ProcessingError
manifest = generate(agenda, [appendix], output, limits=Limits(max_pages=2000),
                    meeting_id='...', progress=lambda event: ..., fail_fast=False)
```

Errors are `ProcessingError` subclasses (`InputValidationError`, `ResourceLimitError`, `OutputExistsError`,
`SourceIntegrityError`) with stable `code` values; `InputValidationError` is also a `ValueError` and
`OutputExistsError` a `FileExistsError`.

## Boundary rules (Windsor outline convention)

- Level-2 `Item N.N …` bookmarks are items; level 3 holds the report and an `Attachments` container; level 4 holds
  attachments; deeper levels are nested **inside** their attachment and do not truncate it.
- Any other level-1/2 bookmark is a structural section and ends the preceding item (prevents absorbing e.g. a
  trailing "Adjournment" section). A destination-less structural bookmark, or one on the item's own start page,
  makes the preceding item ambiguous (`needs_review`) rather than guessed.
- An item bookmark with no destination takes its start from its first level-3 report (`child_report_bookmark`);
  containers take the earliest descendant page (`descendant_bookmark`).
- Parent/child items (`8.3` → `8.3.1`) are linked by numbering (`parent_item`, `child_items`). Items sharing a start
  page, duplicate numbers, overlapping or nonmonotonic ranges are skipped with explicit reason codes.
- Attachments with missing, invalid or duplicate-page destinations are listed in `attachment_issues` and not
  extracted separately (their pages remain in the item package).
- Pages outside every exported item are reported as `uncovered_page_ranges`.

External documents: report pages are scanned for `Appendix X - title` declarations. A declared appendix that is
not an embedded attachment is matched to supplied files by filename (`filename_appendix_exact` or
`filename_contains_appendix`) and recorded as `needs_review`; it is never confirmed or copied. Declarations with no
match are reported as unresolved; supplied files with no candidate item are reported as unmatched. Matching is by
title/filename only, so an embedded attachment whose bookmark omits "Appendix X" is reported as unresolved.

## Input validation, limits and output safety

Rejected before any output exists: missing/non-regular files, non-`.pdf` extensions, content without a `%PDF-`
header (disguised files), unparseable PDFs, PDFs that needed structural repair (truncated/corrupted; override with
`Limits(allow_repaired=True)`), any encryption (user **or** owner password), and inputs over configurable limits
(file size 512 MiB, 5,000 pages per file, 20,000 pages total, 10,000 outline entries, 50 supporting files).

The source bytes that are hashed are the bytes that are parsed, and every source is re-hashed after export; a change
aborts the run (`source_changed_during_processing`). Output is built in a hidden sibling staging directory and
renamed into place only on success; existing output paths are never overwritten, and failed runs leave nothing behind.
Manifest paths are POSIX-style relative paths.

## Security limits and residual risk

- Exported PDFs are copied page-by-page without links, then scrubbed of JavaScript, embedded/attached files,
  open actions and additional actions, and rescanned; any residual active-content keys are reported per package
  (`active_content_residual`). Source documents' active-content keys are reported (`active_content_detected`).
  This is **best effort, not verified sanitization**: content streams, fonts, images and form widgets are copied
  as-is, and the scan is keyword-based.
- PyMuPDF/MuPDF parses untrusted input in-process. A malicious PDF could exploit a parser vulnerability or exhaust
  CPU/memory; limits are size/page based and there is no per-page timeout. Process untrusted PDFs on a
  low-privilege account or disposable VM, keep PyMuPDF updated, and do not open outputs in viewers with
  JavaScript enabled.
- Extracted text is fenced and labelled untrusted in `text.md` (a fence longer than any backtick run in the text).
  It may contain prompt-injection; downstream tools and agents must treat it as data. Per-page `.txt` files from
  `offline_pdf_processor` are raw and marked untrusted only in the manifest.
- PDF metadata and bookmark titles are recorded as untrusted strings with control characters removed.

## Tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Synthetic PDFs only; no municipal documents are committed. See HANDOFF.md for the latest verified results and
the December 7, 2026 benchmark.
