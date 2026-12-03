"""Effective review statuses, appendix-declaration resolution and their persistence.

Regression tests for the operator report that a confirmed supporting document still appeared as an
"external candidate" / "review: unreviewed" / "needs review", and that an appendix whose embedded
bookmark lacks its "Appendix B" prefix could not be resolved. Synthetic PDFs only.
"""
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from apps.workbench import create_app, reviews
from wb_support import HOST, WorkbenchCase, make_pdf

REPO_ROOT = Path(__file__).resolve().parents[3]


def status_agenda(path):
    """Synthetic meeting. Item 7.2 (pp. 2-6) declares "Appendix B" on p. 3; its embedded attachment
    bookmark (pp. 5-6) is titled without the "Appendix B" prefix. Item 11.8.5 (pp. 8-9) declares an
    external Appendix C supplied as AppendixC.pdf. Item 13.1 is plain."""
    toc = [[1, 'Table of Contents', 1],
           [2, 'Item 7.2 Disposal of Surplus Goods Reporting', 2], [3, 'Report', 2], [3, 'Attachments', -1],
           [4, 'Appendix A - 2025 Surplus Summary', 4],
           [4, 'Auction Details and Breakdown Report', 5],
           [2, 'Item 11.8 Heritage Matters', 7],
           [2, 'Item 11.8.5 Heritage Research', 8], [3, 'Report', 8],
           [2, 'Item 13.1 By-law', 10]]
    texts = {3: 'Appendices\nAppendix A - 2025 Surplus Summary\n'
                'Appendix B - 2025 Auction Details and Breakdown Report itemizes disposals by',
             4: 'Appendix A - 2025 Surplus Summary',
             8: 'Heritage research report\nAppendix C - Research Documents'}
    return make_pdf(path, 10, toc, texts)


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob('*')) if p.is_file()}


class StatusCase(WorkbenchCase):
    """Processes the synthetic meeting once per class; each test gets its own copy of the data root."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        builder = WorkbenchCase('run')
        builder.setUp()
        try:
            meeting = builder.create_meeting()
            files = [status_agenda(builder.root / 'Agenda.pdf'),
                     make_pdf(builder.root / 'AppendixC.pdf', 2, texts={1: 'Research documents'})]
            response = builder.upload(meeting, files, ['primary_agenda', 'supporting'])
            assert response.status_code == 200, response.get_json()
            response = builder.client.post(f'/api/meetings/{meeting}/process', headers={'X-CSRF-Token': builder.token})
            assert response.status_code == 202, response.get_json()
            assert builder.jobs.wait_idle(120)
            cls._job = response.get_json()['job']
            cls._meeting = meeting
            cls._template_tmp = tempfile.TemporaryDirectory()
            cls._template = Path(cls._template_tmp.name) / 'data'
            shutil.copytree(builder.data_root, cls._template)
        finally:
            builder.tearDown()

    @classmethod
    def tearDownClass(cls):
        cls._template_tmp.cleanup()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        shutil.rmtree(self.data_root)
        shutil.copytree(self._template, self.data_root)
        self.meeting = self._meeting
        self.run_id = self._job['run_id']
        self.meeting_dir = self.config.meetings_root / self.meeting
        self.run_dir = self.meeting_dir / 'runs' / self.run_id
        self.base = f'/api/meetings/{self.meeting}'
        self.log = self.meeting_dir / 'reviews.jsonl'

    # helpers
    def associate(self, **payload):
        body = {'run_id': self.run_id, 'item': '11.8.5', 'document': 'AppendixC.pdf', **payload}
        return self.post_json(f'{self.base}/reviews', body)

    def declaration(self, **payload):
        body = {'kind': 'appendix_declaration', 'run_id': self.run_id, 'item': '7.2', 'appendix': 'B', **payload}
        return self.post_json(f'{self.base}/reviews', body)

    def overview(self):
        return reviews.overview(self.config, self.meeting, self.run_id)

    def log_lines(self):
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()] if self.log.exists() else []


class EffectiveStatusTests(StatusCase):
    def test_fixture_reproduces_processor_findings(self):
        manifest = json.loads((self.run_dir / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual([(d['item'], d['appendix']) for d in manifest['unresolved_appendix_declarations']], [('7.2', 'B')])
        item = next(i for i in manifest['items'] if i['item'] == '11.8.5')
        self.assertEqual(item['external_candidates'], 1)
        self.assertEqual(manifest['supporting'][0]['association_status'], 'needs_review')

    def test_initial_statuses_are_unresolved(self):
        review = self.overview()
        self.assertEqual(review['candidates'][0]['attachment_status'], 'unresolved')
        self.assertEqual(review['appendix_declarations'][0]['declaration_status'], 'unresolved')
        self.assertEqual(review['counts']['outstanding'], 3)  # candidate + declaration + unassociated document
        self.assertEqual(review['items']['11.8.5']['attachment_review'], 'unresolved')
        self.assertEqual(review['items']['7.2']['attachment_review'], 'unresolved')
        self.assertEqual(review['items']['13.1']['attachment_review'], 'not_applicable')
        self.assertEqual(review['items']['13.1']['extraction_review'], 'unreviewed')
        self.assertEqual(review['items']['13.1']['research_review'], 'not_exported')

    def test_confirmed_candidate_is_not_outstanding_anywhere(self):
        before = snapshot(self.run_dir)
        response = self.associate(action='confirm', evidence_note='Report p. 8 declares Appendix C.', source_page=8)
        self.assertEqual(response.status_code, 201, response.get_json())
        data = self.client.get(self.base).get_json()
        review = data['review']
        cand = review['candidates'][0]
        self.assertEqual(cand['attachment_status'], 'confirmed')
        self.assertEqual(cand['processor_status'], 'needs_review')  # original finding retained for audit
        self.assertEqual(review['counts']['unresolved_candidates'], 0)
        self.assertEqual(review['counts']['unassociated_documents'], 0)
        self.assertEqual(review['counts']['outstanding'], 1)  # only the 7.2 Appendix B declaration remains
        summary = review['items']['11.8.5']
        self.assertEqual((summary['attachment_review'], summary['confirmed'], summary['unresolved']), ('reviewed', 1, 0))
        detail = self.client.get(f'{self.base}/runs/{self.run_id}/items/11.8.5').get_json()
        self.assertEqual(detail['review_summary']['attachment_review'], 'reviewed')
        self.assertEqual(detail['reviews'][0]['attachment_status'], 'confirmed')
        self.assertEqual(detail['metadata']['review_status'], 'unreviewed')  # processor metadata untouched
        self.assertEqual(detail['history'][0]['action'], 'confirm')
        self.assertEqual(snapshot(self.run_dir), before)

    def test_four_attachment_statuses(self):
        self.associate(action='reject', evidence_note='Different study.', source_page=8)
        self.assertEqual(self.overview()['candidates'][0]['attachment_status'], 'rejected')
        self.associate(action='associate', item='13.1', evidence_note='By-law cites it.', source_page=10)
        review = self.overview()
        manual = [m for m in review['manual_associations'] if m['item'] == '13.1']
        self.assertEqual(manual[0]['attachment_status'], 'manually_associated')
        self.assertEqual(review['items']['13.1']['attachment_review'], 'reviewed')
        self.assertEqual(review['items']['11.8.5']['rejected'], 1)
        self.associate(action='clear', item='13.1')
        self.assertEqual(self.overview()['items']['13.1']['attachment_review'], 'not_applicable')

    def test_operator_incident_log_and_legacy_entries(self):
        """A log like the operator's (confirm, clear, confirm, associate, confirm), partly written before
        entries carried `kind`/`supersedes_review_id`, resolves to confirmed."""
        sha = next(d for d in json.loads((self.meeting_dir / 'sources.json').read_text(encoding='utf-8'))['documents']
                   if d['filename'] == 'AppendixC.pdf')['sha256']
        legacy = []
        for n, (action, state) in enumerate([('confirm', 'operator_confirmed'), ('clear', 'unreviewed'),
                                             ('confirm', 'operator_confirmed')]):
            legacy.append({'schema': 'civic-records-index/workbench-review', 'schema_version': '1.0',
                           'review_id': f'review-legacy-{n}', 'recorded_at': f'2026-11-30T23:2{n}:00Z',
                           'run_id': self.run_id, 'association_key': f'11.8.5|{sha}', 'item': '11.8.5',
                           'document': {'filename': 'AppendixC.pdf', 'sha256': sha, 'source_url': None},
                           'action': action, 'state': state, 'basis': 'processor_candidate',
                           'processor_candidate': None, 'evidence_note': 'synthetic', 'source_page': 8,
                           'page_reference': 'agenda_physical_1_based', 'operator': None,
                           'publication_status': 'not_verified_not_for_publication'})
        self.log.write_text(''.join(json.dumps(e) + '\n' for e in legacy), encoding='utf-8')
        self.associate(action='associate', evidence_note='Supporting evidence.', source_page=7)
        self.associate(action='confirm', evidence_note='Supporting document.', source_page=8)
        review = self.overview()
        self.assertEqual(review['candidates'][0]['attachment_status'], 'confirmed')
        self.assertEqual(review['items']['11.8.5']['attachment_review'], 'reviewed')
        lines = self.log_lines()
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[:3], legacy)  # earlier entries never rewritten
        self.assertEqual(lines[3]['supersedes_review_id'], 'review-legacy-2')

    def test_statuses_persist_after_restart(self):
        self.associate(action='confirm', evidence_note='Report p. 8 declares Appendix C.', source_page=8)
        self.declaration(action='resolve_embedded', attachment='attachment-2', source_page=5,
                         evidence_note='Bookmark title matches declaration on p. 3.')
        restarted = create_app(self.config, allowed_hosts={HOST}, testing=True).test_client()
        data = restarted.get(self.base).get_json()
        self.assertEqual(data['review']['candidates'][0]['attachment_status'], 'confirmed')
        self.assertEqual(data['review']['appendix_declarations'][0]['declaration_status'], 'resolved_embedded')
        self.assertEqual(data['review']['counts']['outstanding'], 0)
        # The agenda tree keeps the processor's counts (audit); the effective summary is separate.
        tree = json.dumps(data['tree'])
        self.assertIn('"external_candidates": 1', tree)
        self.assertEqual(data['review']['items']['11.8.5']['unresolved'], 0)


class DeclarationTests(StatusCase):
    def test_suggestion_for_embedded_attachment_without_prefix(self):
        decl = self.overview()['appendix_declarations'][0]
        self.assertEqual(decl['processor_status'], 'unresolved_not_embedded_or_supplied')
        self.assertEqual([(h['folder'], h['basis']) for h in decl['suggestions']],
                         [('attachment-2', 'attachment_title_in_declaration')])
        self.assertFalse(self.log.exists())  # suggestions are never applied automatically

    def test_resolve_embedded_validation(self):
        cases = [({'action': 'resolve_embedded', 'attachment': 'attachment-2', 'source_page': 5}, 'evidence_required'),
                 ({'action': 'resolve_embedded', 'attachment': 'attachment-2', 'evidence_note': 'note'}, 'evidence_required'),
                 ({'action': 'resolve_embedded', 'attachment': 'attachment-9', 'evidence_note': 'note', 'source_page': 5},
                  'attachment_not_found'),
                 ({'action': 'resolve_embedded', 'attachment': '../x', 'evidence_note': 'note', 'source_page': 5},
                  'attachment_not_found'),
                 ({'action': 'dismiss'}, 'evidence_required'),
                 ({'action': 'clear'}, 'nothing_to_clear'),
                 ({'action': 'approve'}, 'invalid_action'),
                 ({'action': 'dismiss', 'appendix': 'b', 'evidence_note': 'note'}, 'invalid_appendix'),
                 ({'action': 'dismiss', 'appendix': 'Z', 'evidence_note': 'note'}, 'declaration_not_found'),
                 ({'action': 'dismiss', 'item': '11.8.5', 'evidence_note': 'note'}, 'declaration_not_found'),
                 ({'action': 'dismiss', 'item': '77.1', 'evidence_note': 'note'}, 'item_not_found'),
                 ({'action': 'resolve_supporting', 'document': 'AppendixC.pdf', 'evidence_note': 'note', 'source_page': 3},
                  'association_required'),
                 ({'action': 'resolve_supporting', 'document': 'Agenda.pdf', 'evidence_note': 'note', 'source_page': 3},
                  'invalid_document_role')]
        for payload, code in cases:
            with self.subTest(code=code, payload=payload):
                self.assertEqual(self.declaration(**payload).get_json()['error']['code'], code)
        self.assertFalse(self.log.exists())
        bad_kind = self.post_json(f'{self.base}/reviews', {'kind': 'other', 'run_id': self.run_id})
        self.assertEqual(bad_kind.get_json()['error']['code'], 'invalid_kind')

    def test_resolve_embedded_then_clear(self):
        before = snapshot(self.run_dir)
        response = self.declaration(action='resolve_embedded', attachment='attachment-2', source_page=5,
                                    evidence_note='Agenda p. 5 bookmark is the declared Appendix B report.',
                                    operator='Analyst')
        self.assertEqual(response.status_code, 201, response.get_json())
        entry = response.get_json()['decision']
        self.assertEqual((entry['kind'], entry['state']), ('appendix_declaration', 'operator_resolved_embedded'))
        self.assertEqual(entry['embedded_attachment']['folder'], 'attachment-2')
        self.assertEqual(entry['embedded_attachment']['start_page'], 5)
        self.assertEqual(entry['publication_status'], 'not_verified_not_for_publication')
        review = self.overview()
        decl = review['appendix_declarations'][0]
        self.assertEqual(decl['declaration_status'], 'resolved_embedded')
        self.assertEqual(decl['suggestions'], [])
        self.assertEqual(review['counts']['unresolved_declarations'], 0)
        self.assertEqual(review['items']['7.2']['attachment_review'], 'reviewed')
        # declaration entries never count as item/document associations
        self.assertEqual(review['counts']['manual'], 0)
        self.assertEqual(reviews.current_state(self.config, self.meeting), {})
        self.assertEqual(self.declaration(action='clear').status_code, 201)
        self.assertEqual(self.overview()['appendix_declarations'][0]['declaration_status'], 'unresolved')
        self.assertEqual([l['action'] for l in self.log_lines()], ['resolve_embedded', 'clear'])
        self.assertEqual(self.log_lines()[1]['supersedes_review_id'], entry['review_id'])
        self.assertEqual(snapshot(self.run_dir), before)

    def test_dismiss(self):
        self.assertEqual(self.declaration(action='dismiss', evidence_note='Cross-reference only.').status_code, 201)
        review = self.overview()
        self.assertEqual(review['appendix_declarations'][0]['declaration_status'], 'dismissed')
        self.assertEqual(review['items']['7.2']['dismissed_declarations'], 1)
        self.assertEqual(review['items']['7.2']['attachment_review'], 'reviewed')

    def test_resolve_with_supporting_document_in_one_step_and_lapse(self):
        response = self.associate(action='associate', item='7.2', appendix='B', source_page=3,
                                  evidence_note='Appendix B supplied separately.')
        self.assertEqual(response.status_code, 201, response.get_json())
        lines = self.log_lines()
        self.assertEqual([l.get('kind') for l in lines], ['association', 'appendix_declaration'])
        self.assertEqual(lines[1]['association_review_id'], lines[0]['review_id'])
        self.assertEqual(lines[0]['resolves_appendix'], 'B')
        decl = self.overview()['appendix_declarations'][0]
        self.assertEqual(decl['declaration_status'], 'resolved_supporting')
        # clearing the association makes the resolution lapse; nothing is rewritten
        self.associate(action='clear', item='7.2')
        decl = self.overview()['appendix_declarations'][0]
        self.assertEqual((decl['declaration_status'], decl['lapsed_reason']),
                         ('unresolved', 'supporting_association_no_longer_active'))
        self.assertEqual(len(self.log_lines()), 3)

    def test_appendix_link_validated_before_anything_is_written(self):
        for payload, code in [({'action': 'reject', 'appendix': 'B'}, 'invalid_appendix'),
                              ({'action': 'associate', 'appendix': 'Q', 'evidence_note': 'note', 'source_page': 3},
                               'declaration_not_found')]:
            with self.subTest(code=code):
                self.assertEqual(self.associate(item='7.2', **payload).get_json()['error']['code'], code)
        self.assertFalse(self.log.exists())

    def test_suggest_embedded_rules(self):
        decl = {'declaration': 'Appendix B - 2025 Auction Details and Breakdown Report itemizes disposals'}
        atts = [{'folder': 'attachment-1', 'title': '2025 Surplus Summary', 'start_page': 4, 'end_page': 4},
                {'folder': 'attachment-2', 'title': 'Auction Details and Breakdown Report', 'start_page': 5, 'end_page': 6},
                {'folder': 'attachment-3', 'title': 'Report', 'start_page': 7, 'end_page': 7},
                {'folder': 'attachment-4', 'title': 'Breakdown Details Auction', 'start_page': 8, 'end_page': 8}]
        hints = reviews.suggest_embedded(decl, atts)
        self.assertEqual([(h['folder'], h['basis']) for h in hints],
                         [('attachment-2', 'attachment_title_in_declaration'),
                          ('attachment-4', 'attachment_title_word_overlap')])
        self.assertEqual(reviews.suggest_embedded({'declaration': 'Appendix B - Map'}, atts), [])


class ExportStatusTests(StatusCase):
    def test_confirmed_supporting_document_exported_with_review_dimensions(self):
        self.associate(action='confirm', evidence_note='Report p. 8 declares Appendix C.', source_page=8)
        self.declaration(action='resolve_embedded', attachment='attachment-2', source_page=5,
                         evidence_note='Bookmark title matches declaration.')
        response = self.post_json(f'{self.base}/exports', {'run_id': self.run_id, 'items': ['11.8', '7.2'],
                                                           'include_descendants': True})
        self.assertEqual(response.status_code, 201, response.get_json())
        result = response.get_json()['export']
        self.assertEqual(result['supporting_documents'], 1)
        folder = Path(result['path'])
        self.assertTrue((folder / 'supporting' / 'AppendixC.pdf').is_file())
        index = json.loads((folder / 'research-index.json').read_text(encoding='utf-8'))
        self.assertEqual(index['schema_version'], '1.1')
        support = index['supporting_documents'][0]
        self.assertEqual([(a['item'], a['attachment_status']) for a in support['associations']], [('11.8.5', 'confirmed')])
        items = {i['item']: i for i in index['items']}
        self.assertEqual(items['11.8.5']['review'], {'extraction': 'unreviewed', 'attachment': 'reviewed',
                                                     'research': 'local_research_package_unverified'})
        self.assertNotIn('review_status', items['11.8.5'])
        self.assertEqual(items['11.8.5']['unconfirmed_external_candidates'], [])
        audit = items['11.8.5']['processor_findings_audit']
        self.assertEqual(audit['external_candidates'][0]['status'], 'needs_review')
        decl = items['7.2']['appendix_declarations'][0]
        self.assertEqual((decl['appendix'], decl['status']), ('B', 'resolved_embedded'))
        self.assertEqual(decl['resolution']['embedded_attachment']['folder'], 'attachment-2')
        self.assertEqual(items['7.2']['processor_findings_audit']['unresolved_appendix_declarations'][0]['appendix'], 'B')
        self.assertEqual(self.overview()['items']['11.8.5']['research_review'], 'exported_unverified')

    def test_unresolved_candidate_marked_in_export(self):
        result = self.post_json(f'{self.base}/exports', {'run_id': self.run_id, 'items': ['11.8.5']}).get_json()['export']
        index = json.loads((Path(result['path']) / 'research-index.json').read_text(encoding='utf-8'))
        cand = index['items'][0]['unconfirmed_external_candidates'][0]
        self.assertEqual((cand['attachment_status'], cand['included']), ('unresolved', False))
        self.assertEqual(index['items'][0]['review']['attachment'], 'unresolved')
        self.assertEqual(index['supporting_documents'], [])


class StatusFrontendContractTests(unittest.TestCase):
    """Static checks: the UI shows effective statuses and keeps processor findings in audit sections."""

    @classmethod
    def setUpClass(cls):
        base = REPO_ROOT / 'apps' / 'workbench'
        cls.js = (base / 'static' / 'meeting.js').read_text(encoding='utf-8')
        cls.html = (base / 'templates' / 'meeting.html').read_text(encoding='utf-8')

    def test_no_processor_status_presented_as_current(self):
        self.assertNotIn('external candidate`, \'needs_review\'', self.js)
        self.assertNotIn("chip(`review: ${human(meta.review_status)}`", self.js)
        self.assertNotIn("chip(human(d.association_status), 'needs_review')", self.js)
        self.assertNotIn('(processor view)', self.js)
        self.assertIn('rc.outstanding', self.js)

    def test_status_vocabulary_and_review_dimensions(self):
        for needle in ("manually_associated: 'manually associated'", "unresolved: 'unresolved'",
                       "confirmed: 'confirmed'", "rejected: 'rejected'", "'attachments: '",
                       '`extraction: ', "'research: '"):
            self.assertIn(needle, self.js)

    def test_audit_sections_and_declaration_controls(self):
        for needle in ('Original processor findings and review history (audit)', 'Original processor findings (audit)',
                       'Resolve with embedded attachment…', 'Resolve with supporting document…',
                       "kind = 'appendix_declaration'"):
            self.assertIn(needle, self.js)
        for needle in ('id="declaration-dialog"', 'id="declaration-attachment"', 'name="appendix" id="review-appendix"'):
            self.assertIn(needle, self.html)


if __name__ == '__main__':
    unittest.main()
