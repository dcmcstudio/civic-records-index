# Changelog

## 2026-11-21
- Initialized shared multi-agent engineering continuity on the new independent public repository's dev branch.
- Documented scope, licence/data boundaries, 90-day review-only cache policy, planned Workers/D1 architecture and integration isolation.
- No application code, database deployment, scheduled agents, file migrations or deletions performed.

## 2026-11-30 — Offline PDF preprocessing MVP
- Added standalone Python/PyMuPDF offline processor in feature branch for multiple meeting PDFs.
- Added per-page text, source SHA-256, candidate item references, JSON manifest and explicitly reviewed PDF page-range splitting.
- Added synthetic tests and operator documentation. Local benchmark on 532-page December 7 agenda succeeded; repository CI pending.
- No API/database changes, paid AI usage, publication or source deletion.

## 2026-11-30 — Item package export
- Added bookmark-based candidate range indexing and standalone item package generator, plus synthetic tests and CLI instructions. External attachment candidates remain references. Exact branch tests and full export benchmark pending.

## 2026-11-30 — Offline processor remediation
- Structural section boundaries, nested attachment hierarchy, explicit unresolved/duplicate/invalid bookmark records.
- `pymupdf` imports; JSON-only CLI stdout with structured errors and exit codes; progress events.
- Input validation (disguised, malformed, corrupted, encrypted), resource limits, staged no-overwrite output,
  checksum re-verification, active-content removal with residual scans, fenced untrusted text.
- Parent/child items, overlap/nonmonotonic detection, appendix declaration reporting, uncovered pages, enriched
  manifest (schema 2.0, optional meeting ID and source URLs), portable paths and Windows name safety.
- 36 new synthetic tests (45 total passing). December 7, 2026 benchmark reproduced baseline ranges and counts.
- `.gitignore` excludes PDFs, generated packages, caches and virtual environments.

## 2026-11-30 — Processor integration readiness
- Pinned PyMuPDF in `requirements.txt`; added GitHub Actions unittest workflow (Windows + Linux, Python 3.11/3.14).
- One-line handling of untrusted titles in Markdown headers; structured JSON for unexpected `agenda_structure` CLI
  errors; report scan unaffected by invalid attachment bookmarks; nonmonotonic attachment siblings flagged;
  aggregate source byte/page limits in all entry points; broader Git exclusions for generated packages.
- 22 new synthetic regression tests (67 total passing locally). December 7 benchmark unchanged.

## 2026-11-30 — Local Workbench MVP
- Added `apps/workbench`: loopback-only Flask research workbench with meeting library, multi-PDF ingestion with
  roles and source URLs, subprocess processing jobs with timeout/progress, hierarchical agenda navigation,
  subprocess page-image previews and untrusted text view, append-only attachment review log and deduplicating
  research-package export with a research prompt. Windows launcher and operator guide.
- 55 synthetic workbench tests; CI runs them alongside the processor suite. Live December 7 smoke test reproduced
  the verified baseline (33 items, 36 attachments, pages 7–532).
