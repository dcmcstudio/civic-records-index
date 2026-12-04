# Version-Aware Research Standard v1

Status: **data contract v1.0, implemented in the local Workbench on `feature/research-standard-v1` (not merged).**
This standard has not been certified, audited for ISO compliance or approved by any municipal IT function.

The standard defines how research about a public council meeting is recorded so that every claim can be traced
to a specific version of a specific public source document. The same format works for any research provider
(human, AI-assisted or mixed). No AI provider is integrated, called or required by the Workbench.

| Artifact | Path |
| --- | --- |
| JSON Schema (Draft 2020-12), id `civic-records-index/research-record`, version `1.0` | [`standards/research-record/1.0/research-record.schema.json`](../standards/research-record/1.0/research-record.schema.json) |
| Canonical prompt (`civic-records-index/research-prompt` 1.0) | [`standards/research-record/1.0/canonical-research-prompt.md`](../standards/research-record/1.0/canonical-research-prompt.md) |
| Council Office briefing template | [`standards/research-record/1.0/templates/council-office-briefing.md`](../standards/research-record/1.0/templates/council-office-briefing.md) |
| VoterHub editorial draft template | [`standards/research-record/1.0/templates/voterhub-editorial-draft.md`](../standards/research-record/1.0/templates/voterhub-editorial-draft.md) |
| Synthetic example record (not real municipal content) | [`standards/research-record/1.0/examples/synthetic-research-record.json`](../standards/research-record/1.0/examples/synthetic-research-record.json) |

Package schema `1.1` (`research-index.json` in Workbench exports) is unchanged. The research record is a separate,
additional contract that *references* exports by `export_id`, `run_id` and the SHA-256 of the run manifest.

## 1. Scope and privacy boundary

- Research records describe **public source documents only**: agendas, staff reports, attachments, minutes,
  decision records and recorded votes.
- Private Council Office notes, constituent case records, correspondence and any confidential information must
  never enter Civic Records Index or VoterHub. Records declare `scope.contains_private_information: false`
  (a schema constant). Import also needs an explicit operator acknowledgement.
- The Workbench scans imported text for e-mail addresses, phone numbers and privacy keywords. Matches only produce
  **warnings**. The scan cannot prove that a record contains no private information.

## 2. Identity model

### 2.1 Meetings
`meeting.meeting_id` is the Workbench meeting id (a stable slug). A record covers exactly one meeting.

### 2.2 Logical documents and document versions
- **Document version** `dv-<first 16 hex of SHA-256>`: one exact file. Its fields are role, filename, SHA-256,
  page count, source URL, publication date, discovery date and source verification status.
- **Logical document** `doc-<sha16 of its first version>`: a group of versions. A version is attached to an earlier
  one only by an explicit operator declaration (`supersedes` or `supplements`, with a note and a cycle check). The
  Workbench never infers supersession from file names or URLs.
- **Roles** (11): `original_agenda`, `consolidated_agenda`, `revised_agenda`, `staff_report`,
  `supporting_attachment`, `supplementary_correspondence`, `presentation`, `replacement_document`,
  `meeting_minutes`, `official_decision_record`, `recorded_vote`.
- Re-uploading identical bytes returns HTTP 409 with `classification: identical_content`. Release hints compare
  URL, file name and fingerprint, and classify a new file as `identical_content`, `possible_new_version` or
  `new_document`. These are hints only; the operator decides.
- Version facts live in the append-only log `document-versions.jsonl`, in the meeting folder.

### 2.3 Agenda items and item versions
- **Item version** `iv-<agenda sha16>-<displayed number>`: an item as it appears in one agenda version.
- **Item key** `aik-<16 hex>`: the stable identity across agenda versions. It is seeded from the baseline agenda
  (the agenda of the oldest run) as `sha256(meeting | baseline agenda sha | number)`.
- When a newer agenda version is processed, its items are mapped to the previous version by a deterministic,
  pure function, using a content fingerprint that ignores pagination (normalized words of the item text):

| Status | Rule |
| --- | --- |
| `unchanged` | same fingerprint, same number, same title, same parent |
| `renumbered` | same fingerprint, different number |
| `reorganized` | same fingerprint, different parent section |
| `modified` | same fingerprint with a changed title, or same title and number with different known content |
| `added` | no candidate in the previous version |
| `removed` | previous item with no successor |
| `ambiguous` | more than one plausible match, or a match that cannot be confirmed (e.g. same number, different title and content) |

- An **ambiguous** item has no item key until an operator resolves it (`match` or `new_item`, recorded in the
  append-only `item-identities.jsonl`). Research cannot be imported for an unresolved ambiguous item.

## 3. Evidence and provenance

- Every evidence entry names a registered document version (id **and** SHA-256), a physical 1-based PDF page range,
  the item key and item version, and the run and export that produced it. External sources that are not
  registered are allowed only as `external_unregistered` and can never support a reported fact on their own.
- Import checks every entry: the fingerprint must match, the pages must exist, the pages must lie inside the exported
  item or supporting-document range, and the supporting document must be in the export.
- Claims are classified as `reported_fact`, `forecast_or_estimate`, `proposal`, `staff_recommendation`,
  `committee_recommendation`, `adopted_decision`, `amendment`, `recorded_vote`, `analytical_interpretation` or
  `unresolved_claim`. Each claim also has a basis (`source_fact`, `calculation`, `interpretation`). A source-fact
  claim needs evidence (`missing_evidence`). An interpretation must not be classified as a fact.

## 4. Recommendations, decisions and votes

A recommendation (from administration, a committee or a board) is **not** a decision. Adopted decisions,
amendments and recorded votes need **outcome evidence**: an official decision record, minutes or a recorded vote.
Without it the outcome is `not_established`. Import rejects outcome claims that cite only agenda or report pages.

## 5. Financial contract

- Amounts are exact decimal strings (`^-?(0|[1-9][0-9]{0,17})(\.[0-9]{1,10})?$`), never floats. Every amount
  states its currency, unit, fiscal year, period, measure, sign convention, recurrence and approval status.
- Reported facts need evidence. Derived facts need a calculation (`sum` or `difference` of other facts, with
  coefficients `1`/`-1`). The Workbench recomputes these with `Decimal` and rejects arithmetic that does not
  match, units that do not match, and circular calculations.
- `approved` amounts need outcome evidence. Transfers and funding sources keep proposed and actual apart.
- Relationships `included_in`, `overlaps`, `offsets`, `transfers_to`, `supersedes` and `requires_reconciliation`
  make potential double counting and conflicting reserve balances visible, as warnings and issues.

## 6. Lifecycle and progress (only stages with real controls are implemented)

| Stage | Implemented? | Control |
| --- | --- | --- |
| `not_started` | yes | no export covers the item |
| `exported` | yes | an export package covers the item |
| `analyzed_unverified` / `partially_analyzed_unverified` | yes | an imported, schema-valid record covers the item fully or partially (`referenced` coverage does not count) |
| `evidence_reviewed` | **no** | no evidence review workflow exists |
| `approved_for_use` | **no** | approval endpoint returns HTTP 501 `not_available_fail_closed` |
| `released` | **no** | nothing is published |

Records may not claim a status: `status.events` must be empty, and AI-supplied verification or approval claims
are rejected (`check_status_claims`).

## 7. Freshness (a separate dimension, computed when read and never stored)

Most severe first: `superseded` > `stale` > `reconciliation_pending` > `update_available` >
`current_as_of_last_check` > `freshness_unknown`.

- `superseded`: a newer revision of the same record was imported.
- `stale`: a cited source version was superseded, a cited item was removed or changed in a newer agenda, or a
  cited supporting association is no longer active.
- `reconciliation_pending`: an item mapping is ambiguous.
- `update_available`: a supplementary version, a newer agenda version, new supporting evidence, an official
  outcome document, or a new release reported by a source check exists after the research.
- `current_as_of_last_check`: no change is known, **and** an operator recorded a manual source check after the
  research. Without such a check the state is `freshness_unknown`.

Source checks are manual operator records (`no_new_releases_found`, `new_releases_found`, `check_incomplete`)
with a note. Check dates in the future are refused. There is no crawler.

## 8. Import and revisions (Workbench)

- `POST /api/meetings/<id>/research/imports` (multipart `file`, `acknowledge_no_private_information=yes`). The
  upload is size-limited (`research_import_max_kb`, default 2048) and parsed strictly: duplicate keys, NaN, NUL
  bytes, nesting deeper than 32 levels and more than 250,000 nodes are refused.
- Validation runs in this order: schema, status claims, referential and provenance checks, then revision rules
  (`duplicate_import`, `revision_conflict`, `revision_sequence_error`, `unknown_previous_revision`). Errors reject
  the whole record; warnings are stored with it.
- Accepted records are written once as read-only envelopes in `research/revisions/`, with an entry in
  `research-log.jsonl`. Revisions are never edited or deleted.

## 9. Outputs

`GET .../research/revisions/<import_id>/outputs/council_office_briefing|voterhub_editorial_draft` renders
deterministic Markdown from the templates. The draft is returned to the browser and **is not saved**. Every
output is marked as an unapproved draft, carries the freshness warnings and escapes all record text.

## 10. Foundations only (not implemented)

Incremental comparison is supported by the data contract only: stable identities, version mappings, fingerprints
and source-check records. There is no crawler, no automatic release detection and no comparison engine.

## 11. Changing the standard

Changes that break compatibility need a new `schema_version` directory. Version `1.0` files are frozen once merged.
The prompt version and the schema version are checked by import.
