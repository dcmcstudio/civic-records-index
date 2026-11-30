# Engineering handoff — Civic Records Index
Updated: 2026-11-21

## State
New independent public MIT-licensed repository. `main` retains original README/LICENSE/.gitignore. `dev` created for project setup. Repository operating docs established on `dev`; no application code, D1 database, automated agent or Cloudflare deployment yet.

## Decisions
See DECISIONS.md and AGENTS.md. Initial architecture: Cloudflare Workers + D1 metadata/index, temporary SharePoint cache later, source-specific municipality adapters, deterministic discovery/extraction before optional LLM analysis. Public data service feeds Council Office and VoterHub through distinct consumers and authorization boundaries. A human approves public publication and cached file deletion.

## Existing research
Google Drive research folder: https://drive.google.com/drive/folders/1Z-DOVaUXD2n0sn2NBTA_HPQ717gi9h4v
Historical decisions register: https://docs.google.com/document/d/1OJuRgLmmuHVfZAoF88858qS3x6tb95L9YW7WzKgUDOQ/edit
Prior local proof-of-concept ZIP was generated in chat, NOT committed; inspect/licence-review before importing.

## Next steps
1. Review and merge bootstrap PR after verifying files/branch controls.
2. Define schema/migrations for municipalities, meetings, agenda items, source documents/versions, relationships, decisions, recorded votes, jobs, verification and retention holds.
3. Add synthetic fixtures and tests; import only traceable/public Windsor references.
4. Implement read-only Windsor adapter with scheduler, rate limiting, idempotent ingest, monitored no-AI run.
5. Add dashboard and agent workflow stages after ingestion tests.

## Risks
Official portal/link changes; source-licence ambiguity; large PDFs; model hallucination; operating costs; final meeting outcomes not yet established. No deletion or public publishing enabled.

## 2026-11-30 — Offline PDF processor branch
Feature branch `feature/offline-pdf-processor` created from `dev` with isolated `tools/offline_pdf_processor.py`, synthetic tests, and `docs/OFFLINE_PDF_PROCESSOR.md`. No D1 migrations, public API modifications, live portal fetching, AI calls or deployments. Local prototype benchmark processed all 532 pages of the December 7, 2026 Windsor council agenda, and 3 analogous local tests passed. **GitHub branch-specific CI not yet verified.** Candidate item numbers are unverified; PDF slicing requires human-reviewed physical page ranges. Additional meeting attachments and automatic document relationships remain unverified. Draft review before merging.

## 2026-11-30 — Bookmark structure and package export
PR #7 now includes tools/agenda_structure.py and tools/item_packages.py, synthetic tests, and local export documentation. Export generates unverified per-item PDF/text/metadata and embedded attachment extracts, skips ambiguous ranges, and retains external attachment references for review. No actual export benchmark or exact-branch tests verified in this checkpoint. Next: run tests and actual full package, review malformed hierarchy and source URL provenance, then design operator review UI. No merge/deployment/API/database changes.

## 2026-11-30 — Offline processor remediation (Gemini CONDITIONAL GO follow-up)
Branch `feature/offline-pdf-processor`, PR #7 (draft review; not merged, not deployed). Implemented by Claude.

Implemented:
- `tools/pdf_common.py`: structured errors with stable codes, configurable `Limits`, validated loading from hashed bytes
  (rejects disguised, malformed, repaired/corrupted, user- and owner-password encrypted PDFs), post-run checksum
  re-verification, staged output with no-overwrite finalization, Windows-reserved/unsafe name and case-collision
  checks, POSIX manifest paths, link/JavaScript/embedded-file removal with residual rescans, fenced untrusted text,
  clean JSON-only CLI stdout, PyMuPDF diagnostics captured instead of printed.
- `tools/agenda_structure.py`: outline tree; structural (non-item) bookmarks end items; nested attachments not truncated;
  unresolved/duplicate/invalid bookmark destinations recorded; parent/child items; nonmonotonic/overlap detection;
  central `validate_items`; appendix declaration matching with unresolved/unmatched reporting; coverage report.
- `tools/item_packages.py`: enriched meeting manifest, review statuses, per-item failure isolation, progress callback,
  `--meeting-id`, `--source-url`, `--supporting-url`, `--progress`.
- `tools/offline_pdf_processor.py`: same validation/staging/safety; ranges validated before output exists.
- All `fitz` imports replaced with `pymupdf`. `.gitignore` blocks PDFs, generated packages, caches and venvs.

Verified 2026-11-30 (Windows, Python 3.14.7, PyMuPDF 1.28.2): `python -m unittest discover -s tests` → 45 tests OK
(9 original unchanged except the `pymupdf` import, 36 new synthetic regression tests).

Benchmark, December 7, 2026 agenda → `C:\CivicRecords\Output\2026-12-07-remediated` (original benchmark untouched,
verified by tree hash before/after). Agenda.pdf sha256 e2de8be7…6dd6a7 (532 pages); AppendixC.pdf sha256
88d8d343…44c5f (44 pages), both re-verified after export. 33 items detected/exported, 0 skipped, 0 failed; 36
embedded attachments, 0 attachment issues; 69 PDF / 69 MD / 35 JSON; item ranges identical to the baseline on all
33 items (pages 7–532). Uncovered pages 1–6 (Table of Contents, Announcement). External candidate: AppendixC.pdf →
item 11.8.5 (needs_review). New finding: item 7.2 declares "Appendix B – 2025 GovDeals Details…" (page 13) but its
embedded attachment bookmark is titled without "Appendix B", so it is reported as an unresolved declaration.
AppendixC.pdf outline has 2 duplicate-page and 1 nonmonotonic bookmark. Source URI keys detected (agenda 116,
AppendixC 182); no residual active-content keys in any exported package. Elapsed 21.0 s.

Outstanding: association of AppendixC and all ranges still require human review; no OCR; no per-page parser timeout
or process sandbox; external matching is filename-based only; source URL not yet supplied for this meeting;
GitHub CI for the branch not verified. Next: independent Gemini review, then operator review workbench design.
