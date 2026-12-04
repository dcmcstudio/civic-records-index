# Architecture and product decisions

## 2026-11-21 — Independent shared service
Civic Records Index is a separate open-source project. Council Office and VoterHub consume verified public information via different interfaces and permissions. Do not share Council Office private data with VoterHub.

## 2026-11-21 — Open-source boundary
Code MIT-licensed; repository contains synthetic fixtures and documented links, not scraped PDF bundles or private credentials. Data reuse/copyright assessed separately by source.

## 2026-11-21 — Source-first retention
Official public URL is primary reference. Database persists metadata, evidence links, relationships and version identities; SharePoint may cache PDFs. The 90-day clock starts on meeting date and triggers eligibility REVIEW only. Holds, source validation and human approval required before any deletion.

## 2026-11-21 — Initial runtime and cost posture
Plan Cloudflare Workers + D1 for indexes; only build/deploy after verification. Discovery, checksum, parsing and link checks are deterministic first. Optional specialized AI agents later, bounded budgets, provenance checks and publication gates. No live services deployed at bootstrap.

## 2026-11-21 — Branches and agent collaboration
`main` stable and `dev` active integration. Feature branches/PR review recommended. One writing agent at a time; shared AGENTS.md and lightweight CLAUDE.md/GEMINI.md.

## 2026-11-30 — Deterministic local preprocessing boundary
Local PDF extraction and cryptographic hashing run without LLM, network, database, or API. Item-number matches are **candidates**, never authoritative item-to-document mappings. PDF splitting requires operator-reviewed 1-based page ranges until stronger provenance-backed boundaries are established. Official sources remain canonical; downloaded meeting PDFs/extracted text must not enter Git history.

## 2026-11-30 — Candidate exports versus verified records
Automatic local draft exports may use structurally valid outline-derived ranges without human preapproval; ambiguous ranges are skipped. Exports remain explicitly unverified and are not publication-ready. External attachments require verification before inclusion as associated documents. Existing reviewed-split workflow remains separate.

## 2026-11-30 — Offline processor safety and boundary policy
- Non-item level-1/2 bookmarks are structural boundaries that end the preceding item; destination-less or same-page
  boundaries make the item ambiguous rather than guessed. Ambiguity is skipped with reason codes, never resolved silently.
- Encrypted PDFs (including owner-password-only) and PDFs that require structural repair are rejected by default.
- Outputs are staged and finalized by rename; existing outputs are never overwritten.
- The parsed bytes are the hashed bytes, and sources are re-hashed after export; any change aborts the run.
- Exported PDFs are stripped of links/JavaScript/embedded files and rescanned, but are not described as sanitized.
- Extracted text is fenced and labelled untrusted. Manifest schema version 2.0 is shared by all outputs.
- External appendix matching stays filename-based and `needs_review`; it never confirms associations.

## 2026-11-30 — Pinned parser dependency and CI gate
PyMuPDF is pinned to an exact, tested version in `requirements.txt` because it parses untrusted PDFs; upgrades are
deliberate changes that must pass CI on Windows and Linux and a local benchmark re-run. Aggregate input limits
(combined bytes before reading, combined pages during loading) apply to every processor entry point.

## 2026-11-30 — Local workbench boundaries
- The workbench is a single-operator local tool: 127.0.0.1 only, no debug, CSRF/origin/host checks, strict CSP,
  no external assets, network fetches or AI calls. It is not a service and must not be exposed.
- The processor remains the only extraction engine; the workbench invokes it as a subprocess per job and renders
  previews in separate worker processes, never with PyMuPDF inside web-server threads.
- Processor runs are immutable evidence. Operator decisions live in an append-only log beside them and are labelled
  `operator_confirmed`/`operator_associated`, never verified or publishable. Consolidated agendas are retained with
  their role and are not merged with the full agenda.
- Research exports are local, unverified packages; only operator-confirmed supporting documents are included.

## 2026-12-01 — Workbench data placement and supporting-PDF warnings
- Workbench data must live outside this repository and outside any Git working tree; the workbench refuses to
  start otherwise. `.gitignore` patterns for workbench data are a second line of defence, not the control.
- Supporting PDFs are exported as unmodified originals (their hashes are evidence) and are therefore always
  labelled: every export records a fresh active-content scan of the copied file and warns in the index, README,
  prompt and UI. A clean scan is reported as "not proof of safety", never as sanitized.
- Review semantics: only processor candidates can be confirmed; other pairs are manual associations. Clearing
  requires an existing decision; every decision records the one it supersedes. Nothing is ever rewritten.

## 2026-12-01 — Processor and Workbench integrated into dev
- After Gemini's final stabilization GO and explicit human authorization, PR #7 then PR #8 were merged into `dev`
  with merge commits (`60a1d5c`, `55c94b0`) to preserve feature-branch ancestry; feature branches are retained.
- The Workbench on `dev` is approved for controlled, single-operator local use only. It remains unverified research
  tooling: no deployment, no publication, no database, and `main` is unchanged until a separate promotion review.
- A PR retargeted to a new base must have CI evidence for that base before merge; when retargeting does not trigger
  CI, close/reopen (or an equivalent trigger) is used and the tested merge tree is compared with the final result.

## 2026-12-02 — Effective review status and appendix declarations
- The interface never presents a processor finding as a current status. Effective statuses are derived at read time
  from the immutable run plus the append-only review log; processor values appear only in labelled audit sections.
- Attachment review, extraction (boundary) review and research review are distinct dimensions. None is "verified";
  extraction review stays the processor's `unreviewed` until an operator boundary review exists.
- Unmatched appendix declarations are resolved by operator decisions (`kind: appendix_declaration`) in the same
  `reviews.jsonl`; entries without `kind` are associations. A resolution that depends on an association lapses when
  that association is no longer active. Matching suggestions are deterministic hints computed in the workbench and are
  never applied automatically; processor matching rules and manifests are unchanged.

## 2026-12-02 — PR #9 integrated into dev
- After Gemini's independent approval, ChatGPT's CI verification and explicit human authorization, PR #9 was merged into
  `dev` with a merge commit (`c223aa0`) pinned to the reviewed head `f08656d`, matching the PR #7/#8 convention. Effective
  review statuses and appendix-declaration resolution are now part of the controlled local Workbench on `dev`; still
  unverified research tooling, no deployment, `main` unchanged until a separate promotion review.

## 2026-12-03 — Version-aware research standard v1
- Research is exchanged as a provider-neutral data contract (`civic-records-index/research-record` 1.0); package
  schema 1.1 stays the export format. The Workbench integrates no AI provider: records are produced elsewhere and
  imported as untrusted content.
- Identity: document versions are exact files (`dv-` + SHA-256 prefix); logical documents group versions only by
  explicit operator declaration (never inferred from names or URLs). Stable item keys (`aik-`) are seeded from the
  baseline agenda and carried across agenda versions by a deterministic, pure mapping that refuses to guess:
  anything uncertain is `ambiguous` and blocks research until an operator records an identity decision.
- Lifecycle stages are implemented only where a real control exists: not started, exported and analyzed —
  unverified. Evidence review, approval for downstream use and release are not implemented and fail closed.
  Records cannot claim verification or approval status.
- Freshness is a separate dimension derived at read time and never stored. Without a manual source check after the
  research, it is `freshness_unknown`; a successful import never implies currency.
- Financial amounts are exact decimal strings; derived values are recomputed; recommendations are never treated as
  decisions without official outcome evidence.
- Incremental comparison is a data-contract foundation only: no crawler and no comparison engine in v1.

## 2026-12-04 — Ordering of same-second events
- Workbench timestamps keep one-second resolution and ids keep their format (stored data and live workspaces stay
  compatible). Time is never the only ordering key: ties are broken by causal records — the enforced revision
  chain for research revisions and the append-only source register for document versions and agenda runs — never
  by random id suffixes or content hashes.
- When causal order cannot be established, freshness errs towards caution: a same-second release that is not
  proven to predate the export is reported as `new_release_not_assessed`, never as already reflected.
