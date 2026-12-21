# Windsor-first search and REA development pilot — 2026-12-20

Status: owner approved a bounded pilot; implementation candidate, not release approval.
Baseline: dev cdcdd189aaeda513b8b95f2d3b9e1c73b322ef87. Preserve draft PRs #10 and #11 unchanged.
Project System 1.4; product playbook reuse-first extension; OS Foundation EFF-001–012 applied by
reusing SQLite, pinned REA, scoped evidence and deterministic tests. No paid AI or service.

## REA trial
Fork documentation: https://github.com/dcmcstudio/rea/blob/main/docs/browser-observation.md
and docs/web-network-captures.md; MIT license for REA-authored code, other rights distinct.
Official npm package rea-agents@6.8.0 installed with --ignore-scripts in scratch, outside CRI;
Node 24.24.0. No agent configuration, runtime dependency or global installation changed.
Package integrity reported by npm:
sha512-9QDeRnGqEDzABZyr04eLnBXBv/c6I9/TWu/6M0MD4pEfkySI/BIgwTODIbAReX3C1x6hjw9+Jlx4A2yUSPZ9ww==
Install warns of deprecated dependencies; wider dependency/security audit not performed.
Local synthetic HAR test (no cookies, credentials, real municipal data or requests):
```sh
# From the separate reviewed/pinned REA install:
node node_modules/rea-agents/scripts/rea.mjs inspect-web-network-capture /absolute/path/to/rea-synthetic.har har --format json
```
Fixture in tests/fixtures/rea-synthetic.har; SHA256 50295066c999806fef53945bd1c94f4c0886656785f66c69b32380ed6a28cf1c.
Successful decoder result: one recorded GET, status 200, synthetic JSON response, record ordinal 0,
sensitive value count 0. Historical capture, not live network evidence. CDP test blocked: Chromium
wrapper exists but executable absent. No competitor network observation, private endpoint access,
script export, scraping, capture/replay of authentication, code copying or dataset reuse.
Prior public manual audit is functional benchmark (Library Civic-Lens-Competitive-Audit-2026-12-20.md).
A later authorized pilot can use a clean browser profile and public navigation only; record bounded
non-sensitive behaviour evidence, not raw competitor data. Treat unknown backend as unknown.
Replica is a future optional prototype tool; not installed. Mimic excluded for rival traffic;
consider only authorized owned APIs. No procurement.

## First search contract
Public audit observed text queries, filters (location, type, date, body), relevance/newest,
linked results and original sources. Independently implemented local SQLite FTS5 page search:
- explicit municipality scope, type, meeting ID and exact SHA256 version filters;
- literal all-terms or explicit phrase, relevance/newest, deterministic tie break and bounded pagination;
- physical page, official URL supplied by caller, meeting/item/document/version and plain-text excerpt;
- both versions remain visible; no guessing which is current, no claim of adoption or verification.
Only explicit selected_public_source input accepted. Caller must independently establish rights,
official URL/host, public eligibility and provenance; string validation is not a privacy screen.
All results unverified research. Never render snippets as HTML. No automatic Workbench scan;
no API, filesystem writes, new database schema, public access, AI or network.
In-memory index rebuilt per call, capped at 5,000 pages/10 million text characters; larger
production corpus needs measured persistent indexing and version-aware adapter. No raw FTS syntax,
negation, date/body facets, stemming/synonyms, OCR, snippets with highlighted matches or UI yet.
Requires SQLite with FTS5 enabled; CI must verify supported Windows/Python variants.

## Next bounded batches
1. Independent review PR10 + PR11 + this search candidate; preserve exact heads, merge only with owner approval.
2. Build vetted Workbench adapter for page text and exact original source hashes, URLs, physical pages,
   public-source eligibility, associations and supplementary version roles. Reject missing provenance,
   restricted material and ambiguous boundaries. Test against copied authorized Windsor packages.
3. Reconcile official portal discovery/calendar/cancellations against dev and source completeness.
4. Add distinct accessible Windsor local dashboard, search UI, meeting/item/source views, drafts and
   version-aware summaries. Use our own components; no competitor UI clone. Test keyboard/reflow.
5. Add read-only connector only for permitted verified records behind explicit publication gate;
   then minutes/motions/recorded votes, rosters, applications, finance, alerts.
No live deploy, data imports, publishing, private data flow, deletion, national rollout or spend.
