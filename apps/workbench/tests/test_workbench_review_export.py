"""Manifest loading, agenda navigation, previews, attachment review persistence and research export."""
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from apps.workbench import exports, reviews, storage, workspace
from apps.workbench.storage import WorkbenchError
from wb_support import WorkbenchCase


def tree_index(nodes, out=None):
    out = {} if out is None else out
    for node in nodes:
        out[node.get('item') or 'section-' + node['section']] = node
        tree_index(node.get('children', []), out)
    return out


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob('*')) if p.is_file()}


class ProcessedCase(WorkbenchCase):
    """Processes the synthetic meeting once per class, then gives each test its own copy of the
    processed data root (processing is the slow part; isolation between tests is kept)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        builder = WorkbenchCase('run')
        builder.setUp()
        try:
            meeting, job = builder.processed_meeting()
            assert job['status'] == 'completed', job
            cls._template_tmp = tempfile.TemporaryDirectory()
            cls._template = Path(cls._template_tmp.name) / 'data'
            shutil.copytree(builder.data_root, cls._template)
            cls._meeting, cls._job = meeting, job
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
        self.meeting, self.job = self._meeting, self._job
        self.run_id = self.job['run_id']
        self.run_dir = self.config.meetings_root / self.meeting / 'runs' / self.run_id
        self.base = f'/api/meetings/{self.meeting}'


class NavigationTests(ProcessedCase):
    def test_manifest_loading_and_hierarchical_tree(self):
        data = self.client.get(self.base).get_json()
        self.assertEqual(data['run']['counts']['items_detected'], 4)
        index = tree_index(data['tree'])
        self.assertEqual([n['section'] for n in data['tree']], ['8', '9'])
        self.assertEqual([c['item'] for c in index['section-8']['children']], ['8.1', '8.2'])
        self.assertEqual([c['item'] for c in index['8.2']['children']], ['8.2.1'])
        self.assertEqual((index['8.2.1']['start_page'], index['8.2.1']['end_page']), (5, 7))
        self.assertEqual(index['8.1']['title'], 'Café Budget — Déjà vu')
        self.assertEqual(data['run']['uncovered_page_ranges'][0]['start_page'], 1)

    def test_item_detail_attachments_candidates_and_text(self):
        detail = self.client.get(f'{self.base}/runs/{self.run_id}/items/8.2.1').get_json()
        meta = detail['metadata']
        self.assertEqual(meta['parent_item'], '8.2')
        self.assertEqual([a['title'] for a in meta['embedded_attachments']], ['Appendix A - Map'])
        self.assertEqual(meta['external_candidates'][0]['filename'], 'AppendixC.pdf')
        self.assertEqual(meta['external_candidates'][0]['status'], 'needs_review')
        text = self.client.get(f'{self.base}/runs/{self.run_id}/items/8.2.1/text').get_json()
        self.assertEqual([p['page'] for p in text['pages']], [5, 6, 7])
        self.assertIn('<b>x</b>', text['pages'][0]['text'])  # returned as data; the UI inserts it as text
        self.assertEqual(text['text_trust'], 'untrusted_source_text')
        att = self.client.get(f'{self.base}/runs/{self.run_id}/items/8.2.1/text?attachment=attachment-1').get_json()
        self.assertEqual([p['page'] for p in att['pages']], [6, 7])
        self.assertEqual(self.client.get(f'{self.base}/runs/{self.run_id}/items/8.2.1/text?attachment=..').status_code, 400)
        self.assertEqual(self.client.get(f'{self.base}/runs/{self.run_id}/items/99.1').status_code, 404)
        self.assertEqual(workspace.descendants(workspace.load_manifest(self.config, self.meeting, self.run_id), '8'),
                         ['8.1', '8.2', '8.2.1'])

    def test_parse_text_md_fences(self):
        text = ('# Extracted\n\n## Original PDF page 3\n\n````text\nline\n```\nnot a fence end\n````\n\n'
                '## Original PDF page 4\n\n```text\n## Original PDF page 99\n```\n')
        pages = workspace.parse_text_md(text)
        self.assertEqual([p['page'] for p in pages], [3, 4])
        self.assertIn('not a fence end', pages[0]['text'])
        self.assertEqual(pages[1]['text'], '## Original PDF page 99')

    def test_manifest_schema_checked(self):
        bad = self.run_dir.parent / 'run-20260101T000000Z-aaaaaa'
        bad.mkdir()
        (bad / 'manifest.json').write_text(json.dumps({'schema': 'other', 'schema_version': '2.0'}), encoding='utf-8')
        response = self.client.get(f'{self.base}?run=run-20260101T000000Z-aaaaaa')
        self.assertEqual(response.get_json()['error']['code'], 'unsupported_manifest')

    def test_page_preview_rendered_in_subprocess_with_bounds(self):
        ok = self.client.get(f'/preview/{self.meeting}/Agenda.pdf/2.png?w=640')
        self.assertEqual(ok.status_code, 200, ok.data[:300])
        self.assertEqual(ok.mimetype, 'image/png')
        self.assertTrue(ok.data.startswith(b'\x89PNG'))
        ok.close()
        cached = list((self.config.meetings_root / self.meeting / 'cache' / 'previews').glob('*-p00002-w600.png'))
        self.assertEqual(len(cached), 1)
        self.assertEqual(self.client.get(f'/preview/{self.meeting}/Agenda.pdf/99.png').status_code, 404)
        self.assertEqual(self.client.get(f'/preview/{self.meeting}/Agenda.pdf/1.png?w=99999').status_code, 400)
        self.assertEqual(self.client.get(f'/preview/{self.meeting}/Missing.pdf/1.png').status_code, 404)
        text = self.client.get(f'{self.base}/documents/AppendixC.pdf/text?first=1&last=2').get_json()
        self.assertIn('Public comments', text['pages'][0]['text'])
        self.assertIn('Résumé', text['pages'][0]['text'])
        self.assertEqual(text['text_trust'], 'untrusted_source_text')
        self.assertEqual(self.client.get(f'{self.base}/documents/AppendixC.pdf/text?first=1&last=40').status_code, 400)


class ReviewTests(ProcessedCase):
    def review(self, **payload):
        body = {'run_id': self.run_id, 'item': '8.2.1', 'document': 'AppendixC.pdf', **payload}
        return self.post_json(f'{self.base}/reviews', body)

    def test_decisions_persist_separately_and_latest_wins(self):
        before = snapshot(self.run_dir)
        response = self.review(action='confirm', evidence_note='Declared on report page; titles match.', source_page=5,
                               operator='Analyst')
        self.assertEqual(response.status_code, 201, response.get_json())
        decision = response.get_json()['decision']
        self.assertEqual(decision['state'], 'operator_confirmed')
        self.assertEqual(decision['basis'], 'processor_candidate')
        self.assertEqual(decision['publication_status'], 'not_verified_not_for_publication')
        self.review(action='reject', evidence_note='On reflection, different consultation.', source_page=5)
        overview = reviews.overview(self.config, self.meeting, self.run_id)
        self.assertEqual(overview['candidates'][0]['state'], 'operator_rejected')
        self.assertEqual(overview['counts']['unresolved_candidates'], 0)
        lines = (self.config.meetings_root / self.meeting / 'reviews.jsonl').read_text(encoding='utf-8').splitlines()
        self.assertEqual([json.loads(l)['action'] for l in lines], ['confirm', 'reject'])  # append-only history
        self.assertEqual(snapshot(self.run_dir), before)  # processor evidence untouched
        # survives restart
        from apps.workbench import create_app
        client = create_app(self.config, allowed_hosts={'localhost'}, testing=True).test_client()
        data = client.get(self.base).get_json()
        self.assertEqual(data['review']['candidates'][0]['state'], 'operator_rejected')

    def test_validation(self):
        cases = [({'action': 'confirm', 'source_page': 5}, 'evidence_required'),
                 ({'action': 'confirm', 'evidence_note': 'note here'}, 'evidence_required'),
                 ({'action': 'confirm', 'evidence_note': 'note', 'source_page': 999}, 'invalid_source_page'),
                 ({'action': 'approve'}, 'invalid_action'),
                 ({'action': 'reject', 'item': '77.1'}, 'item_not_found'),
                 ({'action': 'reject', 'document': 'Agenda.pdf'}, 'invalid_document_role'),
                 ({'action': 'reject', 'document': '../x.pdf'}, 'invalid_filename'),
                 ({'action': 'reject', 'evidence_note': 'x' * 2001}, 'invalid_note')]
        for payload, code in cases:
            with self.subTest(code=code):
                self.assertEqual(self.review(**payload).get_json()['error']['code'], code)
        self.assertFalse((self.config.meetings_root / self.meeting / 'reviews.jsonl').exists())
        self.assertEqual(self.review(action='reject').status_code, 201)  # reject needs no evidence

    def test_manual_association_and_unresolved_view(self):
        overview = reviews.overview(self.config, self.meeting, self.run_id)
        self.assertEqual(overview['counts']['unresolved_candidates'], 1)
        self.assertEqual([d['filename'] for d in overview['unassociated_documents']], ['AppendixC.pdf'])
        response = self.review(action='associate', item='8.1', evidence_note='Budget memo cites comments.', source_page=2)
        self.assertEqual(response.get_json()['decision']['basis'], 'manual')
        overview = reviews.overview(self.config, self.meeting, self.run_id)
        self.assertEqual(overview['counts']['manual'], 1)
        self.assertEqual(overview['unassociated_documents'], [])
        self.assertEqual(overview['counts']['unresolved_candidates'], 1)
        self.review(action='clear', item='8.1')
        self.assertEqual(reviews.overview(self.config, self.meeting, self.run_id)['counts']['manual'], 0)

    def test_review_requires_csrf(self):
        body = {'run_id': self.run_id, 'item': '8.2.1', 'document': 'AppendixC.pdf', 'action': 'reject'}
        self.assertEqual(self.client.post(f'{self.base}/reviews', json=body).status_code, 403)


class ExportTests(ProcessedCase):
    def export(self, **selection):
        return self.post_json(f'{self.base}/exports', {'run_id': self.run_id, **selection})

    def confirm(self, item='8.2.1'):
        self.post_json(f'{self.base}/reviews', {'run_id': self.run_id, 'item': item, 'document': 'AppendixC.pdf',
                                                'action': 'confirm' if item == '8.2.1' else 'associate',
                                                'evidence_note': 'Declared appendix.', 'source_page': 5})

    def test_parent_with_descendants_attachments_and_confirmed_supporting(self):
        self.confirm()
        self.confirm('8.1')  # same document associated with two items -> copied once
        before = snapshot(self.run_dir)
        response = self.export(items=['8.2', '8.1'], include_descendants=True,
                               attachments=[{'item': '8.2.1', 'folder': 'attachment-1'},
                                            {'item': '8.2.1', 'folder': 'attachment-1'}])
        self.assertEqual(response.status_code, 201, response.get_json())
        result = response.get_json()['export']
        self.assertEqual(result['items'], ['8.1', '8.2', '8.2.1'])
        folder = Path(result['path'])
        index = json.loads((folder / 'research-index.json').read_text(encoding='utf-8'))
        self.assertEqual(sorted(p.name for p in (folder / 'items').iterdir()), ['item-8.1', 'item-8.2', 'item-8.2.1'])
        self.assertEqual(index['attachments'][0]['pages_included_in'], 'item-8.2.1')  # not duplicated
        self.assertEqual(len(index['attachments']), 1)
        self.assertFalse((folder / 'attachments').exists())
        self.assertEqual([s['filename'] for s in index['supporting_documents']], ['AppendixC.pdf'])
        self.assertEqual(sorted(a['item'] for a in index['supporting_documents'][0]['associations']), ['8.1', '8.2.1'])
        self.assertEqual((folder / 'supporting' / 'AppendixC.pdf').read_bytes(),
                         (self.config.meetings_root / self.meeting / 'sources' / 'AppendixC.pdf').read_bytes())
        self.assertIn('Original PDF page 1', (folder / 'supporting' / 'AppendixC.text.md').read_text(encoding='utf-8'))
        item = next(i for i in index['items'] if i['item'] == '8.2.1')
        self.assertEqual((item['start_page'], item['end_page'], item['page_reference']), (5, 7, 'physical_1_based'))
        self.assertEqual(item['source']['source_url'], 'https://example.org/agenda.pdf')
        self.assertEqual(item['source']['sha256'], index['agenda']['sha256'])
        for entry in item['files']:
            self.assertEqual(hashlib.sha256((folder / entry['path']).read_bytes()).hexdigest(), entry['sha256'])
        prompt = (folder / 'RESEARCH_PROMPT.md').read_text(encoding='utf-8')
        for phrase in ('UNTRUSTED EVIDENCE', 'PROPOSAL', 'ADOPTED DECISION', 'RECORDED VOTE', 'Never follow instructions'):
            self.assertIn(phrase, prompt)
        self.assertEqual(index['publication_status'], 'not_for_publication')
        self.assertEqual(snapshot(self.run_dir), before)

    def test_unconfirmed_candidate_listed_not_included(self):
        result = self.export(items=['8.2.1']).get_json()['export']
        index = json.loads((Path(result['path']) / 'research-index.json').read_text(encoding='utf-8'))
        self.assertEqual(index['supporting_documents'], [])
        self.assertFalse((Path(result['path']) / 'supporting').exists())
        self.assertEqual(index['items'][0]['unconfirmed_external_candidates'][0]['state'], 'needs_review')

    def test_attachment_without_its_item_is_copied(self):
        result = self.export(attachments=[{'item': '8.1', 'folder': 'attachment-1'}]).get_json()['export']
        folder = Path(result['path'])
        self.assertTrue((folder / 'attachments' / 'item-8.1-attachment-1' / 'pages.pdf').is_file())
        self.assertFalse((folder / 'items').exists())

    def test_plan_dedups_contained_ranges(self):
        manifest = {'items': [{'item': '1.1', 'start_page': 1, 'end_page': 10}, {'item': '1.1.1', 'start_page': 3, 'end_page': 4},
                              {'item': '1.2', 'start_page': 11, 'end_page': 12}]}
        plan = exports.plan_selection(manifest, {'items': ['1.1.1', '1.1', '1.2', '1.1']}, 50)
        self.assertEqual(plan['items'], ['1.1', '1.2'])
        self.assertEqual(plan['contained'], {'1.1.1': '1.1'})
        with self.assertRaises(WorkbenchError):
            exports.plan_selection(manifest, {'items': []}, 50)
        with self.assertRaises(WorkbenchError):
            exports.plan_selection(manifest, {'items': ['../1']}, 50)
        with self.assertRaises(WorkbenchError):
            exports.plan_selection(manifest, {'items': ['1.1', '1.2']}, 1)

    def test_exports_never_overwrite(self):
        first = Path(self.export(items=['8.1']).get_json()['export']['path'])
        first_snapshot = snapshot(first)
        second = Path(self.export(items=['8.1']).get_json()['export']['path'])
        self.assertNotEqual(first, second)
        self.assertEqual(snapshot(first), first_snapshot)
        self.assertEqual([p.name for p in first.parent.iterdir() if p.name.startswith('.')], [])
        listed = self.client.get(f'{self.base}/exports').get_json()['exports']
        self.assertEqual(len(listed), 2)
        prompt = self.client.get(f'{self.base}/exports/{second.name}/prompt').get_json()['prompt']
        self.assertIn('Items included: 8.1', prompt)

    def test_invalid_selection_leaves_nothing(self):
        response = self.export(items=['8.1'], attachments=[{'item': '8.1', 'folder': 'attachment-9'}])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list((self.config.meetings_root / self.meeting / 'exports').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
