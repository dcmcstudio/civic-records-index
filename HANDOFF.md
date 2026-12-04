# Engineering handoff — Civic Records Index
Updated: 2026-12-04

## State
New independent public MIT-licensed repository. `main` retains original README/LICENSE/.gitignore (unchanged).
As of 2026-12-01 `dev` contains the offline PDF processor (PR #7) and the local research Workbench (PR #8); see
"Integration into dev" below. As of 2026-12-02 `dev` also contains effective review statuses (PR #9, merge `c223aa0`). Version-Aware Research Standard v1 is on `feature/research-standard-v1` (draft PR to `dev`, not merged). No D1 database, public API, automated agent or Cloudflare deployment yet.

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

## 2026-11-30 — Processor integration readiness (Gemini CONDITIONAL GO conditions)
Branch `feature/offline-pdf-processor`, PR #7 (draft; not merged, not deployed). Implemented by Claude.

- Dependency manifest: `requirements.txt` pins `pymupdf==1.28.2` (the verified version); a test fails if the
  installed version differs.
- CI: `.github/workflows/tests.yml` runs `unittest` on ubuntu-latest and windows-latest × Python 3.11/3.14 for
  pushes to main/dev/feature/** and PRs; fails on any failure/error and on zero discovered tests.
- Fixes: bookmark titles/filenames are collapsed to one line in `text.md` headers (`pdf_common.single_line`);
  `agenda_structure` CLI returns structured JSON for unexpected exceptions and refuses existing output; report
  declaration scan ignores out-of-range/invalid attachment starts and always includes the item start page;
  out-of-order attachment siblings are both flagged (`nonmonotonic_sibling_start`); aggregate limits
  (`max_total_bytes` 1 GiB checked before reading, `max_total_pages` checked after each file) enforced in all three
  entry points via `pdf_common.load_all`; `.gitignore` now excludes `manifest.json`, `item-*/`, `attachment-*/` and
  per-source text folders anywhere.
- Tests: `tests/test_integration_readiness.py` (22 synthetic tests). Verified 2026-11-30 locally (Windows, Python
  3.14.7, PyMuPDF 1.28.2): `python -m unittest discover -s tests` → 67 tests OK.
- Benchmark re-run → `C:\CivicRecords\Output\2026-12-07-integration-readiness` (earlier outputs untouched): 33 items,
  36 attachments, 0 skipped/failed, pages 7–532, same source hashes; ranges, per-item counts and all manifest counts
  identical to `2026-12-07-remediated`. Unresolved declaration (item 7.2, Appendix B) unchanged.
- GitHub CI verified 2026-11-30 for commit 508fe96 (run 46532355942, push; run 46532357825, pull_request): all four
  jobs succeeded (ubuntu-latest and windows-latest × Python 3.11 and 3.14), each installing PyMuPDF 1.28.2 and
  running 67 tests.

## 2026-11-30 — Local Workbench MVP (branch `feature/local-workbench`)
Draft PR targets `feature/offline-pdf-processor` (not merged, not deployed). Implemented by Claude.

- `apps/workbench/` Flask app (Python package `apps.workbench`), launcher `apps/workbench/start-workbench.ps1`,
  operator guide `docs/WORKBENCH_OPERATOR_GUIDE.md`. Binds 127.0.0.1 only; debug never enabled; loopback, Host,
  Origin/Referer/Sec-Fetch-Site and per-session CSRF checks; strict CSP; no CDNs, analytics, AI or network use.
- Data under `C:\CivicRecords\Workbench\Meetings\<id>\` (sources, runs, jobs, reviews.jsonl, exports, cache);
  nothing in Git. Existing `C:\CivicRecords\Input|Output` untouched.
- Processing: `tools.item_packages` subprocess per job (explicit argv, no shell, controlled env), one active job,
  wall-clock timeout with terminate/kill, JSON progress from stderr, final JSON from stdout; states completed /
  partial / failed / timed_out / interrupted. Previews, upload validation and supporting-text extraction run in
  `apps.workbench.pdf_worker` subprocesses (one at a time, timeout, bounded width/pixels). No PyMuPDF calls in
  Flask threads (the module is imported only for shared validation helpers).
- Reviews: append-only `reviews.jsonl` (confirm / reject / associate / clear, evidence note + agenda page
  required to confirm/associate), state `operator_confirmed` never "verified". Exports: staged, never overwrite,
  hash-checked copies, parent+descendant selection, attachment and supporting-document dedup, research prompt.
- Tests: `apps/workbench/tests` (55 synthetic tests; 1 symlink test skipped on Windows without symlink privilege).
  CI workflow runs both suites. Verified locally 2026-11-30: processor 67 OK, workbench 55 OK (1 skipped).
- Live smoke test 2026-11-30 (launcher, real browser UI + curl upload) on the December 7, 2026 agenda + AppendixC:
  meeting `windsor-council-2026-12-07-workbench`, run `run-20261130T232125Z-3e2669` completed in 20.1 s:
  33/33 items, 36 attachments, 0 skipped/failed, pages 7–532, 6 uncovered (1–6), 1 external candidate
  (AppendixC → 11.8.5), 1 unresolved declaration (7.2 Appendix B). Ranges, counts and every extract hash identical
  to `2026-12-07-remediated`. A smoke-test confirm decision was recorded then cleared (association is unreviewed);
  export `export-20261130T232248Z-05af95` (7.2 + 11.8 with descendants + one attachment, deduplicated; AppendixC
  copied once). Input/Output trees hash-identical before and after.
- GitHub CI verified 2026-11-30 for commit b3f63b8 (run 46536603032 push, 46536641654 pull_request): all four jobs
  (ubuntu/windows × Python 3.11/3.14) succeeded with 122 tests (67 processor + 55 workbench); the symlink test
  skipped locally ran and passed in CI.
- Smoke test found and fixed: `Referrer-Policy: no-referrer` made browsers send `Origin: null` on form posts
  (refused by the origin check) → `same-origin`; CSS `display:flex` overrode `[hidden]`; details pane overlap.

Limitations / next: no OCR; source-document removal not supported (metadata edits only); filename-based appendix
matching; Werkzeug dev server (single local operator); parsing child processes run as the operator's user (no
sandbox); supporting PDFs in exports are unmodified originals; no browser E2E tests in CI. Next: Gemini review of
the workbench PR, then decide merge order (processor PR #7 into dev first).

## 2026-12-01 — Workbench stabilization (branch `feature/local-workbench`, PR #8)
Gemini approved PR #7 and PR #8 for integration and controlled local use; this is the final stabilization before
integration. Not merged, not deployed. Implemented by Claude.

- Data root: `config.check_data_root` refuses relative paths, the repository, any Git working tree (`.git` folder
  or file in any ancestor) and roots whose `Workbench/` would contain the repository; enforced in `load_config`,
  `create_app` (hand-built configs) and the CLI (exit 2, clean message).
- `.gitignore`: workbench data names (`**/Workbench/Meetings/`, `meeting.json`, `sources.json`, `reviews.jsonl`,
  `research-index.json`, `RESEARCH_PROMPT.md`, `run-*/`, `job-*.json`, `export-*/`, staging/temp names, `*.text.md`,
  raster images, `config.json`). Not `Workbench/` alone: Git on Windows is case-insensitive and it would match
  `apps/workbench/`. Test asserts `git ls-files -ci --exclude-standard` is empty.
- Exports: each supporting PDF copy is re-scanned by the worker (`info`); `active_content` {scanned, detected,
  keys, neutralized: false, warning} in `research-index.json`, a README section, a prompt note, and
  `supporting_active_content` in the API result/dialog. Upload also records `active_content_detected` per document.
- Uploads (`storage.ingest_documents`): per-file and aggregate page limits from worker page counts; register
  re-checked under the write lock (names, roles, count, bytes, pages, duplicate content); rename/register failure
  removes all files already moved (read-only attribute cleared); version-aware `rmtree` helper.
- Interrupted processes: `JobManager.recover` calls `storage.cleanup_interrupted` per meeting (`.incoming-*`,
  `.export-*.staging`, preview `*.tmp`, atomic-write temps), removes processor staging, keeps finalized runs
  (`run_available`); `JobManager.shutdown` (atexit) terminates the active child and records `interrupted`.
- Reviews: `confirm` only for processor candidates (`not_a_candidate`); `clear` only with an existing decision
  (`nothing_to_clear`, checked under the log lock); `supersedes_review_id`; overview exposes `decisions`.
- Titles: processor skipped/failed manifest entries now carry `title` and `parent_item` (additive, schema 2.0;
  this processor change ships with PR #8). Workbench falls back to `structure.json` for older runs.
- UI: document cards; review dialog (placeholders, candidate/current-decision context, page range hint, inline
  errors, Cancel); Clear decision buttons; skipped-item details with association; job bar auto-hide/Dismiss,
  5-error polling back-off, other-meeting busy state; flash dismiss.
- Tests: `apps/workbench/tests/test_workbench_stabilization.py` (31). Verified locally 2026-12-01 (Windows, Python
  3.14.7, PyMuPDF 1.28.2): processor 67 OK; workbench 86 OK (1 symlink test skipped on Windows).
- Browser smoke test 2026-12-01 (built-in browser, scratch data root under %TEMP%, outside Git): December 7 agenda +
  AppendixC → 33/33 items, 36 attachments, 0 skipped/failed, 6 uncovered pages, candidate AppendixC → 11.8.5,
  unresolved 7.2 Appendix B; counts, ranges and every extract hash identical to `2026-12-07-integration-readiness`
  (60.7 s vs 20 s earlier — data root under %TEMP% with real-time scanning; not investigated further). Verified:
  document cards without horizontal overflow at 1400 px and 760 px; other-meeting busy state; confirm → export
  (AppendixC flagged `/URI x182`, copy byte-identical) → clear; manual association from the queue → clear;
  skipped items titled and associable; partial job bar Dismiss; hard kill mid-job → restart marked the job
  interrupted, removed staging, no stale status; no console errors. `C:\CivicRecords\Input` hash-identical; the real
  `C:\CivicRecords\Workbench` was not used. Smoke decisions were cleared in the scratch log.

- GitHub CI verified 2026-12-01 for commit 7fbdb40 (run 46748606378 push, 46748612832 pull_request): all four jobs
  (ubuntu/windows × Python 3.11/3.14) in each run succeeded with 153 tests (67 processor + 86 workbench, none
  skipped; the Git exclusion tests ran in CI).

Integration: merge PR #7 (`feature/offline-pdf-processor`) into `dev` first, then retarget PR #8 to `dev` and merge.
Both await explicit human authorization. Remaining limitations: no OCR, no process sandbox for parsing children,
filename-based appendix matching, Werkzeug dev server, no browser E2E tests in CI (static frontend contract tests
only), a forced close on Windows cannot run the atexit child cleanup (the next start recovers).

## 2026-12-01 — Integration into dev (PR #7 and PR #8)
Gemini completed the final targeted stabilization review and issued GO for both PRs; the human owner authorized
integration in a fixed order. Performed by Claude. Not merged to `main`, not deployed; no database changes.

- Pre-checks: clean tree; PR heads matched the reviewed commits (PR #7 `73798db`, PR #8 `cb43138`); all CI jobs
  green on both.
- PR #7 (`feature/offline-pdf-processor`) merged into `dev` with a merge commit: **`60a1d5c`**. The resulting tree is
  identical to `73798db` (old `dev` `0b5907e` was an ancestor of the processor branch).
- PR #8 retargeted to `dev`. Diff verified: the same 33 files (+5408/−3) as the reviewed workbench-vs-processor
  diff — `apps/`, workbench tests, operator guide, `.gitignore`, continuity docs, and the additive
  skipped/failed `title`/`parent_item` change in `tools/item_packages.py` with its test. Nothing else.
- CI on the new base: retargeting does not fire `pull_request`, so PR #8 was closed and immediately reopened (with a
  comment) to trigger run 46751475422 — 4/4 jobs succeeded, 67 + 86 tests each. Its merge tree (`062ad09`) equals the
  tree of merging `cb43138` into current `dev`.
- PR #8 merged into `dev` with a merge commit: **`55c94b0`** (tree `062ad09`). Dev CI for `55c94b0`: push run
  46751817131 and pull_request run 46751831813 (draft PR #1 dev→main) — 4/4 jobs each, 67 + 86 tests. PR #7 merge
  push run 46751313090 also succeeded.
- Local regression on `dev` at `55c94b0` (Windows, Python 3.14.7, PyMuPDF 1.28.2, `.venv`): processor 67 OK;
  workbench 86 OK (1 skipped — symlink privilege on Windows). 153 total.
- Feature branches `feature/offline-pdf-processor` and `feature/local-workbench` were kept (not deleted). No other
  PRs touched; draft PRs #1–#5 remain open.

Next: operator use of the Workbench on `dev` with data root `C:\CivicRecords`; decide when `dev` is promoted to
`main` (separate review); remaining limitations listed in the stabilization section above still apply.

## 2026-12-02 — Effective review statuses and appendix-declaration resolution (branch `feature/effective-review-status`)
Operator report from real use: after confirming AppendixC.pdf → 11.8.5 the Review queue showed 0, but the tree
still said "1 external candidate", item details "review: unreviewed" and Run findings "needs review"; and item 7.2
Appendix B stayed unresolved although its attachment is embedded on agenda pp. 16–17. Implemented by Claude.
Not merged, not deployed.

Investigation (read-only on `C:\CivicRecords\Workbench`):
- The decision **did persist**: `reviews.jsonl` for `windsor-council-2026-12-07-workbench` has five append-only
  entries for 11.8.5 (smoke-test confirm → clear → operator confirm → associate → confirm); latest state
  `operator_confirmed`. The queue was correct.
- The UI rendered processor-run fields as if they were current: tree chip from manifest `external_candidates`,
  details chip from item `review_status` (always `unreviewed`), Run findings from the processor's
  `supporting[].association_status` (`needs_review`). Exports hardcoded `review_status: 'unreviewed'`.
- 7.2 Appendix B: the processor matches declarations to embedded attachments only when the bookmark title starts
  with "Appendix <letter>". The bookmark is "GovDeals Details and Breakdown Report" (attachment-2, pp. 16–17), so
  the declaration on p. 13 is `unresolved_not_embedded_or_supplied`. The workbench had no way to resolve it (the
  "Associate a document…" action only links external supporting PDFs and left the declaration unresolved).

Changes (workbench only; processor and manifests unchanged):
- `reviews.py`: effective statuses `unresolved / confirmed / manually_associated / rejected`; per-item summaries
  with three dimensions (attachment review from the log, extraction review = processor `review_status`, research
  review from exports); `counts.outstanding`. New `appendix_declaration` entries in the same append-only log
  (`resolve_embedded`, `resolve_supporting`, `dismiss`, `clear`; evidence required; supersedes chain). Older entries
  without `kind` are read as associations. A supporting-document resolution lapses when its association is no longer
  active (derived, nothing rewritten). Confirm/associate can carry `appendix` to resolve a declaration in one save.
  Deterministic embedded-attachment **suggestions** (attachment title contained in the declaration, or ≥75% title
  word overlap) — hints only.
- UI: tree/details/Run findings/queue show effective statuses; review chips split into boundaries / attachments /
  extraction / research; original processor findings and the item's review history in collapsed "audit" sections;
  declaration dialog; association dialog "Also resolves appendix declaration".
- Export `research-index.json` schema 1.1: per-item `review {extraction, attachment, research}` replaces
  `review_status`; `appendix_declarations` with resolution; `attachment_status` on supporting associations and
  unconfirmed candidates; `processor_findings_audit` with the original findings. Confirmed documents were already
  included; unchanged rule: only for exported items they are associated with (use *Include descendants*).
- Tests: `apps/workbench/tests/test_workbench_review_status.py` (18, synthetic agenda reproducing both cases).
  Verified locally 2026-12-02 (Windows, Python 3.14.7, PyMuPDF 1.28.2): processor 67 OK; workbench 104 OK
  (1 symlink skip).
- Real-data check on a **copy** of the meeting folder (scratch data root under %TEMP%, port 8799): 11.8.5 shows
  confirmed in tree/details/Run findings, outstanding = 1 (7.2 Appendix B) with suggestion attachment-2; resolving it
  in the browser persisted across page reload and a server restart; queue 0; export 11.8 (+descendants) + 7.2
  included AppendixC.pdf (`attachment_status: confirmed`) and the embedded resolution; no console errors. The live
  meeting folder was hash-identical (211 files, cache excluded) before and after.

Operator action: 7.2 Appendix B in the live workspace is still unresolved — resolve it in the Workbench (item 7.2 →
"Resolve with this attachment…"). Note that 11.8/11.8.5 show research "exported (unverified)" because of the
2026-11-30 smoke-test export `export-20261130T232248Z-05af95` that is still in the meeting's exports folder.
Remaining: no operator review of extraction boundaries yet (shown honestly as processor `unreviewed`); processor
matching remains prefix/filename-based (suggestions live in the workbench only); GitHub CI for this branch pending.

## 2026-12-02 — Integration of PR #9 into dev
Gemini independently approved PR #9 (`feature/effective-review-status`); ChatGPT verified its latest successful GitHub
CI run; the human owner authorized integration. Performed by Claude. Not merged to `main`, not deployed; no database
changes; no workspace data touched.

- Pre-checks: PR #9 HEAD = `f08656d3b738ef8bd77692b108240abbd14b0af1` (the reviewed commit), base `dev` at `e001b32`,
  mergeable/clean. CI on `f08656d`: push run 47022932442 and pull_request run 47022970155 — 4/4 jobs each
  (ubuntu/windows × Python 3.11/3.14), 67 processor + 104 workbench tests.
- Merged with a merge commit pinned to the reviewed head (`--match-head-commit`): **`c223aa0`**. Merge tree
  `8074671` is identical to the tree of `f08656d`; diff vs. old `dev` is the same 11 files (+1113/−81).
- Local `dev` fast-forwarded to `c223aa0`. Local regression (Windows, Python 3.14.7, PyMuPDF 1.28.2, `.venv`):
  processor 67 OK; workbench 104 OK (1 skipped — symlink privilege on Windows). 171 total.
- Dev CI for `c223aa0`: push run 47027008420 and pull_request run 47027016359 (draft PR #1 dev→main) succeeded.
- Preserved: meeting workspaces, source documents, processor manifests and `reviews.jsonl` under
  `C:\CivicRecords\Workbench` were not read or modified. The running Workbench was left running (it was started from
  this checkout; the files on disk are unchanged because the trees are identical) — the operator restarts it manually.
- `feature/effective-review-status` retained (local and remote). No other PRs touched; `main` unchanged.

Operator actions still open: restart the Workbench; resolve 7.2 Appendix B in the live workspace (item 7.2 →
"Resolve with this attachment…"). Remaining limitations as listed in the PR #9 section above.

## 2026-12-03 — Version-Aware Research Standard v1 (feature branch, draft PR)
Branch `feature/research-standard-v1` from `dev` (`cdcdd18`). Implemented by Claude; coordinated by ChatGPT; awaiting
Gemini's independent review. Not merged, not deployed; `main`, cloud databases and Cloudflare untouched; no AI API
integrated or called; nothing published.

Operational in the local Workbench (backed by code and tests):
- Data contract `standards/research-record/1.0/` (schema, canonical prompt, two templates, synthetic example) and
  `docs/RESEARCH_STANDARD.md`. Package schema 1.1 unchanged; exports add `research-context.json`, the schema and
  the prompt as sidecar files.
- Document versions and logical documents (`versions.py`, `document-versions.jsonl`): roles, dates, source
  verification status, operator-declared supersedes/supplements with a cycle check, release hints, identical-content
  refusal (409 `identical_content`), manual source checks (future dates refused).
- Stable item identity (`identity.py`, `item-identities.jsonl`): `aik-` keys from the baseline agenda;
  deterministic mapping across agenda versions; ambiguous items block research until an operator decides. A
  consolidated agenda can be processed as another version (`POST /process` with `{"agenda": ...}`).
- Research import (`research.py`, `schema_check.py`): strict JSON parsing, schema, status-claim refusal,
  provenance, page-scope, fingerprint, financial (Decimal) and revision checks; privacy acknowledgement and
  warnings; read-only immutable revisions. Progress (not started / exported / analyzed — unverified) and freshness
  (computed when read) are separate. Approval endpoint returns 501 (fail closed). Draft outputs (`research_outputs.py`)
  are rendered on request and never saved.
- Research UI dialog (import, inventory, revision detail, identities, source check, document-version metadata).

Data-contract foundations only (no code acts on them yet): evidence review, approval for downstream use and
release statuses (`status.events` must be empty); `downstream_use`; incremental comparison (no crawler, no
comparison engine).

Verified 2026-12-03 (Windows, Python 3.14.7, PyMuPDF 1.28.2, `.venv`): processor 67 OK; workbench 161 OK
(1 symlink skip) = 228 tests (171 existing + 57 new synthetic in `test_research_import.py` and
`test_research_versions.py`). Browser smoke test (in-app browser, Workbench on 127.0.0.1:8799, synthetic scratch
data root under %TEMP%, deleted afterwards): research dialog, inventory with stale/update-available freshness,
revision detail, Council Office draft, UI import of a second revision, privacy acknowledgement and duplicate
rejections, manual source check, identity decision for an ambiguous item; no console errors other than the
expected 400/409. Compatibility check on a **copy** of `windsor-council-2026-12-07-workbench` (cache excluded,
deleted afterwards): new GET endpoints and the meeting page returned 200 and wrote nothing; 33 baseline items
received identities; the live folder (231 files) was hash-identical before and after. The live meeting was not
modified.

Operator-reported, not verified in this work: 11.8.5 ↔ Appendix C confirmed and 7.2 Appendix B resolved against the
GovDeals attachment in the live workspace.

Limits and open points: privacy scanning only warns; source checks are manual; no evidence review or approval
workflow; identity mapping relies on extracted text (items without text are ambiguous); outputs are drafts only;
GitHub CI for this branch is reported in the PR.


## 2026-12-04 — PR #10 CI remediation (same-second ordering)
Branch `feature/research-standard-v1`, PR #10 (draft; not merged, not deployed). Implemented by Claude.

Diagnosis: GitHub Actions run 47210104410 (pull_request, `b44f804`) failed on Python 3.11 (ubuntu + windows); the
companion push run 47210047416 also failed on windows 3.11/3.14 and ubuntu 3.14. Every failure had one root cause:
workbench timestamps (`storage.timestamp`) have one-second resolution and ids are `<prefix>-<second>-<random hex>`,
so events in the same second were ordered by a random suffix, a content hash or a strict `>` that treats ties as
"not newer". Local runs passed by timing; fast CI runners exposed it in stages:
1. `derive_freshness`: a release registered in the same second as the research export was not flagged
   (`freshness_unknown` instead of `update_available`).
2. `list_envelopes` sorted by import id: same-second revisions could swap, so the overview could show revision 2 as
   the first revision and revision 1 as "latest" (run 47425007055).
3. `identity.agenda_versions` sorted runs by run id and `versions.build_register`/`release_hints` broke ties by
   content hash: the original and consolidated agendas could swap, inverting the baseline and every item identity
   (run 47426197527, 8 failures on ubuntu 3.11).
4. A test read stored revisions in file-name (import id) order (run 47428727313).

Fixes (commits `9138e73`, `2b81878`, `63870bf`, `941b3c6`): same-second ties now follow causal order — the enforced
revision chain for research revisions and the append-only source register (ingestion order) for runs and document
versions. A same-second release is treated as predating the export only when the register places it at or before
a document the research used or the package contained (export `research-index.json`); otherwise its order is
unknown and it is flagged `new_release_not_assessed`. No timestamp/id formats, schemas, stored data or tests'
assertions were changed. 7 new regression tests (deterministic: mocked same-second ids, reversed suffixes/hashes).

Verified 2026-12-04 (Windows, Python 3.14.7, PyMuPDF 1.28.2, `.venv`): processor 67 OK; workbench 168 OK (1 symlink
skip) = 235. Local stress run with the clock frozen to one second and id suffixes forced to decrease (scratch
harness, not committed): full workbench suite OK; the old code/test reproduces the CI assertions. Python 3.11 was
not available locally (CI covers it). GitHub CI on `941b3c6`: push run 47430672828 and pull_request run
47430680465 both success, all 8 jobs (ubuntu/windows × 3.11/3.14), 235 tests each.

Residual: two processor runs of the *same* agenda started in the same second are still ordered by run id suffix
(affects only `latest_run_id`); the live December 7 workspace was not touched.
