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
