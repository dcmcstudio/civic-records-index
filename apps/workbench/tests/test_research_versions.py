"""Document versioning, stable item identity and research freshness (synthetic data only)."""
from __future__ import annotations

import copy
import hashlib
import re
import unittest
from pathlib import Path
from unittest import mock

from research_support import AGENDA_URL, ResearchCase, build_record

from apps.workbench import identity, research, versions

REPO = Path(__file__).resolve().parents[3]


def statuses(version):
    return {i['number']: i['mapping_status'] for i in version['items']}


class MapVersionsTests(unittest.TestCase):
    """The mapping is a pure function of two agenda versions."""

    PREVIOUS = [
        {'key': 'aik-a', 'number': '1.1', 'title': 'Budget', 'parent_item': None, 'fingerprint': 'f-budget'},
        {'key': 'aik-b', 'number': '1.2', 'title': 'Roads', 'parent_item': None, 'fingerprint': 'f-roads'},
        {'key': 'aik-c', 'number': '1.3', 'title': 'Parks', 'parent_item': None, 'fingerprint': 'f-parks'},
        {'key': 'aik-d', 'number': '1.4', 'title': 'Fleet', 'parent_item': None, 'fingerprint': 'f-fleet'},
        {'key': 'aik-e', 'number': '1.5', 'title': 'Water', 'parent_item': None, 'fingerprint': 'f-water'},
        {'key': 'aik-f', 'number': '1.6', 'title': 'Library', 'parent_item': None, 'fingerprint': 'f-library'},
        {'key': 'aik-g', 'number': '1.7', 'title': 'Signs', 'parent_item': None, 'fingerprint': 'f-signs'},
    ]
    CURRENT = [
        {'number': '1.1', 'title': 'Budget', 'parent_item': None, 'fingerprint': 'f-budget'},        # unchanged
        {'number': '1.2', 'title': 'Roads', 'parent_item': None, 'fingerprint': 'f-roads-v2'},     # modified
        {'number': '1.9', 'title': 'Parks', 'parent_item': None, 'fingerprint': 'f-parks'},        # renumbered
        {'number': '2.1', 'title': 'Water', 'parent_item': None, 'fingerprint': 'f-water'},        # reorganized
        {'number': '1.4', 'title': 'Transit', 'parent_item': None, 'fingerprint': 'f-transit'},    # ambiguous
        {'number': '3.1', 'title': 'Reserves', 'parent_item': None, 'fingerprint': 'f-reserves'},  # added
        {'number': '1.6', 'title': 'Library', 'parent_item': None, 'fingerprint': None},           # unknown content
    ]

    def test_every_mapping_status(self):
        result = identity.map_versions(self.PREVIOUS, self.CURRENT)
        by_number = {m['number']: m for m in result['mappings']}
        self.assertEqual({n: m['status'] for n, m in by_number.items()},
                         {'1.1': 'unchanged', '1.2': 'modified', '1.9': 'renumbered', '2.1': 'reorganized',
                          '1.4': 'ambiguous', '3.1': 'added', '1.6': 'ambiguous'})
        self.assertEqual(by_number['1.9']['key'], 'aik-c')
        self.assertEqual(by_number['1.9']['previous_number'], '1.3')
        self.assertEqual(by_number['2.1']['key'], 'aik-e')
        self.assertIsNone(by_number['1.4']['key'])
        self.assertEqual(by_number['1.4']['candidates'], ['aik-d'])
        self.assertEqual(by_number['1.6']['basis'], 'same_title_same_number_content_unknown')
        self.assertIsNone(by_number['3.1']['key'])
        removed = {r['number']: r['status'] for r in result['removed']}
        self.assertEqual(removed, {'1.4': 'ambiguous', '1.6': 'ambiguous', '1.7': 'removed'})

    def test_mapping_is_deterministic_and_does_not_mutate_inputs(self):
        previous, current = copy.deepcopy(self.PREVIOUS), copy.deepcopy(self.CURRENT)
        first = identity.map_versions(previous, current)
        self.assertEqual(first, identity.map_versions(previous, current))
        self.assertEqual(previous, self.PREVIOUS)
        self.assertEqual(current, self.CURRENT)

    def test_duplicate_fingerprints_are_never_guessed(self):
        previous = [{'key': 'aik-a', 'number': '1.1', 'title': 'A', 'parent_item': None, 'fingerprint': 'same'},
                    {'key': 'aik-b', 'number': '1.2', 'title': 'B', 'parent_item': None, 'fingerprint': 'same'}]
        current = [{'number': '1.1', 'title': 'A', 'parent_item': None, 'fingerprint': 'same'}]
        mapping = identity.map_versions(previous, current)['mappings'][0]
        self.assertEqual(mapping['status'], 'ambiguous')
        self.assertEqual(mapping['candidates'], ['aik-a', 'aik-b'])

    def test_item_key_and_fingerprint_helpers(self):
        self.assertEqual(identity.item_key('m', 'a' * 64, '11.3'), identity.item_key('m', 'a' * 64, '11.3'))
        self.assertNotEqual(identity.item_key('m', 'a' * 64, '11.3'), identity.item_key('m', 'b' * 64, '11.3'))
        self.assertRegex(identity.item_key('m', 'a' * 64, '11.3'), r'^aik-[0-9a-f]{16}$')
        split = [{'text': 'Page one\n\n  start'}, {'text': 'of text'}]
        joined = [{'text': 'Page one start of text'}]
        self.assertEqual(identity.content_fingerprint(split), identity.content_fingerprint(joined))
        self.assertNotEqual(identity.content_fingerprint([{'text': 'a b'}]),
                            identity.content_fingerprint([{'text': 'a c'}]))
        self.assertIsNone(identity.content_fingerprint([{'text': '  '}]))


class ReleaseClassificationTests(unittest.TestCase):
    def version(self, sha, url, name, ingested):
        return {'document_version_id': f'dv-{sha[:16]}', 'document_id': f'doc-{sha[:16]}', 'sha256': sha,
                'source_url': url, 'filename': name, 'original_filename': name, 'ingested_at': ingested}

    def test_identical_possible_new_version_and_new_document(self):
        a, b, c = (hashlib.sha256(x).hexdigest() for x in (b'a', b'b', b'c'))
        known = [self.version(a, 'https://example.org/agenda.pdf', 'Agenda.pdf', '2026-12-01T00:00:00Z')]
        self.assertEqual(versions.classify_release(known, {'sha256': a, 'source_url': None, 'filename': 'x.pdf'})
                         ['classification'], 'identical_content')
        self.assertEqual(versions.classify_release(known, {'sha256': b, 'source_url': 'https://example.org/agenda.pdf',
                                                           'filename': 'Other.pdf'})['classification'],
                         'possible_new_version')
        self.assertEqual(versions.classify_release(known, {'sha256': b, 'source_url': None, 'filename': 'agenda.PDF'})
                         ['classification'], 'possible_new_version')
        self.assertEqual(versions.classify_release(known, {'sha256': c, 'source_url': None, 'filename': 'New.pdf'})
                         ['classification'], 'new_document')

    def test_release_hints_for_same_url(self):
        a, b = (hashlib.sha256(x).hexdigest() for x in (b'a', b'b'))
        hints = versions.release_hints([
            self.version(a, 'https://example.org/agenda.pdf', 'Agenda.pdf', '2026-12-01T00:00:00Z'),
            self.version(b, 'https://example.org/agenda.pdf', 'Agenda-revised.pdf', '2026-12-02T00:00:00Z')])
        self.assertEqual(len(hints), 1)
        self.assertIn('same_official_url_different_content', hints[0]['reasons'])


class AgendaVersionTests(ResearchCase):
    """Original agenda (run 1) and a consolidated agenda (run 2) of the same meeting."""

    with_v2 = True

    def identities(self):
        response = self.client.get(f'{self.base}/identities')
        self.assertEqual(response.status_code, 200)
        return response.get_json()['versions']

    def freshness(self, revision):
        return self.client.get(f'{self.base}/research/revisions/{revision["import_id"]}').get_json()['summary']

    def test_original_and_consolidated_agendas_are_versions_of_one_meeting(self):
        v1, v2 = self.identities()
        self.assertTrue(v1['baseline'])
        self.assertFalse(v2['baseline'])
        self.assertEqual(v1['run_ids'], [self.run1])
        self.assertEqual(v2['run_ids'], [self.run2])
        self.assertEqual(statuses(v2), {'11.3': 'unchanged', '11.5': 'modified', '11.8': 'ambiguous',
                                        '11.9': 'renumbered', '12.1': 'unchanged', '12.2': 'reorganized',
                                        '13.1': 'added'})
        keys1 = {i['number']: i['item_key'] for i in v1['items']}
        keys2 = {i['number']: i for i in v2['items']}
        self.assertEqual(keys2['11.3']['item_key'], keys1['11.3'])
        self.assertEqual(keys2['11.9']['item_key'], keys1['11.6'])
        self.assertEqual(keys2['11.9']['previous_number'], '11.6')
        self.assertEqual(keys2['12.2']['item_key'], keys1['11.7'])
        self.assertNotEqual(keys2['11.3']['item_version_id'], v1['items'][1]['item_version_id'])
        self.assertIsNone(keys2['11.8']['item_key'])
        self.assertEqual(keys2['11.8']['candidates'], [keys1['11.8']])
        # Roles registered for the two agendas; the job records which agenda it processed.
        roles = {v['filename']: v['research_role'] for v in versions.register(self.config, self.meeting)['versions'].values()}
        self.assertEqual(roles['Agenda.pdf'], 'original_agenda')
        self.assertEqual(roles['ConsolidatedAgenda.pdf'], 'consolidated_agenda')
        overview = self.overview(self.run2)
        self.assertEqual(overview['agenda_versions'][1]['mapping_counts']['ambiguous'], 1)
        self.assertEqual(overview['items']['13.1']['research_progress'], 'not_started')

    def test_unknown_processing_agenda_is_refused(self):
        response = self.client.post(f'{self.base}/process', headers={'X-CSRF-Token': self.token},
                                    json={'agenda': 'AppendixC.pdf'})
        self.assertIn(response.status_code, (400, 404, 409))

    def test_ambiguous_item_blocks_research_until_resolved(self):
        export2 = self.export(['11.8'], run_id=self.run2, supporting=False)
        ctx, index = self.export_files(export2)
        self.assertIsNone(ctx['agenda_items'][0]['item_key'])
        self.assertEqual(ctx['agenda_items'][0]['identity_status'], 'ambiguous')
        v1, v2 = self.identities()
        old_key = next(i['item_key'] for i in v1['items'] if i['number'] == '11.8')
        ctx['agenda_items'][0]['item_key'] = old_key
        record = build_record(ctx, index, items=('11.8',), record_id='rr-transit')
        self.assert_rejected(self.import_record(record), 'ambiguous_item_identity')
        # An identity decision needs evidence, and only applies to later agenda versions.
        payload = {'action': 'new_item', 'agenda_sha256': v2['agenda_sha256'], 'displayed_number': '11.8'}
        self.assertEqual(self.post_json(f'{self.base}/identities', payload).status_code, 400)
        self.assertEqual(self.post_json(f'{self.base}/identities', {**payload, 'agenda_sha256': v1['agenda_sha256'],
                                                                   'note': 'x' * 10}).status_code, 404)
        self.assertEqual(self.post_json(f'{self.base}/identities', {**payload, 'action': 'match',
                                                                   'item_key': 'aik-0000000000000000',
                                                                   'note': 'Same subject'}).status_code, 404)
        response = self.post_json(f'{self.base}/identities',
                                  {**payload, 'note': 'Transit shelters are a different subject from the fleet report'})
        self.assertEqual(response.status_code, 201, response.get_json())
        resolved = next(i for i in self.identities()[1]['items'] if i['number'] == '11.8')
        self.assertEqual(resolved['mapping_status'], 'operator_new_item')
        self.assertRegex(resolved['item_key'], r'^aik-[0-9a-f]{16}$')
        self.assertNotEqual(resolved['item_key'], old_key)
        ctx['agenda_items'][0]['item_key'] = resolved['item_key']
        revision = self.accepted(build_record(ctx, index, items=('11.8',), record_id='rr-transit'))
        self.assertEqual(self.freshness(revision)['items'][0]['item_key'], resolved['item_key'])
        # The old fleet item is now simply removed in version 2.
        removed = {r['number']: r['status'] for r in self.identities()[1]['removed']}
        self.assertEqual(removed.get('11.8'), 'removed')

    def test_modified_item_research_is_kept_and_becomes_stale(self):
        ctx, index = self.export_files(self.export1)
        record = build_record(ctx, index, items=('11.5',), record_id='rr-capital')
        revision = self.accepted(record)
        summary = self.freshness(revision)
        self.assertEqual(summary['freshness'], 'stale')
        self.assertIn('item_changed_in_newer_agenda', [r['code'] for r in summary['freshness_reasons']])
        stored = self.client.get(f'{self.base}/research/revisions/{revision["import_id"]}').get_json()
        self.assertEqual(stored['record']['evidence'], record['evidence'])  # historical evidence preserved
        self.assertEqual(stored['record']['agenda_items'][0]['item_versions'][0]['run_id'], self.run1)
        progress = self.overview(self.run1)['items']['11.5']
        self.assertEqual(progress['research_progress'], 'analyzed_unverified')
        self.assertEqual(progress['freshness'], 'stale')

    def test_unchanged_item_research_shows_update_available(self):
        ctx, index = self.export_files(self.export1)
        revision = self.accepted(build_record(ctx, index, items=('11.3',)))
        summary = self.freshness(revision)
        self.assertEqual(summary['freshness'], 'update_available')
        self.assertEqual([r['code'] for r in summary['freshness_reasons']], ['newer_agenda_version_processed'])

    def test_one_record_cites_multiple_source_versions(self):
        ctx1, index1 = self.export_files(self.export1)
        export2 = self.export(['11.3'], run_id=self.run2, supporting=False)
        ctx2, index2 = self.export_files(export2)
        record = build_record(ctx1, index1, items=('11.3',))
        second = build_record(ctx2, index2, items=('11.3',))
        self.assertEqual(record['agenda_items'][0]['item_key'], second['agenda_items'][0]['item_key'])
        record['agenda_items'][0]['item_versions'] += second['agenda_items'][0]['item_versions']
        record['source_documents'] += second['source_documents']
        record['research_packages'] += second['research_packages']
        extra = dict(second['evidence'][0], evidence_id='ev-3', description='Same figure in the consolidated agenda')
        record['evidence'].append(extra)
        record['claims'][0]['evidence_ids'].append('ev-3')
        revision = self.accepted(record)
        detail = self.client.get(f'{self.base}/research/revisions/{revision["import_id"]}').get_json()
        used = {v['filename'] for v in detail['source_versions']}
        self.assertEqual(used, {'Agenda.pdf', 'ConsolidatedAgenda.pdf'})
        self.assertEqual(detail['summary']['freshness'], 'freshness_unknown')

    def test_declared_supersession_makes_research_stale_and_revisions_superseded(self):
        ctx, index = self.export_files(self.export1)
        revision1 = self.accepted(build_record(ctx, index, items=('11.3',)))
        reg = versions.register(self.config, self.meeting)['versions']
        vid = {v['filename']: k for k, v in reg.items()}
        declare = {'action': 'declare_version', 'document_version_id': vid['ConsolidatedAgenda.pdf'],
                   'version_of': vid['Agenda.pdf'], 'relationship': 'supersedes'}
        self.assertEqual(self.post_json(f'{self.base}/document-versions', declare).status_code, 400)  # note required
        response = self.post_json(f'{self.base}/document-versions',
                                  {**declare, 'note': 'Clerk published the consolidated agenda as a replacement'})
        self.assertEqual(response.status_code, 201, response.get_json())
        cycle = {**declare, 'document_version_id': vid['Agenda.pdf'], 'version_of': vid['ConsolidatedAgenda.pdf'],
                 'note': 'cycle'}
        self.assertEqual(self.post_json(f'{self.base}/document-versions', cycle).status_code, 409)
        summary = self.freshness(revision1)
        self.assertEqual(summary['freshness'], 'stale')
        self.assertIn('source_version_superseded', [r['code'] for r in summary['freshness_reasons']])
        reg = versions.register(self.config, self.meeting)['versions']
        self.assertEqual(reg[vid['Agenda.pdf']]['supersession_status'], 'superseded')
        self.assertEqual(reg[vid['Agenda.pdf']]['document_id'], reg[vid['ConsolidatedAgenda.pdf']]['document_id'])
        # A newer research revision supersedes the old one (stale and superseded are different states).
        self.accepted(build_record(ctx, index, items=('11.3',), revision=2, supersedes='rr-budget-2026-r1'))
        self.assertEqual(self.freshness(revision1)['freshness'], 'superseded')
        # Clearing the declaration restores the earlier state of the source.
        response = self.post_json(f'{self.base}/document-versions',
                                  {'action': 'clear_version', 'document_version_id': vid['ConsolidatedAgenda.pdf']})
        self.assertEqual(response.status_code, 201, response.get_json())
        reg = versions.register(self.config, self.meeting)['versions']
        self.assertNotEqual(reg[vid['Agenda.pdf']]['supersession_status'], 'superseded')


class FreshnessTests(ResearchCase):
    """Single agenda version: freshness comes from releases, associations and manual source checks."""

    def import_budget(self):
        ctx, index = self.export_files(self.export1)
        return self.accepted(build_record(ctx, index, items=('11.3',)))

    def summary(self, revision):
        return self.client.get(f'{self.base}/research/revisions/{revision["import_id"]}').get_json()['summary']

    def source_check(self, **values):
        return self.post_json(f'{self.base}/document-versions', {'action': 'source_check', **values})

    def test_freshness_unknown_until_a_manual_source_check(self):
        revision = self.import_budget()
        self.assertEqual(self.summary(revision)['freshness'], 'freshness_unknown')
        self.assertEqual(self.source_check(result='no_new_releases_found').status_code, 400)  # note required
        self.assertEqual(self.source_check(result='all_good', note='Checked portal').status_code, 400)
        future = self.source_check(result='no_new_releases_found', note='Checked', checked_at='2999-01-01T00:00:00Z')
        self.assertEqual(future.status_code, 400)
        self.assertEqual(self.source_check(result='check_incomplete', note='Portal was down').status_code, 201)
        self.assertEqual(self.summary(revision)['freshness'], 'freshness_unknown')
        self.assertEqual(self.source_check(result='no_new_releases_found',
                                           note='Checked the municipal portal agenda page',
                                           official_source=AGENDA_URL).status_code, 201)
        summary = self.summary(revision)
        self.assertEqual(summary['freshness'], 'current_as_of_last_check')
        self.assertEqual(summary['last_successful_source_check']['result'], 'no_new_releases_found')
        self.assertEqual(self.source_check(result='new_releases_found', note='A revised report was posted')
                         .status_code, 201)
        self.assertEqual(self.summary(revision)['freshness'], 'update_available')

    def test_an_old_source_check_does_not_make_new_research_current(self):
        self.assertEqual(self.source_check(result='no_new_releases_found', note='Checked',
                                           checked_at='2026-01-01T00:00:00Z').status_code, 201)
        revision = self.import_budget()
        self.assertEqual(self.summary(revision)['freshness'], 'freshness_unknown')

    def test_new_release_and_official_outcome_document_give_update_available(self):
        revision = self.import_budget()
        added = self.add_supporting('LateCorrespondence.pdf', text='Late correspondence on the budget')
        summary = self.summary(revision)
        self.assertEqual(summary['freshness'], 'update_available')
        self.assertIn('new_release_not_assessed', [r['code'] for r in summary['freshness_reasons']])
        reg = versions.register(self.config, self.meeting)['versions']
        vid = next(k for k, v in reg.items() if v['filename'] == added['filename'])
        response = self.post_json(f'{self.base}/document-versions', {
            'action': 'set_metadata', 'document_version_id': vid, 'values': {'research_role': 'meeting_minutes'}})
        self.assertEqual(response.status_code, 201, response.get_json())
        codes = [r['code'] for r in self.summary(revision)['freshness_reasons']]
        self.assertIn('official_outcome_document_available', codes)
        self.assertEqual(self.post_json(f'{self.base}/document-versions', {
            'action': 'set_metadata', 'document_version_id': vid, 'values': {'research_role': 'gossip'}}).status_code, 400)
        self.assertEqual(self.post_json(f'{self.base}/document-versions', {
            'action': 'set_metadata', 'document_version_id': vid,
            'values': {'source_verification_status': 'verified_against_official_source'}}).status_code, 400)

    def test_supporting_association_removed_requires_reconciliation(self):
        ctx, index = self.export_files(self.export1)
        record = build_record(ctx, index, items=('11.7',), record_id='rr-rates')
        appendix = next(d for d in ctx['source_documents'] if d['versions'][0]['filename'] == 'AppendixC.pdf')
        version = appendix['versions'][0]
        record['evidence'][1].update(document_version_id=version['document_version_id'], sha256=version['sha256'],
                                     start_page=1, end_page=1, description='Appendix C rate model')
        revision = self.accepted(record)
        self.assertNotIn('supporting_association_not_active',
                         [r['code'] for r in self.summary(revision)['freshness_reasons']])
        response = self.post_json(f'{self.base}/reviews', {
            'action': 'reject', 'run_id': self.run1, 'item': '11.7', 'document': 'AppendixC.pdf',
            'evidence_note': 'Appendix belongs to a different item'})
        self.assertEqual(response.status_code, 201, response.get_json())
        summary = self.summary(revision)
        self.assertEqual(summary['freshness'], 'reconciliation_pending')
        self.assertIn('supporting_association_not_active', [r['code'] for r in summary['freshness_reasons']])

    def test_same_url_and_identical_content_releases(self):
        source = next(p for p in (self.mdir / 'sources').rglob('*.pdf') if p.name == 'Agenda.pdf')
        response = self.upload(self.meeting, [('AgendaCopy.pdf', source.read_bytes())], ['supporting'], [''])
        self.assertEqual(response.status_code, 409)
        details = response.get_json()['error']['details']
        self.assertEqual(details['classification'], 'identical_content')
        self.assertTrue(details['document_version_id'].startswith('dv-'))
        self.add_supporting('AgendaRevised.pdf', text='Revised agenda text', url=AGENDA_URL)
        response = self.client.get(f'{self.base}/document-versions')
        self.assertEqual(response.status_code, 200)
        hints = response.get_json()['release_hints']
        self.assertTrue(any('same_official_url_different_content' in h['reasons'] for h in hints), hints)

    def test_get_endpoints_do_not_write_to_an_existing_workspace(self):
        before = sorted((p.relative_to(self.mdir).as_posix(), p.stat().st_mtime_ns)
                        for p in self.mdir.rglob('*') if p.is_file())
        for path in ('/research', '/identities', '/document-versions', f'/research?run={self.run1}'):
            self.assertEqual(self.client.get(self.base + path).status_code, 200, path)
        self.assertEqual(self.client.get(f'/meetings/{self.meeting}').status_code, 200)
        after = sorted((p.relative_to(self.mdir).as_posix(), p.stat().st_mtime_ns)
                       for p in self.mdir.rglob('*') if p.is_file())
        self.assertEqual(before, after)
        for name in ('research-log.jsonl', 'document-versions.jsonl', 'item-identities.jsonl'):
            self.assertFalse((self.mdir / name).exists(), name)
        self.assertFalse((self.mdir / 'research').exists())


class FreshnessTimestampResolutionTests(unittest.TestCase):
    """Regression (CI runs 47210104410, 47426197527): timestamps have one-second resolution. A release
    registered in the same second as the research export must not be treated as already reflected in the
    research unless the append-only source register proves it was registered before the export."""

    SNAPSHOT = '2026-12-03T21:46:20Z'

    def derive(self, ingested_at, late_first=False, package_shas=None):
        envelope = {'record_id': 'rr-budget-2026', 'revision_number': 1, 'revision_id': 'rr-budget-2026-r1',
                    'imported_at': '2026-12-03T21:46:25Z',
                    'resolved': {'items': [], 'used_document_versions': ['dv-agenda'],
                                 'evidence_snapshot_at': self.SNAPSHOT}}
        def version(vid, filename, role, at):
            return {'document_version_id': vid, 'filename': filename, 'research_role': role, 'sha256': vid,
                    'ingested_at': at, 'supersession_status': 'current', 'superseded_by': [],
                    'supplemented_by': []}
        agenda = ('dv-agenda', version('dv-agenda', 'Agenda.pdf', 'original_agenda', self.SNAPSHOT))
        late = ('dv-late', version('dv-late', 'LateCorrespondence.pdf', 'supporting_attachment', ingested_at))
        register = {'versions': dict([late, agenda] if late_first else [agenda, late]),
                    'last_successful_source_check': None}
        return research.derive_freshness(envelope, [envelope], register, {'versions': []}, {}, package_shas)

    def codes(self, result):
        return [r['code'] for r in result['reasons']]

    def test_same_second_release_registered_after_known_documents_is_not_silently_current(self):
        result = self.derive(self.SNAPSHOT)
        self.assertEqual(result['status'], 'update_available')
        self.assertEqual(self.codes(result), ['new_release_not_assessed'])
        self.assertIn('same second', result['reasons'][0]['message'])

    def test_same_second_version_registered_before_a_known_document_is_not_new(self):
        for kwargs in ({'late_first': True}, {'package_shas': {'dv-late'}}):
            result = self.derive(self.SNAPSHOT, **kwargs)
            self.assertEqual(result['status'], 'freshness_unknown', kwargs)
            self.assertEqual(self.codes(result), ['no_source_check_since_research'])

    def test_release_after_the_export_is_new(self):
        for kwargs in ({}, {'late_first': True}, {'package_shas': {'dv-late'}}):
            result = self.derive('2026-12-03T21:46:21Z', **kwargs)
            self.assertEqual(result['status'], 'update_available', kwargs)
            self.assertEqual(self.codes(result), ['new_release_not_assessed'])

    def test_release_before_the_export_is_not_new(self):
        for ingested_at in ('2026-12-03T21:46:19Z', None):
            result = self.derive(ingested_at)
            self.assertEqual(result['status'], 'freshness_unknown', ingested_at)
            self.assertEqual(self.codes(result), ['no_source_check_since_research'])


class SameSecondOrderingTests(unittest.TestCase):
    """Regression (CI run 47426197527): ids and timestamps have one-second resolution. Agenda versions and
    document versions created in the same second follow the append-only source register, never a random id
    suffix or a content hash."""

    V1, V2 = 'f' * 64, '0' * 64  # the later-registered agenda has the lexically smaller hash

    def test_same_second_agenda_runs_follow_source_register_order(self):
        runs = [{'run_id': 'run-20261204T211205Z-000000'}, {'run_id': 'run-20261204T211205Z-ffffff'}]
        sources = {'run-20261204T211205Z-ffffff': {'sha256': self.V1, 'filename': 'Agenda.pdf', 'pages': 9},
                   'run-20261204T211205Z-000000': {'sha256': self.V2, 'filename': 'ConsolidatedAgenda.pdf', 'pages': 9}}
        with mock.patch.object(identity.storage, 'list_runs', return_value=runs),                 mock.patch.object(identity.storage, 'load_sources',
                                  return_value=[{'sha256': self.V1}, {'sha256': self.V2}]),                 mock.patch.object(identity.workspace, 'load_manifest',
                                  side_effect=lambda config, meeting, run_id: {'source': sources[run_id]}):
            result = identity.agenda_versions(None, 'meeting')
        self.assertEqual([v['filename'] for v in result], ['Agenda.pdf', 'ConsolidatedAgenda.pdf'])
        self.assertEqual([v['run_ids'] for v in result],
                         [['run-20261204T211205Z-ffffff'], ['run-20261204T211205Z-000000']])

    def test_same_second_document_versions_follow_source_register_order(self):
        at = '2026-12-04T21:12:05Z'
        documents = [{'sha256': self.V1, 'filename': 'Report.pdf', 'role': 'supporting', 'added_at': at},
                     {'sha256': self.V2, 'filename': 'Report.pdf', 'role': 'supporting', 'added_at': at}]
        register = versions.build_register(documents, [])
        hints = register['release_hints']
        self.assertEqual(len(hints), 1)
        self.assertEqual(hints[0]['document_version_id'], versions.version_id(self.V2))  # registered second
        self.assertEqual(hints[0]['possible_version_of'], versions.version_id(self.V1))


class UiContractTests(unittest.TestCase):
    def test_research_panel_contract(self):
        html = (REPO / 'apps/workbench/templates/meeting.html').read_text(encoding='utf-8')
        script = (REPO / 'apps/workbench/static/meeting.js').read_text(encoding='utf-8')
        for element in ('open-research', 'research-count', 'research-dialog', 'research-file', 'research-ack',
                        'research-operator', 'research-import-result', 'source-check-result', 'research-inventory',
                        'research-detail', 'research-identities'):
            self.assertIn(f'id="{element}"', html, element)
        self.assertNotRegex(script, r'innerHTML|outerHTML|insertAdjacentHTML|document\.write')
        for label in ('freshness unknown', 'analyzed', 'Not available in this version'):
            self.assertIn(label.lower(), (html + script).lower(), label)
        self.assertFalse(re.search(r'fetch\([^)]*https?://', script), 'UI must not call external services')


if __name__ == '__main__':
    unittest.main()
