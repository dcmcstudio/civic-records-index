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
