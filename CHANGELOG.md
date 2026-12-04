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

## 2026-12-01 — Workbench stabilization (pre-integration)
- Data roots inside the repository or any Git working tree are refused (config, app factory and CLI); stronger
  `.gitignore` exclusions for workbench data names, with a test that no tracked file is ignored.
- Supporting PDFs in research exports: active content re-scanned on the copied bytes and reported in
  `research-index.json`, `README.md`, the research prompt and the export dialog; active content recorded at upload.
- Uploads: aggregate (per-meeting) and per-file page limits enforced from the validation worker; limits, names and
  duplicate content re-checked under the write lock; a failure while storing rolls back every file of the upload.
- Interrupted processes: start-up recovery removes upload/export/preview temporaries and processor staging, keeps
  runs the processor already finalized; a normal stop terminates the active processor child.
- UI: document dialog rebuilt as cards (no horizontal overflow); review dialog with candidate/decision context,
  placeholders, inline validation and Clear decision controls everywhere a decision exists; skipped items can be
  associated; job status bar no longer goes stale (auto-hide/dismiss, error back-off, other-meeting busy state).
- Skipped and failed items keep their outline titles (processor manifest; structure.json fallback for older runs).
- Review log: confirm requires a processor candidate; clear requires an existing decision; entries record the
  decision they supersede.
- 31 new workbench regression tests (86 workbench + 67 processor). Browser smoke test on the December 7 agenda
  reproduced the baseline exactly.

## 2026-12-01 — Integration into dev
- Merged PR #7 (offline PDF processor) into `dev` (merge commit `60a1d5c`) and PR #8 (local research Workbench and
  stabilization) into `dev` (merge commit `55c94b0`) after Gemini's final GO and human authorization.
- CI green on the retargeted PR #8 and on `dev` (Windows + Linux, Python 3.11/3.14; 67 processor + 86 workbench
  tests). Local regression on `dev`: 153 tests, 1 Windows symlink-permission skip.
- No changes to `main`, no deployment, no database changes, no branches deleted.

## 2026-12-02 — Effective review statuses and appendix-declaration resolution
- Workbench statuses are now derived from processor findings plus the latest operator decision everywhere (tree,
  item details, Run findings, queue, exports): unresolved, confirmed, manually associated, rejected. Remaining
  counts exclude reviewed candidates; the queue also counts unresolved appendix declarations.
- Separate attachment, extraction and research review dimensions; original processor findings and per-item review
  history kept in labelled audit sections.
- Operator resolution of unmatched appendix declarations (embedded attachment, supporting document, dismiss, clear)
  in the append-only review log, with deterministic suggestions for embedded attachments bookmarked without their
  "Appendix X" prefix (December 7 item 7.2 Appendix B).
- Research package index schema 1.1 (review dimensions, declaration resolutions, attachment statuses, processor
  findings audit). 18 new synthetic regression tests (104 workbench + 67 processor).

## 2026-12-02 — PR #9 integration into dev
- Merged PR #9 (effective review statuses and appendix-declaration resolution) into `dev` (merge commit `c223aa0`, tree
  identical to reviewed head `f08656d`) after Gemini's independent approval, ChatGPT's CI verification and human
  authorization.
- CI green on the PR head and on `dev` (Windows + Linux, Python 3.11/3.14; 67 processor + 104 workbench tests). Local
  regression on `dev`: 171 tests, 1 Windows symlink-permission skip.
- No changes to `main`, no deployment, no database changes, no branches deleted, no workspace data modified.

## 2026-12-03 — Version-Aware Research Standard v1 (feature branch, draft PR)
- Research record data contract `civic-records-index/research-record` 1.0 (JSON Schema Draft 2020-12), canonical
  provider-neutral prompt 1.0, deterministic Council Office briefing and VoterHub editorial draft templates, a
  synthetic example record and `docs/RESEARCH_STANDARD.md`. Package schema 1.1 unchanged.
- Workbench: logical documents vs. document versions (`document-versions.jsonl`: roles, publication/discovery dates,
  source verification status, operator-declared supersedes/supplements, manual source checks); stable agenda item
  identities across agenda versions with deterministic mapping (unchanged, modified, renumbered, reorganized, added,
  removed, ambiguous) and operator identity decisions (`item-identities.jsonl`); a consolidated agenda can now be
  processed as another agenda version.
- Research import with strict parsing, schema and provenance validation, Decimal financial checks, revision rules,
  privacy acknowledgement and warnings; immutable read-only revisions (`research/revisions/`, `research-log.jsonl`).
- Research progress (not started / exported / analyzed — unverified) and freshness (computed when read) are separate
  dimensions; evidence review, approval and release controls fail closed (HTTP 501). Draft outputs are rendered on
  request and never saved.
- Exports add `research-context.json`, the schema and the canonical prompt as sidecar files.
- Research UI dialog. 57 new synthetic tests (161 workbench + 67 processor = 228).

## 2026-12-04 — PR #10 CI remediation
- Fixed nondeterministic ordering of events within the same second (one-second timestamps, random id suffixes) that
  failed CI run 47210104410 and later runs on fast runners: release freshness against the export snapshot,
  research revision order, agenda version order and document version/release-hint order now follow causal order
  (revision chain, append-only source register).
- One test now orders stored revisions by revision number instead of file name; assertions unchanged.
- 7 new synthetic regression tests (168 workbench + 67 processor = 235). CI green on `941b3c6`, all 8 jobs.
