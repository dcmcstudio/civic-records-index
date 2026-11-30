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
