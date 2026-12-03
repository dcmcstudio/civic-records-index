"""Deterministic Markdown drafts from a stored research revision.

Two separate output types are rendered from the canonical templates in
standards/research-record/1.0/templates/:

- council_office_briefing  — meeting preparation draft for authorized Council Office use;
- voterhub_editorial_draft — public-information editorial draft for VoterHub.

Both are drafts: they carry the revision's lifecycle (always analyzed, unverified in this version),
its derived freshness and every provenance warning, and they are returned to the operator only —
never saved, sent or published. The same stored revision and local state always produce the same
text. Untrusted research and source text is escaped so it cannot inject HTML, links or Markdown
structure.
"""
from __future__ import annotations

import re

from apps.workbench import research
from apps.workbench.storage import WorkbenchError

TEMPLATES = research.STANDARD_DIR / 'templates'
KINDS = {'council_office_briefing': 'council-office-briefing.md',
         'voterhub_editorial_draft': 'voterhub-editorial-draft.md'}
PLACEHOLDER = re.compile(r'\{\{([a-z_]+)\}\}')
NONE = '_None recorded in this research revision._'


def md(text, limit=1500):
    """Untrusted text as one inert Markdown line: HTML, links, code spans, tables and headings are
    neutralised."""
    value = ' '.join(str(text if text is not None else '').split())
    if len(value) > limit:
        value = value[:limit - 1] + '…'
    value = value.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    for ch in '\\`*_[]()#|!':
        value = value.replace(ch, '\\' + ch)
    return value


def link(url):
    """A registered official URL as an autolink (registered URLs are http(s) without spaces)."""
    return f'<{url}>' if not any(c in url for c in '<>"\'`') else md(url, 2000)


def label(value):
    return str(value or '').replace('_', ' ')


def _bullets(lines):
    return '\n'.join(f'- {line}' for line in lines) if lines else NONE


class _Builder:
    def __init__(self, data):
        self.d = data
        self.r = data['record']
        self.evidence = {e['evidence_id']: e for e in self.r.get('evidence') or []}
        self.versions = {v['document_version_id']: v for v in data['source_versions']}
        self.record_versions = {v['document_version_id']: (doc, v) for doc in self.r.get('source_documents') or []
                                for v in doc.get('versions') or []}
        self.items = {i['item_key']: i['displayed_number'] for i in data['resolved']['items']}
        self.recs = {x['recommendation_id']: x for x in self.r.get('recommendations') or []}

    def cite(self, ids):
        return f' (evidence: {", ".join(md(i, 80) for i in ids)})' if ids else ''

    def items_of(self, keys):
        numbers = [self.items.get(k, k) for k in keys or []]
        return f'[item {", ".join(md(n, 40) for n in numbers)}] ' if numbers else ''

    def meeting_line(self):
        m = self.d['meeting']
        return md(f'{m.get("municipality")} — {m.get("meeting_body")} — {m.get("meeting_date")} — {m.get("title")}', 300)

    def status_line(self):
        s = self.d['summary']
        return (f'Lifecycle: {label(s["lifecycle_stage"])} (not evidence-reviewed; not approved for any use). '
                f'Freshness: {label(s["freshness"])}.')

    def warnings(self):
        s = self.d['summary']
        lines = ['Research lifecycle: analyzed — unverified. The content was produced outside the Workbench '
                 '(producer: ' + md(label(s['producer'].get('kind')), 40) + '). No evidence has been verified and no '
                 'downstream use is approved; approval controls are not available in this version.',
                 f'Research freshness: **{label(s["freshness"])}**.']
        for reason in s['freshness_reasons']:
            lines.append(f'Freshness — {label(reason["status"])}: {md(reason["message"], 400)}')
        last = s.get('last_successful_source_check')
        lines.append('Last successful manual source check: '
                     + (f'{last["checked_at"]} ({label(last["result"])}; manual, not automated portal monitoring)'
                        if last else 'none recorded.'))
        for flag in self.d['validation']['flags']:
            lines.append(f'Analysis flag — {label(flag["code"])}: {md(flag["message"], 400)} '
                         f'({", ".join(md(i, 60) for i in flag["ids"])})')
        codes = {}
        for warning in self.d['validation']['warnings']:
            codes[warning['code']] = codes.get(warning['code'], 0) + 1
        for code in sorted(codes):
            lines.append(f'Import warning — {label(code)} (×{codes[code]})')
        return _bullets(lines)

    def summaries(self):
        ordered = sorted(self.r.get('summaries') or [], key=lambda x: (x.get('scope') != 'record',))
        return _bullets([self.items_of(x.get('item_keys')) + md(x['text']) for x in ordered])

    def recommendations(self):
        lines = []
        for rec in self.r.get('recommendations') or []:
            outcome = self.outcome_for(rec['recommendation_id'])
            lines.append(f'{self.items_of(rec.get("item_keys"))}**{label(rec["classification"])}** '
                         f'({label(rec["source_body"])}): {md(rec["text"])}{self.cite(rec.get("evidence_ids"))} — '
                         f'Outcome: {outcome}')
        return _bullets(lines)

    def outcome_for(self, rec_id):
        matches = [o for o in self.r.get('outcomes') or [] if o.get('recommendation_id') == rec_id]
        if not matches:
            return 'adoption not established by these sources.'
        return '; '.join((f'adoption not established by these sources ({md(o["description"], 400)})'
                          if o['classification'] == 'not_established' else
                          f'{label(o["classification"])}: {md(o["description"], 400)}')
                         + self.cite(o.get('evidence_ids')) for o in matches)

    def financial_table(self, reported_only=False):
        facts = [f for f in self.r.get('financial_facts') or [] if not reported_only or f['derivation'] == 'reported']
        if not facts:
            return NONE
        rows = ['| Fact | Amount | Fiscal year / period | Measure | Fund / reserve | Basis | Status | Evidence |',
                '|---|---|---|---|---|---|---|---|']
        for f in facts:
            status = label(f['approval_status'])
            if f.get('transfer_state') not in (None, 'not_applicable'):
                status += f'; transfer {label(f["transfer_state"])}'
            if f.get('funding_state') not in (None, 'not_applicable'):
                status += f'; {label(f["funding_state"])}'
            basis = label(f['derivation'])
            if f.get('calculation'):
                basis += ': ' + md(f['calculation']['description'], 200)
            rows.append(' | '.join(['', md(f['label'], 200),
                                    f'{md(f["amount"], 40)} {f["currency"]} ({label(f["unit"])}, '
                                    f'{label(f["sign_convention"])})',
                                    md(' / '.join(x for x in (f.get('fiscal_year'), f.get('reporting_period')) if x)
                                       or 'not stated', 80),
                                    f'{label(f["measure"])}, {label(f["recurrence"])}',
                                    md(f.get('fund_or_reserve') or '—', 120), basis, status,
                                    ', '.join(md(e, 60) for e in f.get('evidence_ids') or []) or '—', '']).strip())
        return '\n'.join(rows)

    def observations(self, categories, evidence_required=False):
        lines = []
        for o in self.r.get('observations') or []:
            if o.get('category', 'other') not in categories:
                continue
            if evidence_required and not o.get('evidence_ids'):
                continue
            lines.append(f'{self.items_of(o.get("item_keys"))}_Interpretation:_ {md(o["text"])}'
                         f'{self.cite(o.get("evidence_ids"))}')
        return _bullets(lines)

    def related(self):
        lines = []
        for rel in self.r.get('relationships') or []:
            if rel['type'] in ('references', 'related_to', 'depends_on', 'same_subject', 'amends', 'supersedes'):
                lines.append(f'{label(rel["type"])}: {md(rel["from"]["kind"], 30)} {md(rel["from"]["id"], 80)} → '
                             f'{md(rel["to"]["kind"], 30)} {md(rel["to"]["id"], 80)}'
                             + (f' — {md(rel.get("note"), 400)}' if rel.get('note') else '')
                             + self.cite(rel.get('evidence_ids')))
        for dep in self.r.get('dependencies') or []:
            lines.append(f'depends on {label(dep["on"]["kind"])} {md(dep["on"]["id"], 80)}: {md(dep["reason"], 400)}')
        return _bullets(lines)

    def risks(self):
        lines = [f'{label(i["type"])}: {md(i["description"])}{self.cite(i.get("evidence_ids"))}'
                 for i in self.r.get('issues') or []]
        lines += [f'Uncertainty ({md(c["claim_id"], 60)}): {md(c["uncertainty"])}'
                  for c in self.r.get('claims') or [] if c.get('uncertainty')]
        lines += [f'Unresolved claim ({md(c["claim_id"], 60)}): {md(c["statement"])}'
                  for c in self.r.get('claims') or [] if c['classification'] == 'unresolved_claim']
        return _bullets(lines)

    def questions(self):
        return _bullets([f'{self.items_of(q.get("item_keys"))}{md(q["text"])}{self.cite(q.get("evidence_ids"))}'
                         for q in self.r.get('questions') or []])

    def sources(self, official_only=False):
        lines = []
        for ev in self.r.get('evidence') or []:
            doc, version = self.record_versions.get(ev['document_version_id'], ({}, {}))
            local = self.versions.get(ev['document_version_id'], {})
            if ev['evidence_type'] == 'external_unregistered':
                if official_only:
                    continue
                lines.append(f'{md(ev["evidence_id"], 60)}: UNREGISTERED EXTERNAL SOURCE (unverified, not fetched) — '
                             f'{md(ev["description"], 400)}')
                continue
            pages = f'p. {ev["start_page"]}' if ev['start_page'] == ev['end_page'] else \
                f'pp. {ev["start_page"]}–{ev["end_page"]}'
            url = local.get('source_url')
            lines.append(f'{md(ev["evidence_id"], 60)}: {md(local.get("filename") or version.get("filename"), 120)} '
                         f'({md(ev["document_version_id"], 40)}, SHA-256 {ev["sha256"][:12]}…, '
                         f'{label(local.get("research_role"))}, {label(local.get("supersession_status"))}), '
                         f'physical {pages}'
                         + (f', item {md(self.items.get(ev.get("item_key"), ev.get("item_key")), 40)}'
                            if ev.get('item_key') else '')
                         + f', export {md(ev.get("export_id"), 60)} — '
                         + (f'official URL: {link(url)}' if url else 'official URL unknown (provenance warning)'))
        return _bullets(lines)

    def document_versions(self):
        return _bullets([f'{md(v["filename"], 120)} — {label(v["research_role"])} — {v["document_version_id"]} — '
                         f'{label(v["supersession_status"])}'
                         + (f' (superseded by {", ".join(v["superseded_by"])})' if v['superseded_by'] else '')
                         + (f' — {link(v["source_url"])}' if v['source_url'] else ' — official URL unknown')
                         for v in self.d['source_versions']])

    def recs_vs_outcomes(self):
        lines = []
        for rec in self.r.get('recommendations') or []:
            lines.append(f'{self.items_of(rec.get("item_keys"))}Recommended ({label(rec["source_body"])}): '
                         f'{md(rec["text"], 600)} — **Outcome:** {self.outcome_for(rec["recommendation_id"])}')
        for o in self.r.get('outcomes') or []:
            if not o.get('recommendation_id'):
                lines.append(f'{self.items_of(o.get("item_keys"))}Outcome — {label(o["classification"])}: '
                             f'{md(o["description"], 600)}{self.cite(o.get("evidence_ids"))}')
        return _bullets(lines)


PUBLICATION_REQUIREMENTS = _bullets([
    'Status: NOT APPROVED. This draft must not be published as-is.',
    'Every figure and statement must be checked by a person against the cited physical pages of the cited source '
    'versions (evidence review).',
    'Recommendations are not decisions: adopted outcomes must be confirmed from minutes or an official decision record.',
    'Freshness must be re-checked against the official municipal source immediately before publication.',
    'Editorial approval for VoterHub is required. Approval controls are not available in this Workbench version and '
    'fail closed: no research record can be marked approved or released here.',
    'Only approved public information may be used; no Council Office or constituent information.',
])


def render(config, meeting_id, import_id, kind):
    if kind not in KINDS:
        raise WorkbenchError('invalid_output_kind', 'Output must be council_office_briefing or voterhub_editorial_draft', 400)
    data = research.outputs_state(config, meeting_id, import_id)
    b = _Builder(data)
    common = {'meeting_line': b.meeting_line(), 'record_id': md(data['summary']['record_id'], 80),
              'revision_id': md(data['summary']['revision_id'], 80), 'status_line': b.status_line(),
              'warnings': b.warnings()}
    if kind == 'council_office_briefing':
        values = {**common, 'executive_summary': b.summaries(), 'recommendations': b.recommendations(),
                  'financial_implications': b.financial_table(),
                  'operational_implications': b.observations({'operational'}),
                  'historical_context': b.observations({'historical'}, evidence_required=True),
                  'related_reports': b.related(), 'risks_and_uncertainties': b.risks(),
                  'questions': b.questions(), 'source_references': b.sources()}
    else:
        values = {**common, 'publication_requirements': PUBLICATION_REQUIREMENTS, 'plain_summary': b.summaries(),
                  'public_implications': b.observations({'financial', 'operational', 'policy', 'other'}),
                  'key_financial_figures': b.financial_table(reported_only=True),
                  'recommendations_vs_outcomes': b.recs_vs_outcomes(), 'document_versions': b.document_versions(),
                  'source_references': b.sources(official_only=True)}
    template = (TEMPLATES / KINDS[kind]).read_text(encoding='utf-8')
    missing = set(PLACEHOLDER.findall(template)) - set(values)
    if missing:
        raise WorkbenchError('template_error', f'Template placeholders without values: {sorted(missing)}', 500)
    text = PLACEHOLDER.sub(lambda m: values[m.group(1)], template)
    return {'kind': kind, 'import_id': import_id, 'draft': True, 'approved': False, 'markdown': text,
            'freshness': data['summary']['freshness'], 'lifecycle_stage': data['summary']['lifecycle_stage']}
