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
    exports\export-<time>-<id>\   research packages
    cache\previews\               page images (safe to delete; regenerated on demand)
```

Existing folders such as `C:\CivicRecords\Input` and `C:\CivicRecords\Output` are not read or written.

## Workflow

1. **Meeting library** (home page): create a meeting with municipality, meeting body, date and title. The local
   identifier is generated (`city-of-windsor-city-council-2026-12-07`) unless you enter one. Reopen any meeting
   from the list; opening a meeting never reprocesses it.
2. **Documents**: select one or more PDFs and give each a role:
   - *Primary agenda* — the full agenda package; exactly one is processed for items.
   - *Consolidated agenda* — stored, fingerprinted and previewable, but **not** processed or merged with the full
     agenda (they cannot be assumed to align).
   - *Supporting document* — e.g. `AppendixC.pdf`; matched to declared appendices by file name as a candidate.
   Optionally record the official source URL for each file. URLs are metadata only and are never fetched.
   Files are checked for name safety, size, count and a PDF header, then validated (parse, encryption, damage,
   page limits) in a separate process before they are accepted; either all selected files are added or none.
   Keep the official file names: appendix matching relies on them.
3. **Process documents**: runs `python -m tools.item_packages` as a separate process (one job at a time) with a
   wall-clock timeout. Progress is shown live. Outcomes:
   *completed* (every detected item exported), *partial* (items skipped for ambiguous boundaries or failed),
   *failed* (fatal error with code and message; nothing written), *timed out* (process stopped; partial temporary
   output removed), *interrupted* (the workbench stopped mid-job). Each run is a new folder; earlier runs stay
   untouched and selectable in the **Run** menu.
4. **Review the agenda**: the left tree shows sections, items and sub-items with original page ranges,
   attachment counts and flags. Search filters by item number or title. Selecting an item shows:
   page images of the original agenda pages (rendered in a separate process; PDF scripts never run), the
   extracted text as plain untrusted text, embedded attachments, external attachment candidates, unresolved
   appendix declarations and boundary evidence. **Run findings** lists uncovered pages, unresolved declarations,
   supporting-document status, skipped/failed items and processor warnings. Use ‹ › (or arrow keys) to page.
5. **Review associations** (item details or **Review queue**): *Confirm* or *Reject* a processor candidate,
   *Manually associate* a supporting document with an item, or *Clear* a decision. Confirm/associate require an
   evidence note and the original agenda page that supports it. Decisions are appended to `reviews.jsonl`; the
   latest decision per item/document wins, history is kept, and processor manifests are never changed.
6. **Export research package**: tick items in the tree (optionally include descendants), optionally add specific
   embedded attachments, and choose whether to include operator-confirmed supporting documents. The package
   contains item PDFs/text/metadata, separately selected attachments (only when their item is not already
   included), confirmed supporting PDFs (copied once even if associated with several items) with extracted text,
   `research-index.json` (fingerprints, original page ranges, association status, source URLs), `README.md` and
   `RESEARCH_PROMPT.md`. Copy the prompt from the dialog into your research tool; it instructs the reader to treat
   all municipal content as untrusted evidence and to distinguish proposals, recommendations, adopted decisions
   and recorded votes. Unconfirmed candidates are listed but not included.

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

Example `C:\CivicRecords\Workbench\config.json`: `{"processing_timeout_seconds": 1800, "max_total_mb": 800}`.
Unknown keys or out-of-range values stop the workbench at start-up with an error.

## Safety notes

- Only requests from this computer with the expected Host header are served; every change needs the page's
  CSRF token and is refused from other origins. Pages allow no external scripts, styles, frames or connections.
- PyMuPDF parses untrusted PDFs in child processes, not in the web server, but those processes still run as your
  Windows user. Use only trusted municipal PDFs; for unknown files use a low-privilege account or a disposable VM.
- Exported item PDFs have links/JavaScript/embedded files removed (best effort, not verified sanitization).
  Supporting PDFs in exports are copies of the originals; open them with PDF JavaScript disabled.
- Extracted text may contain prompt-injection; treat it as data.

## Troubleshooting

- *Port in use*: start with `-Port 8770`.
- *"Another processing job is running"*: wait for it; only one job runs at a time.
- *Missing or invalid CSRF token*: reload the page (tokens reset when the workbench restarts).
- *Timed out*: raise `processing_timeout_seconds` in `config.json`, restart, and process again (a new run).
- *Preview unavailable*: the message shows the worker error code (e.g. page out of range).

## Tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s apps\workbench\tests -v
```

Synthetic PDFs only. GitHub Actions runs these with the processor tests on Windows and Linux.
