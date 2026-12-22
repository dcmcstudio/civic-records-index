# Index-first meeting pilot (local candidate)

Windsor first. This optional CLI preserves the existing Workbench and item-package flow.
Use only operator-authorized local public documents. The tool does not discover or fetch
sources, establish public eligibility, make AI calls, schedule jobs, publish or delete.
It introduces no new dependency. The eventual Workbench default must be switched only
after adapter integration and review; existing package manifests are not changed.

## One-button local indexing

From the repo root with the pinned requirements installed:

```powershell
py -m tools.indexed_meeting index Agenda.pdf Appendix.pdf --output C:\CivicRecords\Index\meeting-version --meeting-id windsor-example --source-url https://example.invalid/agenda.pdf --supporting-url Appendix.pdf=https://example.invalid/appendix.pdf
```

Use the actual official PDF URLs; the examples are synthetic placeholders.
Omitted URLs remain null, not guessed. Source role, filename, SHA-256, byte/page counts,
candidate structure and page text checksums are recorded. Every input physical page is
indexed once per invocation, including front matter and supporting files. No PDF splits
or pre-rendered images are produced. Textless pages are flagged for OCR review; neither
OCR nor heading fallback is included. Bookmarks, item ranges and external associations
reuse existing analysis and remain unverified. Physical page numbers are one-based,
not printed labels. Original PDFs remain where the operator supplied them.

Output is staged into a new directory. Do not overwrite old runs. This is a candidate
artifact schema (indexed-meeting/1.0), not the existing Workbench package schema.
The directory contains untrusted source text and metadata; do not commit it, publish it,
or send restricted material to third parties. No source rights classification is inferred.

## Explicit export

```powershell
py -m tools.indexed_meeting export Agenda.pdf --sha256 HASH_FROM_INDEX --start 2 --end 3 --output C:\CivicRecords\Exports\selected
```

The export requires the expected original SHA-256 and validates inclusive page bounds.
It writes a new PDF and manifest in a new directory, using the existing best-effort
active-content neutralization and residual scan. It does not certify safety or review
status. The source is checked again before finalizing. There is no automatic extraction.

The local Python function `check_quote(path, expected_sha256, physical_page, quote)`
reopens the original exact PDF version, checks the quote only on that page (case-sensitive,
whitespace normalized), and rejects invalid pages or mismatched versions. Cached text
is never accepted as proof. A textual match does not verify meaning, claims, attribution,
OCR accuracy or completeness; human evidence review is still required.

## Next steps

- Independent review; integrate existing PRs #10/#11/#12/#13 only after approvals.
- Adapt the Workbench to show originals and candidate page ranges and export on request;
  validate page-level citations and source eligibility in research imports.
- Add deduplicated version-aware jobs and search adapter, then on-demand image/region
  export, change detection, heading fallback, and automated source discovery.
- Pilot on authorized Windsor records and measure operator time/bytes; current tests are
  synthetic only. No automatic model or calendar execution is included.
