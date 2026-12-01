"""Regression tests for the final workbench stabilization (synthetic data only).

Data-root placement, Git exclusions, supporting-PDF active-content warnings, aggregate page limits,
all-or-nothing uploads, interrupted-process cleanup, review controls and skipped/failed titles.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from apps.workbench import create_app, storage, workspace
from apps.workbench.config import REPO_ROOT, WorkbenchConfig, check_data_root, load_config
from apps.workbench.jobs import JobManager
from apps.workbench.storage import WorkbenchError
from wb_support import HOST, WorkbenchCase, make_pdf


def script_pdf(path, text='Supporting document with an OpenAction script'):
    """Synthetic supporting PDF whose catalog runs JavaScript on open (active content)."""
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((72, 72), text, fontname='helv')
        xref = pdf.get_new_xref()
        pdf.update_object(xref, '<< /Type /Action /S /JavaScript /JS (app.alert(1)) >>')
        pdf.xref_set_key(pdf.pdf_catalog(), 'OpenAction', f'{xref} 0 R')
        pdf.save(path)
    return Path(path)


def ambiguous_agenda(path):
    """8.1 and 8.2 share a start page (both skipped as ambiguous); 9.1 is exported."""
    return make_pdf(path, 4, [[1, 'Agenda', 1], [2, 'Item 8.1 Shared Start Report', 2],
                              [2, 'Item 8.2 Second Shared Start', 2], [2, 'Item 9.1 Clean Item', 3]])


def upload_entry(name, data, role='supporting', url=None):
    return {'filename': name, 'stream': io.BytesIO(data), 'role': role, 'source_url': url}


PDF_BYTES = b'%PDF-1.7\n' + b'0' * 64


# ---------------------------------------------------------------- data root placement
class DataRootTests(unittest.TestCase):
    def test_data_root_inside_repository_refused(self):
        for inside in (REPO_ROOT, REPO_ROOT / 'data', REPO_ROOT / 'apps' / 'workbench' / 'data'):
            with self.subTest(path=str(inside)):
                with self.assertRaises(ValueError) as ctx:
                    load_config(inside)
                self.assertIn('inside the Git repository', str(ctx.exception))

    def test_data_root_inside_any_git_worktree_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / 'other-repo'
            (other / '.git').mkdir(parents=True)
            with self.assertRaises(ValueError) as ctx:
                check_data_root(other / 'nested' / 'data')
            self.assertIn('Git working tree', str(ctx.exception))
            worktree_file = Path(tmp) / 'linked'  # linked worktrees and submodules use a .git file
            worktree_file.mkdir()
            (worktree_file / '.git').write_text('gitdir: elsewhere', encoding='utf-8')
            with self.assertRaises(ValueError):
                check_data_root(worktree_file / 'data')

    def test_relative_data_root_refused(self):
        with self.assertRaises(ValueError):
            check_data_root(Path('relative') / 'data')

    def test_outside_data_root_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load_config(Path(tmp) / 'data').data_root, (Path(tmp) / 'data').resolve())

    def test_create_app_rechecks_hand_built_config(self):
        with self.assertRaises(ValueError):
            create_app(WorkbenchConfig(data_root=REPO_ROOT / 'data'), allowed_hosts={HOST}, testing=True)
        self.assertFalse((REPO_ROOT / 'data' / 'Workbench').exists())

    def test_cli_refuses_repository_data_root(self):
        done = subprocess.run([sys.executable, '-m', 'apps.workbench', '--data-root', str(REPO_ROOT / 'data')],
                              cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
                              env={k: v for k, v in os.environ.items() if k != 'FLASK_DEBUG'})
        self.assertEqual(done.returncode, 2)
        self.assertIn('inside the Git repository', done.stderr)


# ---------------------------------------------------------------- Git exclusions
@unittest.skipUnless(shutil.which('git') and (REPO_ROOT / '.git').exists(), 'requires a Git checkout')
class GitExclusionTests(unittest.TestCase):
    DATA_PATHS = [
        'CivicRecords/Workbench/Meetings/m/meeting.json',
        'data/Workbench/Meetings/m/sources/Agenda.pdf',
        'data/Workbench/Meetings/m/sources/AppendixC.PDF',
        'data/Workbench/Meetings/m/sources/.incoming-0a1b2c/Other.pdf',
        'data/Workbench/Meetings/m/sources.json',
        'data/Workbench/Meetings/m/reviews.jsonl',
        'data/Workbench/Meetings/m/jobs/job-20261130T000000Z-abcdef.json',
        'data/Workbench/Meetings/m/runs/run-20261130T000000Z-abcdef/manifest.json',
        'data/Workbench/Meetings/m/runs/run-20261130T000000Z-abcdef/structure.json',
        'data/Workbench/Meetings/m/exports/export-20261130T000000Z-abcdef/research-index.json',
        'data/Workbench/Meetings/m/exports/export-20261130T000000Z-abcdef/RESEARCH_PROMPT.md',
        'data/Workbench/Meetings/m/exports/export-20261130T000000Z-abcdef/supporting/AppendixC.text.md',
        'data/Workbench/Meetings/m/cache/previews/abc-p00001-w1000.png',
        'data/Workbench/config.json',
        # Copies outside a Workbench folder are still caught by name.
        'stray/reviews.jsonl', 'stray/research-index.json', 'stray/export-20261130T000000Z-abcdef/README.md',
        'stray/run-20261130T000000Z-abcdef/item-8.1/text.md', 'stray/page.png',
    ]

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)

    def test_workbench_data_paths_are_ignored(self):
        for path in self.DATA_PATHS:
            with self.subTest(path=path):
                self.assertEqual(self.git('check-ignore', '-q', '--no-index', path).returncode, 0, path)

    def test_no_tracked_file_is_ignored(self):
        done = self.git('ls-files', '-ci', '--exclude-standard')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), '', 'tracked files match .gitignore patterns')

    def test_source_files_are_not_ignored(self):
        for path in ('apps/workbench/views.py', 'apps/workbench/static/meeting.js', 'apps/workbench/templates/meeting.html',
                     'docs/WORKBENCH_OPERATOR_GUIDE.md', 'apps/workbench/tests/new_test.py', 'tools/new_tool.py'):
            with self.subTest(path=path):
                self.assertEqual(self.git('check-ignore', '-q', '--no-index', path).returncode, 1, path)


# ---------------------------------------------------------------- uploads
class UploadLimitTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.meeting = self.create_meeting()
        self.sources = self.config.meetings_root / self.meeting / 'sources'

    def small_config(self, **limits):
        return load_config(self.data_root, **limits)

    def assert_nothing_stored(self, expected_files=()):
        self.assertEqual(sorted(p.name for p in self.sources.iterdir()), sorted(expected_files))
        self.assertEqual(sorted(d['filename'] for d in storage.load_sources(self.config, self.meeting)),
                         sorted(expected_files))

    def test_aggregate_page_limit_across_uploads(self):
        config = self.small_config(max_total_pages=10)
        pages = {'Agenda.pdf': 8, 'AppendixC.pdf': 4, 'Small.pdf': 2}
        inspect = lambda path, doc: {'pages': pages[path.name], 'sha256': doc['sha256']}  # noqa: E731
        storage.ingest_documents(config, self.meeting, [upload_entry('Agenda.pdf', PDF_BYTES + b'a', 'primary_agenda')],
                                 inspect=inspect)
        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(config, self.meeting, [upload_entry('AppendixC.pdf', PDF_BYTES + b'c')],
                                     inspect=inspect)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ('total_pages_exceeded', 413))
        self.assert_nothing_stored(['Agenda.pdf'])
        storage.ingest_documents(config, self.meeting, [upload_entry('Small.pdf', PDF_BYTES + b's')], inspect=inspect)
        self.assert_nothing_stored(['Agenda.pdf', 'Small.pdf'])

    def test_aggregate_page_limit_within_one_batch(self):
        config = self.small_config(max_total_pages=10)
        inspect = lambda path, doc: {'pages': 6, 'sha256': doc['sha256']}  # noqa: E731
        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(config, self.meeting, [upload_entry('A.pdf', PDF_BYTES + b'1', 'primary_agenda'),
                                                            upload_entry('B.pdf', PDF_BYTES + b'2')], inspect=inspect)
        self.assertEqual(ctx.exception.code, 'total_pages_exceeded')
        self.assert_nothing_stored()

    def test_per_file_page_limit_and_missing_page_count(self):
        config = self.small_config(max_pages_per_file=5)
        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(config, self.meeting, [upload_entry('A.pdf', PDF_BYTES)],
                                     inspect=lambda p, d: {'pages': 6})
        self.assertEqual(ctx.exception.code, 'too_many_pages')
        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(config, self.meeting, [upload_entry('A.pdf', PDF_BYTES)],
                                     inspect=lambda p, d: {'pages': None})
        self.assertEqual(ctx.exception.code, 'invalid_pdf')
        self.assert_nothing_stored()

    def test_http_upload_enforces_aggregate_pages_with_real_worker(self):
        self.app.config['WORKBENCH'] = config = self.small_config(max_total_pages=5)
        self.config = config
        response = self.upload(self.meeting, [make_pdf(self.root / 'Agenda.pdf', 4)], ['primary_agenda'])
        self.assertEqual(response.status_code, 200, response.get_json())
        response = self.upload(self.meeting, [make_pdf(self.root / 'AppendixC.pdf', 2)], ['supporting'])
        self.assertEqual(response.status_code, 413, response.get_json())
        self.assertEqual(response.get_json()['error']['code'], 'total_pages_exceeded')
        self.assert_nothing_stored(['Agenda.pdf'])

    def test_rename_failure_rolls_back_every_file(self):
        real_rename, calls = os.rename, []

        def flaky_rename(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError('simulated disk failure')
            return real_rename(src, dst)

        with mock.patch('apps.workbench.storage.os.rename', flaky_rename):
            with self.assertRaises(OSError):
                storage.ingest_documents(self.config, self.meeting,
                                         [upload_entry('A.pdf', PDF_BYTES + b'1', 'primary_agenda'),
                                          upload_entry('B.pdf', PDF_BYTES + b'2')],
                                         inspect=lambda p, d: {'pages': 1})
        self.assertEqual(len(calls), 2)
        self.assert_nothing_stored()  # the first (read-only) file was removed again, no staging left

    def test_register_rechecked_after_validation(self):
        """A concurrent upload that lands while files are being validated is detected under the lock."""
        def inspect(path, doc):
            if path.name == 'A.pdf':  # another request registers a same-named file meanwhile
                storage.ingest_documents(self.config, self.meeting, [upload_entry('a.PDF', PDF_BYTES + b'other')],
                                         inspect=lambda p, d: {'pages': 1})
            return {'pages': 1}

        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(self.config, self.meeting, [upload_entry('A.pdf', PDF_BYTES + b'1')], inspect=inspect)
        self.assertEqual(ctx.exception.code, 'duplicate_filename')
        self.assert_nothing_stored(['a.PDF'])

    def test_concurrent_duplicate_content_detected(self):
        def inspect(path, doc):
            if path.name == 'A.pdf':
                storage.ingest_documents(self.config, self.meeting, [upload_entry('Other.pdf', PDF_BYTES + b'same')],
                                         inspect=lambda p, d: {'pages': 1})
            return {'pages': 1}

        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(self.config, self.meeting, [upload_entry('A.pdf', PDF_BYTES + b'same')],
                                     inspect=inspect)
        self.assertEqual(ctx.exception.code, 'duplicate_content')
        self.assert_nothing_stored(['Other.pdf'])

    def test_active_content_recorded_at_upload(self):
        response = self.upload(self.meeting, [script_pdf(self.root / 'Scripted.pdf')], ['supporting'])
        self.assertEqual(response.status_code, 200, response.get_json())
        doc = storage.load_sources(self.config, self.meeting)[0]
        self.assertTrue(doc['active_content_detected']['scanned'])
        self.assertIn('OpenAction', doc['active_content_detected']['keys'])


# ---------------------------------------------------------------- interrupted processes
class InterruptedCleanupTests(WorkbenchCase):
    def test_recover_removes_temporaries_and_keeps_evidence(self):
        meeting = self.create_meeting()
        folder = self.config.meetings_root / meeting
        incoming = folder / 'sources' / '.incoming-0a1b2c3d4e5f'
        incoming.mkdir()
        leftover = incoming / 'Agenda.pdf'
        leftover.write_bytes(PDF_BYTES)
        os.chmod(leftover, stat.S_IREAD)  # stored sources are read-only; cleanup must still work
        export_staging = folder / 'exports' / '.export-20261130T000000Z-abcdef.staging'
        (export_staging / 'items').mkdir(parents=True)
        previews = folder / 'cache' / 'previews'
        previews.mkdir(parents=True)
        (previews / 'abc-p00001-w1000.png.1234.tmp').write_bytes(b'partial')
        kept_preview = previews / 'abc-p00002-w1000.png'
        kept_preview.write_bytes(b'png')
        (folder / '.sources.json.abcd1234.tmp').write_text('{', encoding='utf-8')
        (folder / 'jobs' / '.job-20261130T000000Z-abcdef.json.0a0b0c0d.tmp').write_text('{', encoding='utf-8')
        reviews_log = folder / 'reviews.jsonl'
        reviews_log.write_text('{"association_key": "x"}\n', encoding='utf-8')

        # Job 1 was stopped before the processor finalized (staging only); job 2 after finalization.
        lost = ('job-20261130T000001Z-aaaaaa', 'run-20261130T000001Z-aaaaaa')
        done = ('job-20261130T000002Z-bbbbbb', 'run-20261130T000002Z-bbbbbb')
        staging = folder / 'runs' / f'.{lost[1]}.staging-xyz'
        staging.mkdir()
        (staging / 'structure.json').write_text('{}', encoding='utf-8')
        (folder / 'runs' / done[1]).mkdir()
        (folder / 'runs' / done[1] / 'manifest.json').write_text('{}', encoding='utf-8')
        for job_id, run_id in (lost, done):
            (folder / 'jobs' / f'{job_id}.json').write_text(json.dumps(
                {'job_id': job_id, 'meeting_id': meeting, 'run_id': run_id, 'status': 'running',
                 'progress': {'stage': 'item', 'current': 3, 'total': 9}}), encoding='utf-8')

        self.assertEqual(JobManager(self.config).recover(), 2)
        self.assertFalse(incoming.exists())
        self.assertFalse(export_staging.exists())
        self.assertFalse(staging.exists())
        self.assertEqual([p.name for p in previews.iterdir()], [kept_preview.name])
        self.assertEqual(sorted(p.name for p in folder.glob('.*.tmp')), [])
        self.assertEqual(sorted(p.name for p in (folder / 'jobs').glob('.*.tmp')), [])
        self.assertTrue((folder / 'runs' / done[1] / 'manifest.json').is_file())  # finalized run kept
        self.assertEqual(reviews_log.read_text(encoding='utf-8'), '{"association_key": "x"}\n')
        jobs = {j: json.loads((folder / 'jobs' / f'{j}.json').read_text(encoding='utf-8')) for j in (lost[0], done[0])}
        self.assertEqual({j['status'] for j in jobs.values()}, {'interrupted'})
        self.assertFalse(jobs[lost[0]]['run_available'])
        self.assertTrue(jobs[done[0]]['run_available'])
        self.assertEqual(jobs[lost[0]]['progress']['stage'], 'interrupted')
        self.assertEqual(jobs[lost[0]]['error']['code'], 'workbench_stopped')
        self.assertEqual(JobManager(self.config).recover(), 0)  # idempotent

    def test_recover_ignores_links_and_foreign_folders(self):
        meeting = self.create_meeting()
        stray = self.config.meetings_root / 'Not-A-Meeting'
        (stray / 'sources' / '.incoming-abc').mkdir(parents=True)
        JobManager(self.config).recover()
        self.assertTrue((stray / 'sources' / '.incoming-abc').exists())
        self.assertTrue((self.config.meetings_root / meeting / 'meeting.json').is_file())


class ShutdownTests(WorkbenchCase):
    command_override = [sys.executable, '-c',
                        'import sys, time; print(\'{"stage": "item", "current": 1, "total": 9}\', file=sys.stderr, flush=True); time.sleep(120)']

    def test_shutdown_terminates_active_child_and_records_interruption(self):
        meeting = self.create_meeting()
        self.upload(meeting, [make_pdf(self.root / 'Agenda.pdf', 2)], ['primary_agenda'])
        folder = self.config.meetings_root / meeting
        job = self.jobs.start(meeting)
        staging = folder / 'runs' / f'.{job["run_id"]}.staging-test'
        staging.mkdir()
        deadline = time.monotonic() + 30
        while self.jobs.get(meeting, job['job_id'])['progress'].get('stage') != 'item' and time.monotonic() < deadline:
            time.sleep(0.1)
        started = time.monotonic()
        self.assertTrue(self.jobs.shutdown())
        self.assertTrue(self.jobs.wait_idle(30))
        self.assertLess(time.monotonic() - started, 25)
        record = self.jobs.get(meeting, job['job_id'])
        self.assertEqual(record['status'], 'interrupted')
        self.assertEqual(record['error']['code'], 'workbench_stopped')
        self.assertFalse(staging.exists())
        self.assertIsNone(self.jobs.active())
        self.assertFalse(self.jobs.shutdown())  # nothing left to stop


# ---------------------------------------------------------------- reviews, titles and exports
class ProcessedStabilizationTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.meeting, job = self.processed_meeting()
        self.assertEqual(job['status'], 'completed', job)
        self.run_id = job['run_id']

    def review(self, **payload):
        payload.setdefault('run_id', self.run_id)
        return self.post_json(f'/api/meetings/{self.meeting}/reviews', payload)

    def test_confirm_requires_processor_candidate(self):
        response = self.review(action='confirm', item='9.1', document='AppendixC.pdf', evidence_note='Looks related',
                               source_page=8)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['error']['code'], 'not_a_candidate')
        response = self.review(action='associate', item='9.1', document='AppendixC.pdf', evidence_note='Cited on p. 8',
                               source_page=8)
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(response.get_json()['decision']['basis'], 'manual')

    def test_clear_requires_existing_decision_and_links_history(self):
        response = self.review(action='clear', item='8.2.1', document='AppendixC.pdf')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()['error']['code'], 'nothing_to_clear')
        first = self.review(action='confirm', item='8.2.1', document='AppendixC.pdf', evidence_note='Declared',
                            source_page=5).get_json()['decision']
        self.assertIsNone(first['supersedes_review_id'])
        cleared = self.review(action='clear', item='8.2.1', document='AppendixC.pdf')
        self.assertEqual(cleared.status_code, 201)
        self.assertEqual(cleared.get_json()['decision']['supersedes_review_id'], first['review_id'])
        self.assertEqual(self.review(action='clear', item='8.2.1', document='AppendixC.pdf').status_code, 409)

    def test_overview_exposes_current_decisions(self):
        self.review(action='associate', item='9.1', document='AppendixC.pdf', evidence_note='Cited', source_page=8)
        data = self.client.get(f'/api/meetings/{self.meeting}?run={self.run_id}').get_json()
        decisions = data['review']['decisions']
        self.assertEqual([d['item'] for d in decisions.values()], ['9.1'])
        self.assertEqual(len(data['review']['manual_associations']), 1)
        self.review(action='clear', item='9.1', document='AppendixC.pdf')
        data = self.client.get(f'/api/meetings/{self.meeting}?run={self.run_id}').get_json()
        self.assertEqual(data['review']['decisions'], {})
        self.assertEqual(data['review']['manual_associations'], [])

    def test_export_warns_about_active_content_in_supporting_pdfs(self):
        response = self.upload(self.meeting, [script_pdf(self.root / 'Scripted Appendix.pdf')], ['supporting'])
        self.assertEqual(response.status_code, 200, response.get_json())
        for document, page, action in (('AppendixC.pdf', 5, 'confirm'), ('Scripted Appendix.pdf', 5, 'associate')):
            response = self.review(action=action, item='8.2.1', document=document, evidence_note='Declared', source_page=page)
            self.assertEqual(response.status_code, 201, response.get_json())
        response = self.post_json(f'/api/meetings/{self.meeting}/exports',
                                  {'run_id': self.run_id, 'items': ['8.2.1'], 'include_confirmed_supporting': True})
        self.assertEqual(response.status_code, 201, response.get_json())
        result = response.get_json()['export']
        self.assertEqual(result['supporting_active_content'], ['Scripted Appendix.pdf'])
        folder = Path(result['path'])
        index = json.loads((folder / 'research-index.json').read_text(encoding='utf-8'))
        by_name = {s['filename']: s for s in index['supporting_documents']}
        scripted, clean = by_name['Scripted Appendix.pdf']['active_content'], by_name['AppendixC.pdf']['active_content']
        self.assertTrue(scripted['detected'] and scripted['scanned'])
        self.assertFalse(scripted['neutralized'])
        self.assertIn('OpenAction', scripted['keys'])
        self.assertIn('JavaScript disabled', scripted['warning'])
        self.assertFalse(clean['detected'])
        self.assertIn('not proof of safety', clean['warning'])
        self.assertTrue(any('active content' in note for note in index['notes']))
        readme = (folder / 'README.md').read_text(encoding='utf-8')
        self.assertIn('ACTIVE CONTENT DETECTED', readme)
        self.assertIn('/OpenAction', readme)
        self.assertIn('NOT stripped', readme)
        prompt = (folder / 'RESEARCH_PROMPT.md').read_text(encoding='utf-8')
        self.assertIn('unmodified originals that may contain active content', prompt)
        # The copied supporting PDF is the unmodified original (warnings describe it; nothing changes it).
        self.assertEqual((folder / 'supporting' / 'Scripted Appendix.pdf').read_bytes(),
                         (self.root / 'Scripted Appendix.pdf').read_bytes())

    def test_export_without_supporting_documents_has_no_warning_section(self):
        response = self.post_json(f'/api/meetings/{self.meeting}/exports', {'run_id': self.run_id, 'items': ['9.1']})
        result = response.get_json()['export']
        self.assertEqual(result['supporting_active_content'], [])
        self.assertNotIn('Supporting PDFs — active content', (Path(result['path']) / 'README.md').read_text(encoding='utf-8'))


class SkippedTitleTests(WorkbenchCase):
    def test_skipped_items_keep_titles_and_can_be_associated(self):
        meeting = self.create_meeting()
        response = self.upload(meeting, [ambiguous_agenda(self.root / 'Agenda.pdf'),
                                         make_pdf(self.root / 'AppendixC.pdf', 1)], ['primary_agenda', 'supporting'])
        self.assertEqual(response.status_code, 200, response.get_json())
        response = self.client.post(f'/api/meetings/{meeting}/process', headers={'X-CSRF-Token': self.token})
        self.assertEqual(response.status_code, 202, response.get_json())
        self.assertTrue(self.jobs.wait_idle(120))
        job = self.jobs.get(meeting, response.get_json()['job']['job_id'])
        self.assertEqual(job['status'], 'partial', job)
        run = self.config.meetings_root / meeting / 'runs' / job['run_id']
        manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
        titles = {s['item']: s['title'] for s in manifest['skipped']}
        self.assertEqual(titles, {'8.1': 'Shared Start Report', '8.2': 'Second Shared Start'})
        self.assertTrue(all('parent_item' in s for s in manifest['skipped']))

        data = self.client.get(f'/api/meetings/{meeting}').get_json()
        nodes = {n['item']: n for section in data['tree'] for n in section['children']}
        self.assertEqual(nodes['8.1']['title'], 'Shared Start Report')
        self.assertEqual(nodes['8.1']['status'], 'skipped')
        self.assertEqual({s['item']: s['title'] for s in data['run']['skipped']}, titles)

        # Skipped items accept manual associations (they appear in the review controls).
        response = self.post_json(f'/api/meetings/{meeting}/reviews', {
            'action': 'associate', 'run_id': job['run_id'], 'item': '8.1', 'document': 'AppendixC.pdf',
            'evidence_note': 'Referenced in the report', 'source_page': 2})
        self.assertEqual(response.status_code, 201, response.get_json())

    def test_legacy_manifest_titles_from_structure(self):
        """Runs written before titles were recorded fall back to structure.json (read-only)."""
        manifest = {'items': [{'item': '9.1', 'title': 'Clean', 'start_page': 3, 'end_page': 4}],
                    'skipped': [{'item': '8.1', 'issues': ['duplicate_start_page'], 'start_page': 2, 'end_page': 2}],
                    'failed': [{'item': '8.3', 'start_page': 2, 'end_page': 2, 'error': {'code': 'x', 'message': 'y'}}]}
        titles = {'8.1': {'title': 'From structure', 'parent_item': None},
                  '8.3': {'title': 'Failed title', 'parent_item': None}}
        nodes = {n['item']: n for s in workspace.agenda_tree(manifest, titles) for n in s['children']}
        self.assertEqual(nodes['8.1']['title'], 'From structure')
        self.assertEqual(nodes['8.3']['title'], 'Failed title')
        self.assertEqual(nodes['8.3']['status'], 'failed')
        summary = workspace.run_summary(manifest, titles)
        self.assertEqual(summary['failed'][0]['title'], 'Failed title')
        self.assertNotIn('title', manifest['skipped'][0])  # the manifest itself is never modified
        # Without structure titles nothing breaks; titles are simply unavailable.
        self.assertIsNone({n['item']: n for s in workspace.agenda_tree(manifest) for n in s['children']}['8.1']['title'])


class FrontendContractTests(unittest.TestCase):
    """Static checks that the stabilized UI controls exist (no browser in CI)."""

    @classmethod
    def setUpClass(cls):
        base = REPO_ROOT / 'apps' / 'workbench'
        cls.js = (base / 'static' / 'meeting.js').read_text(encoding='utf-8')
        cls.html = (base / 'templates' / 'meeting.html').read_text(encoding='utf-8')

    def test_document_dialog_uses_card_layout(self):
        self.assertIn('id="documents-body" class="doc-list"', self.html)
        self.assertNotIn('<tbody id="documents-body">', self.html)

    def test_review_controls(self):
        for needle in ('id="review-current"', 'id="review-error"', 'id="review-cancel"', 'Choose an agenda item'):
            self.assertIn(needle, self.html + self.js)
        self.assertIn("text: 'Clear decision'", self.js)
        self.assertIn("openReview({ action: 'associate', item: node.item", self.js)  # skipped items

    def test_job_notifications_do_not_go_stale(self):
        for needle in ('JOB_MAX_ERRORS', 'hideJobBar', 'watchOtherMeeting', "id=\"job-dismiss\"", 'clearFlash()'):
            self.assertIn(needle, self.js + self.html)
        self.assertNotIn("flash('Processing started", self.js)

    def test_untrusted_text_never_inserted_as_html(self):
        self.assertNotIn('innerHTML', self.js)
        self.assertNotIn('insertAdjacentHTML', self.js)


if __name__ == '__main__':
    unittest.main()
