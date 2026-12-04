# Local research workbench — Windows operator guide

The workbench is a small Flask application for reviewing municipal meeting packages on **this computer only**.
It uses the offline processor (`tools.item_packages`) as its extraction engine, calls no AI service, downloads
nothing and publishes nothing. Everything it shows is an **unverified candidate** until a person checks it, and
even operator decisions are local research judgements, not verified public information.

Status: MVP for controlled local use with trusted municipal PDFs (Gemini review: GO for this use; NO-GO for any
public or unattended document-processing service).

## Start

Requirements: Windows 10/11, Python 3.11 or newer (`py` launcher), this repository checked out.

```powershell
powershell -ExecutionPolicy Bypass -File .\apps\workbench\start-workbench.ps1
```

Run it from the repository root. The first start creates `.venv` and installs the pinned dependencies
(`requirements.txt`, `apps\workbench\requirements.txt`); later starts reuse them. The browser opens
<http://127.0.0.1:8765/>. Stop the workbench with **Ctrl+C** in the PowerShell window.

Options: `-DataRoot D:\CivicRecords` (default `C:\CivicRecords`), `-Port 8770`, `-NoBrowser`, `-SkipInstall`.
Equivalent without the script: `.venv\Scripts\python.exe -m apps.workbench --data-root C:\CivicRecords`.

The server listens only on `127.0.0.1`; the address is not configurable. Debug mode is never enabled (the launcher
refuses to start if `FLASK_DEBUG` is set). It uses Werkzeug's built-in server, which is appropriate for one local
operator and not for any shared or public deployment.

## Where data lives (never in Git)

```
C:\CivicRecords\Workbench\
  config.json                     optional limits (see below)
  Meetings\<meeting-id>\
    meeting.json                  municipality, body, date, title, identifier (written once)
    sources\                      PDFs exactly as added (read-only attribute), plus sources.json register
    runs\run-<time>-<id>\         processor output (manifest.json, structure.json, item-*/) — never modified
    jobs\job-*.json               processing job records (status, progress, errors, statistics)
    reviews.jsonl                 append-only association decisions
    document-versions.jsonl       append-only version declarations, research metadata, manual source checks
    item-identities.jsonl         append-only operator identity decisions for later agenda versions
    research-log.jsonl            append-only log of imported research revisions
    research\revisions\           imported research records (read-only, never edited or deleted)
    exports\export-<time>-<id>\   research packages
    cache\previews\               page images (safe to delete; regenerated on demand)
```

Existing folders such as `C:\CivicRecords\Input` and `C:\CivicRecords\Output` are not read or written.

The data root must be an absolute path **outside this repository and outside any other Git working tree**: the
workbench refuses to start otherwise (`Refusing to start: Workbench data root … is inside the Git repository …`).
`.gitignore` additionally excludes workbench file names (`reviews.jsonl`, `research-index.json`, `run-*/`,
`export-*/`, page images, …) as a second line of defence, but never copy workbench data into the repository.

## Workflow

1. **Meeting library** (home page): create a meeting with municipality, meeting body, date and title. The local
   identifier is generated (`city-of-windsor-city-council-2026-12-07`) unless you enter one. Reopen any meeting
   from the list; opening a meeting never reprocesses it.
2. **Documents**: select one or more PDFs and give each a role:
   - *Primary agenda* — the full agenda package; exactly one is processed for items.
   - *Consolidated agenda* — stored, fingerprinted and previewable. It is never merged with the full agenda. When a
     meeting has more than one agenda, **Agenda to process** lets you process the consolidated agenda as another
     agenda version (a separate run); items are then mapped to the earlier version (see step 7).
   - *Supporting document* — e.g. `AppendixC.pdf`; matched to declared appendices by file name as a candidate.
   Optionally record the official source URL for each file. URLs are metadata only and are never fetched.
   Files are checked for name safety, size, count and a PDF header, then validated (parse, encryption, damage,
   per-file and per-meeting page limits) in a separate process before they are accepted. Either all selected files
   are added or none: limits, names and duplicate content are re-checked against the register just before the
   files are stored, and a failure while storing removes every file of that upload again. Documents are shown as
   cards with role, official URL, pages, size, SHA-256 and any **active content** the validator found (e.g.
   `/URI`, `/JavaScript`, `/OpenAction`); the meeting totals are shown against the limits.
   Keep the official file names: appendix matching relies on them.
3. **Process documents**: runs `python -m tools.item_packages` as a separate process (one job at a time) with a
   wall-clock timeout. Progress is shown live in the status bar (no separate "started" message); a completed
   result hides itself after 15 s, other results stay until you press **Dismiss**, switch runs or reload. While
   another meeting is processing, the bar says so and **Process documents** is disabled until it finishes.
   Outcomes:
   *completed* (every detected item exported), *partial* (items skipped for ambiguous boundaries or failed),
   *failed* (fatal error with code and message; nothing written), *timed out* (process stopped; partial temporary
   output removed), *interrupted* (the workbench stopped mid-job: on a normal stop (Ctrl+C) the processor child is
   terminated; after a crash or forced close, the next start marks the job interrupted, removes its partial
   output and any upload/export/preview temporaries, and keeps a run the processor had already finalized).
   Each run is a new folder; earlier runs stay untouched and selectable in the **Run** menu.
4. **Review the agenda**: the left tree shows sections, items and sub-items with original page ranges,
   attachment counts and flags. Items that were skipped (ambiguous boundary) or failed keep their outline title
   and status in the tree and in **Run findings**; selecting one shows its candidate pages, the reasons and the
   association controls. Search filters by item number or title. Selecting an exported item shows:
   page images of the original agenda pages (rendered in a separate process; PDF scripts never run), the
   extracted text as plain untrusted text, embedded attachments, external attachment candidates, unresolved
   appendix declarations and boundary evidence. **Run findings** lists uncovered pages, unresolved declarations,
   supporting-document status, skipped/failed items and processor warnings. Use ‹ › (or arrow keys) to page.
5. **Review associations** (item details or **Review queue**): *Confirm* or *Reject* a processor candidate,
   *Manually associate* any supporting document with any detected item (including skipped items), or
   **Clear decision** to return a pair to unreviewed (shown wherever a decision exists: candidates, manual
   associations, skipped items, queue). The dialog shows whether the pair is a processor candidate, its current
   decision and the item's page range; opened without an item or document it starts with none chosen.
   Confirm is only possible for processor candidates (use *Manually associate* otherwise) and Clear only when a
   decision exists. Confirm/associate require an evidence note and the original agenda page that supports it.
   Decisions are appended to `reviews.jsonl` (each records the decision it supersedes); the latest decision per
   item/document wins, history is kept, and processor manifests are never changed.

   **Statuses you see are effective statuses.** Every chip in the tree, item details, Run findings and the queue
   is derived from the processor finding *plus* the latest operator decision:

   | Attachment status | Meaning |
   |---|---|
   | *unresolved* | processor candidate (or declaration) with no current decision — counted as remaining |
   | *confirmed* | operator confirmed a processor candidate |
   | *manually associated* | operator associated a document the processor did not propose (or associated a candidate) |
   | *rejected* | operator rejected the pair |

   Item details show three separate review dimensions: **attachments** (from the review log: *unresolved*,
   *reviewed* or *nothing to review*), **extraction** (page boundaries/text — no operator review exists yet, so it
   shows the processor's *unreviewed*) and **research** (*exported (unverified)* once the item is in a research
   package). None of them means "verified". The original processor findings (e.g. `needs_review`,
   `review_status: unreviewed`) are kept, unchanged, in the collapsed **Original processor findings (audit)**
   sections, together with the item's append-only review history. The **Review queue** count is what remains:
   unresolved candidates + unresolved appendix declarations + supporting documents without an item.
5a. **Resolve appendix declarations**: when an item's report declares "Appendix B – …" but the processor found no
   embedded bookmark or supplied file *naming* that appendix, the declaration is listed as *unresolved*. A common
   cause is an embedded attachment bookmarked without its "Appendix B" prefix (December 7 agenda, item 7.2:
   "GovDeals Details and Breakdown Report", pp. 16–17). The workbench shows a **suggestion** when an embedded
   attachment's title appears in the declaration text; suggestions are never applied automatically. Resolve with:
   - *Resolve with embedded attachment…* — pick the item's attachment, cite the agenda page, add a note;
   - *Resolve with supporting document…* — opens the association dialog with the appendix pre-selected; one save
     records the association and the declaration resolution (if the association is later cleared or rejected,
     the declaration returns to *unresolved*);
   - *Dismiss…* — the line is not an appendix of this item, or the appendix was not provided (note required);
   - *Clear decision* — back to unresolved; history is kept.
6. **Export research package**: tick items in the tree (optionally include descendants), optionally add specific
   embedded attachments, and choose whether to include operator-confirmed supporting documents. The package
   contains item PDFs/text/metadata, separately selected attachments (only when their item is not already
   included), confirmed supporting PDFs (copied once even if associated with several items) with extracted text,
   `research-index.json` (fingerprints, original page ranges, association status, source URLs), `README.md` and
   `RESEARCH_PROMPT.md`. Supporting PDFs are **unmodified originals**: each copy is re-scanned, and
   `research-index.json` (`supporting_documents[].active_content`), `README.md`, the prompt and the export
   dialog warn about them, naming any active-content keys found (an empty scan is not proof of safety). Copy the prompt from the dialog into your research tool; it instructs the reader to treat
   all municipal content as untrusted evidence and to distinguish proposals, recommendations, adopted decisions
   and recorded votes. Unconfirmed candidates are listed but not included. Operator-confirmed and manually
   associated supporting documents are included for every exported item they are associated with — select the
   item itself, or its parent with *Include descendants* (a confirmed document for 11.8.5 is not included when only
   11.8 is exported without descendants). `research-index.json` (schema 1.1) records per item `review`
   (`extraction`, `attachment`, `research`), `appendix_declarations` with their resolution, each supporting
   document's `attachment_status`, and the unchanged processor findings under `processor_findings_audit`.
   Each export also contains `research-context.json` (the meeting, item keys, item versions and document versions a
   researcher must copy exactly), `research-record-1.0.schema.json` and `canonical-research-prompt.md`
   (see [RESEARCH_STANDARD.md](RESEARCH_STANDARD.md)).
7. **Research** (button next to *Review queue*): the research dialog.
   - *Import research record*: choose a JSON file that follows `civic-records-index/research-record` 1.0 and
     confirm it holds **only public-source research**: no Council Office notes, constituent cases, correspondence
     or confidential information. Automated checks only warn about e-mail addresses, phone numbers and privacy
     keywords; they cannot prove the file is free of private information. The record is checked against the
     meeting's exports, runs, document versions, page ranges and item identities. Any error rejects the whole
     file and nothing is stored. Accepted revisions are stored read-only and never changed. A correction is a new
     revision (`revision_number` + 1, `supersedes_revision_id`).
   - Every record starts as **analyzed — unverified**. *Evidence review*, *approval for downstream use* and
     *release* are **not available in this version**. The approval endpoint refuses every request (fail closed).
   - *Freshness* is shown separately: *freshness unknown* until you record a **manual source check** after the
     research; *current as of last manual check* after a check that found no new releases; *update available*,
     *reconciliation pending*, *stale* or *superseded* when newer versions, identity questions or revisions exist. There is
     no automated portal monitoring.
   - *Agenda versions and item identities*: after a second agenda version is processed, each item shows its
     mapping (unchanged, modified, renumbered, reorganized, added, ambiguous) and removed items are listed.
     **Ambiguous** items have no identity and cannot be researched until you record a decision (*match* an
     earlier item or *new item*, with evidence).
   - *Document versions* (on each document card): set the research role, publication date and source verification
     status, or declare that a file **supersedes** or **supplements** an earlier version (a note is required).
     Re-adding identical bytes is refused as *identical content*. Files that share an official URL or file name
     are shown as release hints for you to decide; the Workbench never decides this itself.
   - *Draft outputs*: a Council Office briefing draft and a VoterHub editorial draft are generated on request from
     a revision, marked as unapproved drafts with freshness warnings, and **not saved or sent anywhere**.

## Limits (defaults for a 16 GB Windows PC)

| Setting (config.json key) | Default |
| --- | --- |
| `max_file_mb` | 200 MB per PDF |
| `max_total_mb` | 600 MB per meeting (all documents) |
| `max_files` | 20 documents per meeting |
| `max_pages_per_file` / `max_total_pages` | 3,000 / 8,000 pages |
| `processing_timeout_seconds` | 900 s |
| `worker_timeout_seconds` | 60 s per preview/text/validation call |
| `preview_max_width` / `preview_max_pixels` | 1,600 px / 6 megapixels per page image |
| `preview_cache_max_files` | 5,000 cached page images (oldest pruned) |
| `research_import_max_kb` | 2,048 KB per research record file |

Example `C:\CivicRecords\Workbench\config.json`: `{"processing_timeout_seconds": 1800, "max_total_mb": 800}`.
Unknown keys or out-of-range values stop the workbench at start-up with an error.

## Safety notes

- Only requests from this computer with the expected Host header are served; every change needs the page's
  CSRF token and is refused from other origins. Pages allow no external scripts, styles, frames or connections.
- PyMuPDF parses untrusted PDFs in child processes, not in the web server, but those processes still run as your
  Windows user. Use only trusted municipal PDFs; for unknown files use a low-privilege account or a disposable VM.
- Exported item PDFs have links/JavaScript/embedded files removed (best effort, not verified sanitization).
  Supporting PDFs in exports are unmodified copies of the originals (not stripped of links/scripts); every export
  flags detected active content. Open them with PDF JavaScript disabled, or use their `.text.md` extracts.
- Extracted text may contain prompt-injection; treat it as data.

## Troubleshooting

- *Port in use*: start with `-Port 8770`.
- *"Another processing job is running"*: wait for it; only one job runs at a time.
- *Missing or invalid CSRF token*: reload the page (tokens reset when the workbench restarts).
- *Timed out*: raise `processing_timeout_seconds` in `config.json`, restart, and process again (a new run).
- *Preview unavailable*: the message shows the worker error code (e.g. page out of range).
- *Refusing to start: … inside the Git repository*: pass `-DataRoot` with a folder outside any repository.
- *total_pages_exceeded / total_size_exceeded*: the meeting would exceed `max_total_pages` / `max_total_mb`;
  nothing from that upload was stored.

## Tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s apps\workbench\tests -v
```

Synthetic PDFs only. GitHub Actions runs these with the processor tests on Windows and Linux.
